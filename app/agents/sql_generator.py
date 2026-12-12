

import re

from langchain_core.prompts import ChatPromptTemplate

from app.agents.llm import llm
from app.database.schema_cache import get_schema_text
from app.tools.sql_validator import validate_sql

CANNOT_ANSWER = "CANNOT_ANSWER:"

SYSTEM_PROMPT = """You are an expert PostgreSQL developer.
Convert the user's question into a single PostgreSQL SELECT query.

Rules:
- Use only the tables and columns in the schema below.
- Use JOINs that follow the REFERENCES (foreign keys) shown.
- Write a read-only query: SELECT only, never INSERT/UPDATE/DELETE/DROP/ALTER.
- Return only the SQL query: no explanation, no markdown.

When NOT to write SQL:
If the question cannot be answered from this schema, for example:
- it is unrelated to the data (greetings, general knowledge, weather, coding help),
- it needs tables or columns that do not exist,
- it asks to add, change or delete data,
then do not write SQL. Reply with exactly one line in this format:
CANNOT_ANSWER: <one short sentence telling the user why>

Database schema:
{schema}

Values from the question, looked up in the database:
{entity_context}"""

prompt = ChatPromptTemplate.from_messages(
    [
        ("system", SYSTEM_PROMPT),
        ("human", "{question}"),
    ]
)


class UnanswerableQuestionError(Exception):
    """The question can't be answered with a read-only query on this database.

    str(error) is a short, user-friendly reason from the model.
    """


def _clean_sql(text: str) -> str:
    """Strip markdown code fences and trailing semicolons from the LLM output."""
    text = text.strip()
    match = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if match:
        text = match.group(1)
    return text.strip().rstrip(";").strip()


RETRY_TEMPLATE = """{question}

Your previous query failed.
Previous query:
{previous_sql}

Error:
{error}

Write a corrected query that fixes this error."""


def generate_sql(
    question: str,
    schema: str | None = None,
    previous_sql: str | None = None,
    error: str | None = None,
    validate: bool = True,
    entity_context: str | None = None,
) -> str:
    """Generate a validated PostgreSQL SELECT query for the question.

    schema: optional schema text; read from the database when omitted.
    previous_sql / error: pass the failed query and its error to get a fix.
    validate: set False to skip validate_sql() (e.g. when a later step validates).
    entity_context: exact database values for names in the question
        (from entity_resolver.build_sql_context).

    Raises:
        UnanswerableQuestionError: the question isn't about this data, or asks
            to change it. The message is safe to show to the user.
        ValueError: the model returned SQL that failed validation.
    """
    if schema is None:
        schema = get_schema_text()

    if error:
        question = RETRY_TEMPLATE.format(
            question=question,
            previous_sql=previous_sql or "(none)",
            error=error,
        )

    response = (prompt | llm).invoke({
        "schema": schema,
        "question": question,
        "entity_context": entity_context or "(none)",
    })
    text = response.content.strip()

    if CANNOT_ANSWER in text:
        # keep only the reason line; drop any trailing code fence or extra text
        reason = text.split(CANNOT_ANSWER, 1)[1].strip().splitlines()
        reason = reason[0].strip("` ") if reason else ""
        raise UnanswerableQuestionError(
            reason or "This question can't be answered from the database."
        )

    sql = _clean_sql(text)
    if validate:
        is_valid, message = validate_sql(sql)
        if not is_valid:
            raise ValueError(message)
    return sql


if __name__ == "__main__":
    import sys

    question = " ".join(sys.argv[1:]) or "Show the names of all customers who live in Hyderabad"
    print("Question:", question)
    try:
        sql = generate_sql(question)
        print("Generated SQL:")
        print(sql)
    except UnanswerableQuestionError as e:
        print("Can't answer:", e)
