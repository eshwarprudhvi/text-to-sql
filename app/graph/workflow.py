"""Text-to-SQL LangGraph workflow.

    START
      |
    load_schema
      |
      +--> rewrite_question  (vague -> precise, "top customers" -> "top 5 by revenue")
      |                                                   |   these two run AT THE
      +--> resolve_entities  (names -> real DB values)    |   SAME TIME (parallel)
      |                                                   |
      v                                                   v
    combine  (waits for both; re-resolves entities if the question was rewritten)
      |  too vague, or a value matches several things ("mo") -> ask the user -> END
      v
    generate_sql <-------------------------+
      |  unanswerable -> END               |
      v                                    |
    validate_sql  (sets is_valid)          |
      |  is_valid=False -> retry ----------+
      v                                    |
    execute_sql                            |
      |  DB error -> retry ----------------+
      v
    generate_answer -> END

    After MAX_ATTEMPTS failed tries -> handle_failure -> END

Clarification round trip:
    1. run("show orders for mo")
         -> status "needs_clarification", clarification_question, clarification_options
    2. run("show orders for mo",
           clarification={"question": <what was asked>, "answer": "Mobile"})
         -> the rewriter uses the answer; the agent never asks twice in a row

Usage:
    from app.graph.workflow import run
    state = run("Which customers live in Hyderabad?")
    print(state["answer"], state["sql"], state["is_valid"], state["status"])
"""

from langgraph.graph import END, START, StateGraph

from app.graph import nodes
from app.graph.state import AgentState, Clarification


def build_graph():
    graph = StateGraph(AgentState)

    graph.add_node("load_schema", nodes.load_schema)
    graph.add_node("rewrite_question", nodes.rewrite_question)
    graph.add_node("resolve_entities", nodes.resolve_entities)
    graph.add_node("combine", nodes.combine)
    graph.add_node("generate_sql", nodes.generate_sql)
    graph.add_node("validate_sql", nodes.validate_sql)
    graph.add_node("execute_sql", nodes.execute_sql)
    graph.add_node("generate_answer", nodes.generate_answer)
    graph.add_node("handle_failure", nodes.handle_failure)

    graph.add_edge(START, "load_schema")

    # Fan-out: two edges leaving the same node -> both nodes run in the same
    # step, in parallel threads (each waits on its own Groq call).
    graph.add_edge("load_schema", "rewrite_question")
    graph.add_edge("load_schema", "resolve_entities")

    # Fan-in: a LIST of sources -> "combine" runs only after ALL of them finish.
    graph.add_edge(["rewrite_question", "resolve_entities"], "combine")

    # retries loop back to generate_sql, so rewriting/resolution run only once
    graph.add_conditional_edges(
        "combine",
        nodes.route_ask_or_continue,
        {"continue": "generate_sql", "ask": END},
    )

    graph.add_conditional_edges(
        "generate_sql",
        nodes.route_after_generate,
        {"validate": "validate_sql", "end": END},
    )
    graph.add_conditional_edges(
        "validate_sql",
        nodes.route_after_validate,
        {"execute": "execute_sql", "retry": "generate_sql", "fail": "handle_failure"},
    )
    graph.add_conditional_edges(
        "execute_sql",
        nodes.route_after_execute,
        {"answer": "generate_answer", "retry": "generate_sql", "fail": "handle_failure"},
    )

    graph.add_edge("generate_answer", END)
    graph.add_edge("handle_failure", END)

    return graph.compile()


workflow = build_graph()


def run(question: str, clarification: Clarification | None = None) -> AgentState:
    """Run the full workflow for one question and return the final state.

    clarification: {"question": ..., "answer": ...} when the user is answering
    the clarifying question returned by the previous run.
    """
    return workflow.invoke({"question": question, "clarification": clarification})


if __name__ == "__main__":
    import sys

    question = " ".join(sys.argv[1:]) or "Which customers live in Hyderabad?"
    final = run(question)

    print("Question:", question)
    print("Status:  ", final.get("status"))
    if final.get("rewritten_question") not in (None, question):
        print("Rewritten:", final["rewritten_question"])
    print("Attempts:", final.get("attempts"))
    print("Is valid:", final.get("is_valid"))
    if final.get("sql"):
        print("SQL:\n", final["sql"])
    print("\nAnswer:\n", final.get("answer"))
    for option in final.get("clarification_options") or []:
        print("  -", option)
