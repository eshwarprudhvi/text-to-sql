from typing import Any, Literal, NotRequired, TypedDict


class Clarification(TypedDict):
    """The user's answer to a clarifying question asked in the previous round."""

    question: str   # what the agent asked
    answer: str     # what the user replied


class AgentState(TypedDict):
    """Data passed between the nodes of the text-to-SQL graph."""

    question: str                       # user's question (input)
    clarification: NotRequired[Clarification | None]  # input, when answering a question

    schema: NotRequired[str]            # schema text from the database

    # query rewriting (rewrite_question node)
    rewritten_question: NotRequired[str]  # precise version used for SQL
    assumptions: NotRequired[list[str]]   # defaults chosen while rewriting

    # entity resolution (resolve_entities node)
    entities: NotRequired[list[dict[str, Any]]]  # EntityLookup results, as dicts
    entity_context: NotRequired[str]    # exact values, for the SQL generator
    entity_notes: NotRequired[str]      # guesses / ambiguity, for the answer

    # set when the agent stops to ask the user something
    clarification_question: NotRequired[str | None]
    clarification_options: NotRequired[list[str]]

    sql: NotRequired[str | None]        # latest generated SQL
    is_valid: NotRequired[bool]         # did the latest SQL pass validate_sql()?
    result: NotRequired[dict[str, Any] | None]  # execute_sql() output
    error: NotRequired[str | None]      # last generation / execution error
    attempts: NotRequired[int]          # SQL generation attempts so far

    answer: NotRequired[str]            # final message for the user
    status: NotRequired[Literal["success", "unanswerable", "failed", "needs_clarification"]]
