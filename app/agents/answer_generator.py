"""Turn SQL query results into a short natural-language answer."""

import json
from typing import Any

from langchain_core.prompts import ChatPromptTemplate

# gpt-oss-120b with LOW reasoning: this step only summarises rows that are
# already computed. Measured on 8 cases (numbers, tables, empty results, typo /
# ambiguity / truncation notes): same answers, ~140 ms faster, half the
# hidden reasoning tokens.
from app.agents.llm import llm_low_reasoning as llm

MAX_ROWS_IN_PROMPT = 50  # keep the prompt small; the caller still has all rows

SYSTEM_PROMPT = """You are a helpful data analyst.
Answer the user's question using ONLY the query results provided.

Rules:
- Be concise and direct. Use a short list or table when there are several rows.
- Do not invent data that is not in the results.
- If the results are empty, say that no matching data was found.
- If the results were truncated, mention that only part of the data is shown.
- Do not mention SQL unless the user asked about it.
- If there are notes (not "(none)"), you MUST mention each one briefly in
  your answer, before or after the results: assumptions made, values that
  were interpreted (e.g. "I assumed 'arjn' means Arjun"), values that matched
  several things, and names that were not found. Keep it to one short line each."""

HUMAN_PROMPT = """Question:
{question}

Notes about values in the question:
{entity_notes}

SQL query that was run:
{sql}

Results ({row_count} rows{truncated_note}):
{rows}"""

prompt = ChatPromptTemplate.from_messages(
    [
        ("system", SYSTEM_PROMPT),
        ("human", HUMAN_PROMPT),
    ]
)


def generate_answer(
    question: str,
    sql: str,
    result: dict[str, Any],
    entity_notes: str | None = None,
) -> str:
    """Summarise an execute_sql() result as an answer to the question.

    entity_notes: guesses / ambiguity / missing values to mention
        (from entity_resolver.build_answer_notes).
    """
    rows = result["rows"][:MAX_ROWS_IN_PROMPT]
    truncated = result["truncated"] or len(result["rows"]) > MAX_ROWS_IN_PROMPT

    response = (prompt | llm).invoke(
        {
            "question": question,
            "entity_notes": entity_notes or "(none)",
            "sql": sql,
            "row_count": result["row_count"],
            "truncated_note": ", truncated" if truncated else "",
            # default=str handles Decimal and date values
            "rows": json.dumps(rows, default=str, indent=2),
        }
    )
    return response.content.strip()
