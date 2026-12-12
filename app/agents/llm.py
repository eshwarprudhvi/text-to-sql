import os

from dotenv import load_dotenv
from langchain_groq import ChatGroq

load_dotenv()  # loads GROQ_API_KEY from .env

llm = ChatGroq(
    model="openai/gpt-oss-120b",
    temperature=0,
    max_tokens=2048,
    api_key=os.getenv("GROQ_API_KEY"),
)

# Same big model, but with little hidden "thinking" before it answers.
# For tasks that need good judgement but not long reasoning:
# - query rewriting: ~2x faster than `llm`, same decisions on 13 test questions
#   (gpt-oss-20b got 3 of 13 wrong)
# - answer generation: ~140 ms faster, same answers on 8 test cases
# SQL generation keeps `llm` (default reasoning): accuracy matters most there.
llm_low_reasoning = ChatGroq(
    model="openai/gpt-oss-120b",
    temperature=0,
    max_tokens=2048,
    reasoning_effort="low",
    api_key=os.getenv("GROQ_API_KEY"),
)

# Small, fast model for simple structured tasks (e.g. entity extraction).
fast_llm = ChatGroq(
    model="openai/gpt-oss-20b",
    temperature=0,
    max_tokens=1024,
    reasoning_effort="low",  # less thinking -> faster replies
    api_key=os.getenv("GROQ_API_KEY"),
)
