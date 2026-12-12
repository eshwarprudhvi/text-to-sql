"""Graph nodes. Each takes the current state and returns the fields it updates."""

import logging
import os

from app.agents import answer_generator, entity_resolver, query_rewriter, sql_generator
from app.core.timing import track_time
from app.database import schema_cache
from app.graph.state import AgentState
from app.tools import sql_executor, sql_validator
from app.tools.entity_lookup import EntityLookup

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3  # first try + 2 self-corrections


def rewrite_enabled() -> bool:
    """Set REWRITE_ENABLED=false in .env to skip query rewriting (one fewer LLM call)."""
    return os.getenv("REWRITE_ENABLED", "true").strip().lower() not in ("false", "0", "no")


def _working_question(state: AgentState) -> str:
    """The question the SQL steps should use: the rewritten one if there is one."""
    return state.get("rewritten_question") or state["question"]


def _already_clarified(state: AgentState) -> bool:
    """True if the user is answering a clarifying question: never ask twice."""
    return bool((state.get("clarification") or {}).get("answer"))


def _ask(question: str, options: list[str]) -> dict:
    """State update that stops the workflow and asks the user a question."""
    return {
        "status": "needs_clarification",
        "clarification_question": question,
        "clarification_options": options,
        "answer": question,
    }


@track_time("load_schema")
def load_schema(state: AgentState) -> dict:
    return {
        "schema": schema_cache.get_schema_text(),  # Redis first, Postgres if not cached
        "attempts": 0,
        "error": None,
        "is_valid": False,
    }


@track_time("rewrite_question")
def rewrite_question(state: AgentState) -> dict:
    """Make a vague question precise, or stop and ask the user (Step 1 rewriter)."""
    if not rewrite_enabled():
        return {"rewritten_question": state["question"], "assumptions": []}

    clarification = state.get("clarification") or {}
    result = query_rewriter.rewrite_question(
        state["question"],
        state["schema"],
        clarification_question=clarification.get("question"),
        clarification_answer=clarification.get("answer"),
    )
    update = {"rewritten_question": result.rewritten_question, "assumptions": result.assumptions}

    if result.status == "needs_clarification":
        # the rewriter never returns this when the user already answered
        update.update(_ask(result.clarification_question, result.options))
    return update


def _resolve(question: str, schema: str) -> tuple[list[EntityLookup], dict]:
    """Extract + look up entities; return the lookups and the state fields to set."""
    lookups = entity_resolver.resolve_entities(question, schema)
    return lookups, {
        "entities": [r.model_dump() for r in lookups],
        "entity_context": entity_resolver.build_sql_context(lookups),
        "entity_notes": entity_resolver.build_answer_notes(lookups),
    }


@track_time("resolve_entities")
def resolve_entities(state: AgentState) -> dict:
    """Find the real database values for names in the question (laptops -> Laptop).

    Runs AT THE SAME TIME as rewrite_question, so it uses the user's original
    question (the rewrite isn't ready yet). It only writes entity fields: two
    nodes running in parallel must not write the same state field (e.g. status).
    """
    _, update = _resolve(state["question"], state["schema"])
    return update


@track_time("combine")
def combine(state: AgentState) -> dict:
    """Join point after rewrite_question and resolve_entities have BOTH finished.

    1. If the rewriter already decided to ask the user, nothing else to do.
    2. If the rewriter changed the question (e.g. "board" -> "Keyboard" after a
       clarification), re-resolve entities on the new wording so they agree.
    3. If a value matches several things ("mo" -> Mobile, Monitor), ask which
       one, unless the user has just answered a question (never ask twice).
    """
    if state.get("status") == "needs_clarification":
        return {}

    update: dict = {}
    lookups = [EntityLookup.model_validate(e) for e in state.get("entities", [])]

    if _working_question(state) != state["question"]:
        lookups, update = _resolve(_working_question(state), state["schema"])

    if not _already_clarified(state):
        if ask := entity_resolver.build_clarification(lookups):
            update.update(_ask(*ask))
    return update


@track_time("generate_sql")
def generate_sql(state: AgentState) -> dict:
    attempts = state.get("attempts", 0) + 1
    try:
        sql = sql_generator.generate_sql(
            _working_question(state),
            schema=state["schema"],
            previous_sql=state.get("sql"),
            error=state.get("error"),
            validate=False,  # the validate_sql node does this
            entity_context=state.get("entity_context"),
        )
        return {"sql": sql, "error": None, "is_valid": False, "attempts": attempts}

    except sql_generator.UnanswerableQuestionError as e:
        return {
            "sql": None,
            "error": None,
            "is_valid": False,
            "attempts": attempts,
            "status": "unanswerable",
            "answer": str(e),
        }


@track_time("validate_sql")
def validate_sql(state: AgentState) -> dict:
    is_valid, message = sql_validator.validate_sql(state["sql"])
    if not is_valid:
        logger.warning("SQL rejected by validator (attempt %s): %s", state.get("attempts"), message)
    return {"is_valid": is_valid, "error": None if is_valid else message}


@track_time("execute_sql")
def execute_sql(state: AgentState) -> dict:
    result = sql_executor.execute_sql(state["sql"])
    if not result["success"]:
        logger.warning("SQL execution failed (attempt %s): %s", state.get("attempts"), result["error"])
    return {"result": result, "error": None if result["success"] else result["error"]}


@track_time("generate_answer")
def generate_answer(state: AgentState) -> dict:
    # The answer is for the ORIGINAL question; tell it what we assumed along the way
    notes = [f"- Assumed: {a}" for a in state.get("assumptions", [])]
    if state.get("entity_notes") not in (None, "(none)"):
        notes.append(state["entity_notes"])

    answer = answer_generator.generate_answer(
        state["question"],
        state["sql"],
        state["result"],
        entity_notes="\n".join(notes) or None,
    )
    return {"answer": answer, "status": "success"}


@track_time("handle_failure")
def handle_failure(state: AgentState) -> dict:
    logger.warning("Giving up after %s attempts: %s", state["attempts"], state["error"])
    return {
        "status": "failed",
        "answer": (
            f"Sorry, I couldn't answer that after {state['attempts']} attempts. "
            f"Last error: {state['error']}"
        ),
    }


# --- Routing (used by conditional edges) ---

def _retry_or_fail(state: AgentState) -> str:
    return "retry" if state["attempts"] < MAX_ATTEMPTS else "fail"


def route_ask_or_continue(state: AgentState) -> str:
    """After rewrite_question / resolve_entities: stop to ask the user, or go on."""
    return "ask" if state.get("status") == "needs_clarification" else "continue"


def route_after_generate(state: AgentState) -> str:
    if state.get("status") == "unanswerable":
        return "end"
    return "validate"


def route_after_validate(state: AgentState) -> str:
    return "execute" if state["is_valid"] else _retry_or_fail(state)


def route_after_execute(state: AgentState) -> str:
    return _retry_or_fail(state) if state.get("error") else "answer"
