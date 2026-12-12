import os

import pytest
from langchain_core.messages import AIMessage
from langchain_groq import ChatGroq

from app.agents.llm import llm


# --- Configuration tests (no network calls) ---

def test_llm_is_chatgroq():
    assert isinstance(llm, ChatGroq)


def test_llm_model_name():
    assert llm.model_name == "openai/gpt-oss-120b"


def test_llm_temperature():
    # ChatGroq converts temperature=0 to 1e-08 (Groq rejects exactly 0)
    assert llm.temperature == pytest.approx(0, abs=1e-6)


def test_llm_max_tokens():
    assert llm.max_tokens == 2048


def test_llm_api_key_loaded():
    assert llm.groq_api_key is not None
    assert llm.groq_api_key.get_secret_value() == os.getenv("GROQ_API_KEY")


# --- Live test (calls Groq; skipped unless RUN_LIVE_TESTS=1) ---

@pytest.mark.live
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="set RUN_LIVE_TESTS=1 to call the real Groq API",
)
def test_llm_invoke_returns_response():
    response = llm.invoke("Reply with only the word: ok")
    assert isinstance(response, AIMessage)
    assert response.content.strip()


# --- Manual SQL generation check (run: uv run python -m tests.agents.test_llm) ---

def generate_sql():

    question = """
    Show me the names of all customers
    who live in Hyderabad.
    """

    prompt = f"""
    You are an expert SQL developer.

    Convert the following natural language
    question into a PostgreSQL query.

    Database schema:

    customers(
        customer_id,
        name,
        email,
        city
    )

    Question:
    {question}

    Return only the SQL query.
    """

    response = llm.invoke(prompt)

    print("Generated SQL:")
    print(response.content)


if __name__ == "__main__":
    generate_sql()
