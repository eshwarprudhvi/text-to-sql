
"""Rewrite ambiguous questions into precise ones before SQL is generated.

The model sorts each question into one of three cases:

  clear                -> use the question as is
  rewritten            -> ambiguous, but a sensible default exists:
                          return a precise question + the assumptions made
  needs_clarification  -> too ambiguous to guess: return a question to ask
                          the user, with a few options

Usage:
    from app.agents.query_rewriter import rewrite_question
    result = rewrite_question("Top customers", schema_text)
    result.status, result.rewritten_question, result.assumptions
"""

import re
from typing import Literal

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, ValidationError

# gpt-oss-120b with LOW reasoning. This step runs on EVERY question, and
# profiling showed it was the slowest node (~900 ms, mostly hidden reasoning
# tokens). Low reasoning roughly halves that with the same decisions; the
# smaller gpt-oss-20b was as fast but often asked the user needless questions.
from app.agents.llm import llm_low_reasoning as llm

# Note: literal JSON braces are doubled ({{ }}) because this is a prompt template.
SYSTEM_PROMPT = """You review questions about a PostgreSQL database before SQL is written.
Decide whether the question is clear enough to turn into one exact query.

Database schema:
{schema}

Classify the question as exactly one of:

1. "clear": it maps to one obvious query. Do not change it.

2. "rewritten": it is vague, but there is a sensible default.
   Rewrite it as a precise question and list every assumption you made.
   Typical fixes:
   - "top" / "best" with no measure -> pick the most sensible measure
     (e.g. revenue = price * quantity) and a limit (e.g. top 5)
   - vague time ("recent", "lately") -> a concrete period (e.g. last 30 days)
   - abbreviations or misspellings of values -> the exact value from the schema
   - "sales" with no measure -> revenue, unless units are clearly meant
   PREFER THIS over asking the user whenever a reasonable person would
   accept the default.

3. "needs_clarification": the possible meanings would give materially
   different answers and no default is reasonable, or the question is too
   vague to act on (e.g. "show me everything", "how are we doing?").
   Ask ONE short question with 2 to 4 concrete options.

Deciding between "rewritten" and "needs_clarification":
- If you can name ANY sensible default (a measure, a period, a limit),
  you MUST return "rewritten" with that default listed in "assumptions".
  Do not ask just because other interpretations exist.
- Use "needs_clarification" ONLY when the question does not say what data it
  is about at all.

Examples:
- "top customers" -> "rewritten": "Top 5 customers by total revenue (price * quantity)"
  assumptions: ["ranked by revenue", "top 5"]
- "recent orders" -> "rewritten": "Orders placed in the last 30 days"
  assumptions: ["recent = last 30 days"]
- "sales by product" -> "rewritten": "Total revenue (price * quantity) per product"
  assumptions: ["sales = revenue"]
- "how many orders did Priya place?" -> "clear"
- "show me everything" -> "needs_clarification" (no data topic given)

If the user has already answered a clarifying question, use that answer and
do NOT ask again: return "clear" or "rewritten".

Questions unrelated to this data (weather, greetings, requests to change data)
are "clear": a later step handles them.

Reply with ONLY a JSON object, no markdown, in this exact shape:
{{
  "status": "clear" | "rewritten" | "needs_clarification",
  "rewritten_question": "<precise question; for clear, repeat the original>",
  "assumptions": ["<assumption>", "..."],
  "clarification_question": "<question for the user, or null>",
  "options": ["<option>", "..."]
}}"""

HUMAN_PROMPT = "Question: {question}"

HUMAN_PROMPT_WITH_ANSWER = """Question: {question}

You asked the user: {clarification_question}
The user answered: {clarification_answer}"""


class RewriteResult(BaseModel):
    status: Literal["clear", "rewritten", "needs_clarification"]
    rewritten_question: str
    assumptions: list[str] = []
    clarification_question: str | None = None
    options: list[str] = []


def _extract_json(text: str) -> str:
    """Return the JSON object in the model's reply (drops code fences / extra text)."""
    text = re.sub(r"```(?:json)?", "", text, flags=re.IGNORECASE)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found")
    return text[start : end + 1]


def _unchanged(question: str) -> RewriteResult:
    return RewriteResult(status="clear", rewritten_question=question)


def rewrite_question(
    question: str,
    schema: str,
    clarification_question: str | None = None,
    clarification_answer: str | None = None,
) -> RewriteResult:
    """Classify and, if needed, rewrite the question.

    clarification_question / clarification_answer: pass these when the user
    is answering a clarifying question asked earlier.

    Never raises: if anything goes wrong, the original question is returned
    unchanged so the rest of the workflow still runs.
    """
    if clarification_answer:
        human = HUMAN_PROMPT_WITH_ANSWER
        inputs = {
            "question": question,
            "clarification_question": clarification_question or "(not recorded)",
            "clarification_answer": clarification_answer,
        }
    else:
        human = HUMAN_PROMPT
        inputs = {"question": question}

    prompt = ChatPromptTemplate.from_messages([("system", SYSTEM_PROMPT), ("human", human)])

    try:
        response = (prompt | llm).invoke({"schema": schema, **inputs})
        result = RewriteResult.model_validate_json(_extract_json(response.content))
    except (ValidationError, ValueError):
        return _unchanged(question)   # model replied with bad / missing JSON
    except Exception:
        return _unchanged(question)   # LLM call failed; later steps will report it

    return _make_consistent(result, question, clarification_answer)


def _make_consistent(
    result: RewriteResult, question: str, clarification_answer: str | None
) -> RewriteResult:
    """Fix replies where the fields don't match the status."""
    if result.status == "clear":
        return _unchanged(question)

    if result.status == "rewritten":
        if not result.rewritten_question.strip():
            return _unchanged(question)
        return result.model_copy(update={"clarification_question": None, "options": []})

    # needs_clarification
    if clarification_answer:
        # the user already answered; don't ask twice. Combine and carry on.
        return RewriteResult(
            status="rewritten",
            rewritten_question=f"{question} ({clarification_answer})",
            assumptions=[f"Interpreted using your answer: {clarification_answer}"],
        )
    if not (result.clarification_question or "").strip():
        return _unchanged(question)   # asked to clarify but gave no question
    return result.model_copy(update={"rewritten_question": question, "assumptions": []})


if __name__ == "__main__":
    import sys

    from app.database.schema import get_schema_text

    q = " ".join(sys.argv[1:]) or "Top customers"
    r = rewrite_question(q, get_schema_text())
    print("Question:  ", q)
    print("Status:    ", r.status)
    print("Rewritten: ", r.rewritten_question)
    for a in r.assumptions:
        print("Assumption:", a)
    if r.clarification_question:
        print("Ask user:  ", r.clarification_question)
        for o in r.options:
            print("  option:  ", o)
