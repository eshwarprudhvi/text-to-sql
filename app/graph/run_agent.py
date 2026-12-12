

import logging
import sys
from collections.abc import Iterator
from typing import Any

from app.graph.workflow import run, workflow

logger = logging.getLogger(__name__)

MAX_ROWS_TO_PRINT = 20
EXIT_WORDS = {"exit", "quit", "q"}

# What the user sees while each node is running (streaming only)
PROGRESS_LABELS = {
    "load_schema": "Reading the database schema",
    "rewrite_question": "Understanding your question",
    "resolve_entities": "Matching names to the database",
    "combine": "Understanding your question",
    "generate_sql": "Writing SQL",
    "validate_sql": "Checking the SQL",
    "execute_sql": "Running the query",
    "generate_answer": "Writing the answer",
    "handle_failure": "Wrapping up",
}


def run_agent(question: str, clarification: dict[str, str] | None = None) -> dict[str, Any]:
    """Run the agent for one question and return a clean response.

    clarification: {"question": ..., "answer": ...} when the user is answering
        the clarifying question from the previous response.

    Returns:
        {
            "question":  str,
            "status":    "success" | "unanswerable" | "failed" | "error"
                         | "needs_clarification",
            "answer":    str,          # message to show the user
            "sql":       str | None,   # SQL that was run (if any)
            "is_valid":  bool,
            "attempts":  int,
            "columns":   list[str],
            "rows":      list[dict],
            "row_count": int,
            "truncated": bool,
            "entities":  list[dict],   # names in the question and their DB values
            "rewritten_question": str | None,  # set only if it differs from question
            "assumptions": list[str],
            "clarification": {"question": str, "options": list[str]} | None,
        }
    """
    question = question.strip()
    if not question:
        return _response(question, status="error", answer="Please ask a question.")

    try:
        state = run(question, clarification=clarification)
    except Exception as error:  # LLM/API outage, DB down, etc.
        return _error_response(question, error)

    return _to_response(question, state)


def stream_agent(
    question: str, clarification: dict[str, str] | None = None
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Run the agent and yield (event, data) pairs while it works.

    Events, in order:
        ("progress", {"step": node, "label": "Writing SQL"})   a node started
        ("result",   {"sql", "columns", "rows", ...})          query results are ready
        ("token",    {"text": "..."})                          a piece of the answer
        ("done",     <same dict as run_agent() returns>)       always last

    Uses three LangGraph stream modes at once:
        tasks     -> when a node STARTS   (progress events)
        updates   -> what a node CHANGED  (collected into the final state)
        messages  -> LLM tokens as they are generated (only generate_answer's
                     are passed on; the rewriter/SQL tokens are internal)
    """
    question = question.strip()
    if not question:
        yield "done", _response(question, status="error", answer="Please ask a question.")
        return

    state: dict[str, Any] = {"question": question, "clarification": clarification}
    try:
        for mode, payload in workflow.stream(
            {"question": question, "clarification": clarification},
            stream_mode=["tasks", "updates", "messages"],
        ):
            if mode == "tasks":
                if "input" in payload:                     # task START (END has "result")
                    node = payload["name"]
                    yield "progress", {"step": node, "label": PROGRESS_LABELS.get(node, node)}

            elif mode == "updates":
                for node, changes in payload.items():
                    state.update(changes or {})
                    result = (changes or {}).get("result")
                    if node == "execute_sql" and result and result.get("success"):
                        yield "result", {
                            "sql": state.get("sql"),
                            "columns": result["columns"],
                            "rows": result["rows"],
                            "row_count": result["row_count"],
                            "truncated": result["truncated"],
                        }

            elif mode == "messages":
                chunk, meta = payload
                if meta.get("langgraph_node") == "generate_answer" and chunk.content:
                    yield "token", {"text": chunk.content}

    except Exception as error:  # LLM/API outage, DB down, etc.
        logger.exception("Streaming run failed")
        yield "done", _error_response(question, error)
        return

    yield "done", _to_response(question, state)


def _error_response(question: str, error: Exception) -> dict[str, Any]:
    return _response(
        question,
        status="error",
        answer=f"Something went wrong while answering: {type(error).__name__}: {error}",
    )


def _to_response(question: str, state: dict[str, Any]) -> dict[str, Any]:
    """Turn the final graph state into the API response dict."""
    result = state.get("result") or {}
    rewritten = state.get("rewritten_question")
    clarify = None
    if state.get("status") == "needs_clarification":
        clarify = {
            "question": state.get("clarification_question") or "",
            "options": state.get("clarification_options") or [],
        }

    return _response(
        question,
        status=state.get("status", "failed"),
        answer=state.get("answer", ""),
        sql=state.get("sql"),
        is_valid=state.get("is_valid", False),
        attempts=state.get("attempts", 0),
        columns=result.get("columns", []),
        rows=result.get("rows", []),
        row_count=result.get("row_count", 0),
        truncated=result.get("truncated", False),
        entities=[_summarise_entity(e) for e in state.get("entities", [])],
        rewritten_question=rewritten if rewritten and rewritten != question else None,
        assumptions=state.get("assumptions", []),
        clarification=clarify,
    )


def _summarise_entity(lookup: dict[str, Any]) -> dict[str, Any]:
    """Flatten an EntityLookup dict for API consumers."""
    return {
        "value": lookup["entity"]["value"],
        "entity_type": lookup["entity"]["entity_type"],
        "status": lookup["status"],
        "match_type": lookup["match_type"],
        "matches": [
            {"value": m["value"], "attribute": m["attribute"]} for m in lookup["matches"]
        ],
        "message": lookup["message"],
    }


def _response(question: str, **fields: Any) -> dict[str, Any]:
    base = {
        "question": question,
        "status": "error",
        "answer": "",
        "sql": None,
        "is_valid": False,
        "attempts": 0,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "entities": [],
        "rewritten_question": None,
        "assumptions": [],
        "clarification": None,
    }
    base.update(fields)
    return base


# --- Console output ---

def _format_table(columns: list[str], rows: list[dict]) -> str:
    """Render rows as a plain-text table."""
    shown = rows[:MAX_ROWS_TO_PRINT]
    cells = [[str(row.get(c, "")) for c in columns] for row in shown]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]

    def line(values: list[str]) -> str:
        return " | ".join(v.ljust(w) for v, w in zip(values, widths))

    out = [line(columns), "-+-".join("-" * w for w in widths)]
    out += [line(r) for r in cells]
    if len(rows) > MAX_ROWS_TO_PRINT:
        out.append(f"... {len(rows) - MAX_ROWS_TO_PRINT} more rows")
    return "\n".join(out)


def print_response(response: dict[str, Any]) -> None:
    if response["status"] == "needs_clarification":
        clarify = response["clarification"]
        print(f"\n? {clarify['question']}")
        for i, option in enumerate(clarify["options"], 1):
            print(f"  {i}. {option}")
        return

    print(f"\nStatus: {response['status']}  (attempts: {response['attempts']}, "
          f"valid SQL: {response['is_valid']})")

    if response["rewritten_question"]:
        print(f"\nInterpreted as: {response['rewritten_question']}")
    for assumption in response["assumptions"]:
        print(f"  - {assumption}")
    for entity in response["entities"]:
        if entity["status"] != "skipped":
            print(f"  - {entity['message']}")

    if response["sql"]:
        print("\nSQL:")
        print(response["sql"])

    if response["columns"]:
        note = " (truncated)" if response["truncated"] else ""
        print(f"\nResults: {response['row_count']} rows{note}")
        print(_format_table(response["columns"], response["rows"]))

    print("\nAnswer:")
    print(response["answer"])


def ask_and_answer(question: str) -> None:
    """Run the agent; if it asks a clarifying question, prompt for a reply and re-run."""
    response = run_agent(question)
    print_response(response)

    if response["status"] != "needs_clarification":
        return

    options = response["clarification"]["options"]
    try:
        reply = input("\nYour answer (number or text): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if not reply:
        return
    if reply.isdigit() and 1 <= int(reply) <= len(options):
        reply = options[int(reply) - 1]

    # same question + the answer; the agent never asks a second time
    print_response(run_agent(question, clarification={
        "question": response["clarification"]["question"],
        "answer": reply,
    }))


def main() -> None:
    # One-shot mode: question passed on the command line
    if len(sys.argv) > 1:
        ask_and_answer(" ".join(sys.argv[1:]))
        return

    # Interactive mode
    print("Text-to-SQL agent. Ask a question about your data (type 'exit' to quit).")
    while True:
        try:
            question = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if question.lower() in EXIT_WORDS:
            break
        if not question:
            continue

        ask_and_answer(question)
        print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
