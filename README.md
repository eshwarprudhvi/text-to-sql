# Text-to-SQL AI Agent

Ask questions about a PostgreSQL database in plain English and get a written answer, the SQL that produced it, and the result rows.

The agent is a **LangGraph** workflow that rewrites vague questions, maps names the user typed to real database values, generates and validates SQL, runs it on a **read-only** connection, retries on errors, and streams the answer back to a **React** frontend. It uses two Groq-hosted models (`openai/gpt-oss-120b` and `openai/gpt-oss-20b`) chosen per task, and **Redis** to cache the database schema.

> **[PLACEHOLDER: add a screenshot or GIF of the UI here, e.g. `docs/demo.gif`]**

---

## Table of Contents

1. [Problem Statement](#problem-statement)
2. [Key Features](#key-features)
3. [System Architecture](#system-architecture)
4. [LangGraph Workflow](#langgraph-workflow)
5. [Technology Stack](#technology-stack)
6. [Project Directory Structure](#project-directory-structure)
7. [How the Agent Works](#how-the-agent-works)
8. [Query Rewriting and Entity Resolution](#query-rewriting-and-entity-resolution)
9. [SQL Validation and Execution](#sql-validation-and-execution)
10. [Redis Caching Strategy](#redis-caching-strategy)
11. [Performance Optimizations](#performance-optimizations)
12. [Benchmarking and Evaluation](#benchmarking-and-evaluation)
13. [Installation and Setup](#installation-and-setup)
14. [Environment Variables](#environment-variables)
15. [Running with Docker Compose](#running-with-docker-compose)
16. [API Documentation](#api-documentation)
17. [Frontend Overview](#frontend-overview)
18. [Error Handling and Security](#error-handling-and-security)
19. [Future Improvements](#future-improvements)
20. [Learning Outcomes](#learning-outcomes)
21. [License](#license)

---

## Problem Statement

Business data usually lives in relational databases, but querying it requires SQL and knowledge of the schema. A naive "send the question to an LLM and run whatever SQL comes back" approach has several practical problems:

| Problem | What goes wrong |
|---|---|
| **Vague questions** | "Top customers" has no measure ("by what?") or limit ("how many?"). The model silently guesses. |
| **Values don't match the data** | A user types `laptops` or `arjn`; the database stores `Laptop` and `Arjun`. A literal `WHERE` clause returns nothing. |
| **Ambiguity** | `board` matches both `Keyboard` and `Mechanical Keyboard`. |
| **Unsafe SQL** | A model can emit `DELETE`, `DROP`, or a write hidden inside a CTE. |
| **Wrong SQL** | Hallucinated columns and bad joins fail at execution time. |
| **Latency** | Several sequential LLM calls make every question slow. |

This project addresses these with an explicit multi-step workflow instead of a single prompt, and it measures where the time goes.

---

## Key Features

**Agent capabilities**

- **Natural language to SQL** generation with the database schema in the prompt.
- **Query rewriting** of vague questions into precise ones, with the assumptions shown to the user (e.g. "top customers" → "top 5 customers by total revenue").
- **Entity extraction** (structured output validated with Pydantic) using a smaller, faster model.
- **Entity resolution** against PostgreSQL: exact, plural, partial and fuzzy matching, plus a fallback search across other text columns.
- **Clarification handling**: if a question or a value is ambiguous, the agent asks the user to choose instead of guessing.
- **SQL validation** with SQLGlot before anything is executed.
- **Read-only execution**: dedicated read-only database user, read-only transaction, statement timeout, row limit.
- **Automatic retry**: validation and execution errors are fed back to the model for up to 3 attempts in total.
- **Natural-language answers** generated from the returned rows.
- **Streaming responses** over Server-Sent Events (progress, result rows, then answer text token by token).

**Engineering**

- **Redis schema cache**, warmed when the API starts.
- **Parallel execution** of independent graph nodes (rewriting and entity resolution).
- **Conditional routing** that ends the run early (clarification, unanswerable question) and skips unnecessary LLM calls.
- **Three model configurations** matched to task difficulty.
- **Rate limiting** (Redis counter per client IP).
- **Structured logging** with request IDs and per-node timing.
- **Global exception handling** with one consistent error format.
- **Docker Compose** setup for PostgreSQL, Redis, backend and frontend.
- **Automated tests** with scripted (fake) LLM responses, so most tests need no Groq calls.

---

## System Architecture

```mermaid
flowchart LR
    User([User]) --> FE["React + Vite frontend"]
    FE -- "POST /query/stream (SSE)" --> API["FastAPI backend"]

    subgraph Backend
        API --> RL["Rate limiter"]
        API --> LG["LangGraph agent"]
        LG --> SC["Schema cache"]
    end

    RL --> Redis[("Redis")]
    SC --> Redis
    SC -. "cache miss: admin connection" .-> PG[("PostgreSQL")]
    LG -- "read-only user: entity lookup + SQL execution" --> PG
    LG --> Groq["Groq API<br/>gpt-oss-120b / gpt-oss-20b"]
```

**Why two database connections?** The API reads the schema with an admin connection (`DATABASE_URL`, used only to inspect table and column metadata). Everything that touches user-influenced SQL (entity lookups and executing generated queries) uses a separate **read-only** connection (`READONLY_DATABASE_URL`). A bug or a malicious prompt therefore cannot write to the database, no matter what SQL the model produces.

---

## LangGraph Workflow

```mermaid
flowchart TD
    START([Start]) --> load_schema
    load_schema --> rewrite_question
    load_schema --> resolve_entities
    rewrite_question --> combine
    resolve_entities --> combine

    combine -->|"too vague, or a value is ambiguous"| ASK(["END: needs_clarification"])
    combine -->|"clear"| generate_sql

    generate_sql -->|"CANNOT_ANSWER"| UNANS(["END: unanswerable"])
    generate_sql --> validate_sql

    validate_sql -->|"valid"| execute_sql
    validate_sql -->|"invalid, attempts left"| generate_sql
    validate_sql -->|"invalid, no attempts left"| handle_failure

    execute_sql -->|"success"| generate_answer
    execute_sql -->|"DB error, attempts left"| generate_sql
    execute_sql -->|"DB error, no attempts left"| handle_failure

    generate_answer --> DONE(["END: success"])
    handle_failure --> FAIL(["END: failed"])
```

| Node | What it does | Model |
|---|---|---|
| `load_schema` | Loads the schema text (Redis first, PostgreSQL on a miss) | none |
| `rewrite_question` | Classifies the question as clear / rewritten / needs clarification | `gpt-oss-120b`, low reasoning |
| `resolve_entities` | Extracts names with an LLM, then looks them up in PostgreSQL | `gpt-oss-20b` (extraction only) |
| `combine` | Join point: re-resolves entities if the question was rewritten; decides whether to ask the user | none |
| `generate_sql` | Writes a PostgreSQL `SELECT`, or replies `CANNOT_ANSWER` | `gpt-oss-120b`, default reasoning |
| `validate_sql` | SQLGlot checks (single read-only `SELECT`) | none |
| `execute_sql` | Runs the query on the read-only connection | none |
| `generate_answer` | Summarises the rows as an answer | `gpt-oss-120b`, low reasoning |
| `handle_failure` | Builds the failure message after the last attempt | none |

All models run with `temperature=0`.

**LangGraph features used**

- **Parallel fan-out / fan-in:** `rewrite_question` and `resolve_entities` both start from `load_schema` and run at the same time; `combine` runs once both have finished.
- **Conditional edges:** four routers decide between *ask the user*, *continue*, *retry*, *fail* and *end*.
- **Cycles:** `generate_sql` → `validate_sql` / `execute_sql` → `generate_sql` implements retry with the error message as feedback, capped by `MAX_ATTEMPTS = 3`.
- **Shared typed state:** `AgentState` (a `TypedDict`) carries the question, schema, entities, SQL, results and status between nodes.
- **Streaming:** `workflow.stream()` with the `tasks`, `updates` and `messages` stream modes powers the SSE endpoint.

---

## Technology Stack

| Layer | Technology |
|---|---|
| Language | Python 3.13 |
| Agent framework | LangGraph (with LangChain core and `langchain-groq`) |
| LLM provider | Groq: `openai/gpt-oss-120b`, `openai/gpt-oss-20b` |
| Backend | FastAPI, Uvicorn |
| Frontend | React 19 + Vite, `react-markdown` |
| Database | PostgreSQL 16 |
| Database access | SQLAlchemy 2 with the `psycopg` 3 driver |
| SQL validation | SQLGlot |
| Data validation | Pydantic |
| Cache and rate-limit counters | Redis 7 (`redis-py`) |
| Containers | Docker, Docker Compose |
| Package management | uv |
| Tests | pytest |

---

## Project Directory Structure

```text
.
├── app/
│   ├── main.py                    # FastAPI app: endpoints, middleware, startup cache warm-up
│   ├── agents/
│   │   ├── llm.py                 # The three Groq model configurations
│   │   ├── query_rewriter.py      # clear / rewritten / needs_clarification
│   │   ├── entity_extractor.py    # Pydantic structured output (fast model)
│   │   ├── entity_resolver.py     # extraction + lookup, and prompt context built from the results
│   │   ├── sql_generator.py       # question -> SQL (or CANNOT_ANSWER)
│   │   ├── answer_generator.py    # rows -> natural-language answer
│   │   └── test_entity_extractor.py   # manual demo script (calls Groq), not a pytest test
│   ├── graph/
│   │   ├── state.py               # AgentState
│   │   ├── nodes.py               # node functions and routing functions
│   │   ├── workflow.py            # graph definition: nodes, edges, parallelism
│   │   └── run_agent.py           # run_agent(), stream_agent(), interactive CLI
│   ├── tools/
│   │   ├── sql_validator.py       # SQLGlot validation
│   │   ├── sql_executor.py        # read-only execution with timeout and row limit
│   │   ├── entity_lookup.py       # exact / plural / partial / fuzzy lookup in PostgreSQL
│   │   └── test_entity_lookup.py  # manual demo script (calls Groq), not a pytest test
│   ├── database/
│   │   ├── connection.py          # admin engine (schema reading), pooled
│   │   ├── readonly_connection.py # read-only engine (lookups + execution)
│   │   ├── schema.py              # schema reflection via SQLAlchemy inspector
│   │   ├── schema_cache.py        # Redis cache around schema.py
│   │   └── redis_client.py        # shared Redis client (returns None if unreachable)
│   └── core/
│       ├── logging_config.py      # log format, request-id context
│       ├── timing.py              # @track_time decorator for node latency
│       ├── errors.py              # global exception handlers
│       └── rate_limit.py          # Redis rate limiter (FastAPI dependency)
├── frontend/                      # React + Vite app (own Dockerfile)
│   └── src/
│       ├── App.jsx, api.js, main.jsx, index.css
│       └── components/            # QueryForm, ResultCard, ResultsTable, SchemaPanel,
│                                  # HistoryList, ClarificationCard
├── docker/postgres/init.sql       # sample tables, sample data, read-only role
├── tests/                         # pytest suite (agents, graph, tools, database, core, API)
├── benchmark.py                   # sequential latency benchmark for POST /query
├── compose.yml                    # postgres, redis, backend, frontend
├── Dockerfile                     # backend image (uv)
├── pyproject.toml / uv.lock
└── .env.example
```

---

## How the Agent Works

1. **Request.** The frontend sends `{"question": "..."}` to `POST /query/stream` (or `POST /query`). The rate limiter checks the caller's counter in Redis.
2. **Load schema.** The schema text (tables, columns, types, primary and foreign keys) comes from Redis; on a miss it is read from PostgreSQL and cached.
3. **Rewrite and resolve, in parallel.**
   - `rewrite_question` decides whether the question is clear, can be made precise with sensible defaults, or is too vague to act on.
   - `resolve_entities` extracts names from the original question (`laptops`, `arjn`, `Hyderabad`) and finds the real database values.
4. **Combine.** If the rewrite changed the question, entities are resolved again on the new wording so both agree. If something is ambiguous, the run **stops here** and asks the user (status `needs_clarification`).
5. **Generate SQL.** The model receives the schema, the (possibly rewritten) question, and a list of exact values to use (e.g. `'laptops' means products.product_name = 'Laptop'`). If the question cannot be answered from this schema it replies `CANNOT_ANSWER: <reason>` and the run ends (status `unanswerable`).
6. **Validate.** SQLGlot confirms the output is exactly one read-only `SELECT`. Failures go back to step 5 with the reason.
7. **Execute.** The query runs on the read-only connection. Database errors (unknown column, timeout, ...) go back to step 5 with the error message.
8. **Answer.** The model writes a short answer from the returned rows, mentioning assumptions and fuzzy matches. With streaming, the result rows are sent to the client *before* this step starts.
9. **Failure.** After 3 failed attempts the run ends with status `failed` and the last error.

**Clarification round trip.** Clarification is stateless: the server stores no conversation. The API returns the question and options; the client sends the **same question** again together with `clarification: {question, answer}`. The agent never asks twice in a row.

---

## Query Rewriting and Entity Resolution

### Query rewriting (`app/agents/query_rewriter.py`)

The rewriter returns one of three results:

| Status | Meaning | Example |
|---|---|---|
| `clear` | One obvious query. The question is used unchanged. | "How many orders did Priya place?" |
| `rewritten` | Vague but a sensible default exists. A precise question and the **assumptions** are returned and shown to the user. | "top customers" → "Top 5 customers by total revenue (price × quantity)" |
| `needs_clarification` | The question names no data at all, or the meanings would give very different answers. One question with 2-4 options is returned. | "show me everything" |

Design decisions:

- **Prefer a default plus a visible assumption over asking.** A needless clarifying question costs the user a full extra round trip. The prompt tells the model to ask only when no sensible default exists.
- **It never blocks a question.** If the model's JSON is malformed or the call fails, the original question continues through the workflow. Contradictory replies are corrected in code (for example, "needs clarification" with no question becomes "clear").
- **Only vague questions and clarification answers are handled.** The rewriter sees one question at a time; it does not use previous turns (see [Future Improvements](#future-improvements)).
- The rewriter can be switched off with `REWRITE_ENABLED=false`, which removes one LLM call.

### Entity extraction (`app/agents/entity_extractor.py`)

A small, fast model (`gpt-oss-20b`, low reasoning) extracts the names a user typed and the `table.column` each most likely belongs to. The reply is forced into a Pydantic model (`EntityExtraction`) with `with_structured_output`. The schema is included in the prompt so the model proposes real columns.

### Entity resolution (`app/tools/entity_lookup.py`)

Extraction is not resolution: the extractor finds the word `laptops`; the lookup finds out what the database calls it. Each entity is looked up in PostgreSQL in stages, stopping at the first stage that finds something:

| Stage | Method | Example |
|---|---|---|
| 1. exact | `lower(column) = lower(value)` | `rahul` → `Rahul` |
| 2. plural | singular forms of the value | `laptops` → `Laptop` |
| 3. partial | `ILIKE '%value%'` (wildcards in the input are escaped) | `board` → `Keyboard` |
| 4. fuzzy | `pg_trgm` similarity if the extension is installed; otherwise Python `difflib` over up to 5,000 distinct values | `arjn` → `Arjun` |

The provided `docker/postgres/init.sql` does not install `pg_trgm`, so the `difflib` path is used by default.

If nothing matches in the extractor's chosen column (or that column does not exist), the same stages run over **every other text column**, skipping columns whose names contain `email`, `password`, `token` or `secret`.

Each entity ends with one status:

| Status | Meaning | What happens |
|---|---|---|
| `resolved` | Exactly one value matched | The exact value is passed to the SQL generator |
| `ambiguous` | Several values matched (`board`), or one name is shared by several customers/products | Values matching several *different* things trigger a clarification; all candidates are given to the SQL generator |
| `not_found` / `invalid_attribute` | No match anywhere | The SQL generator is told not to substitute another value; the answer says the name was not found |
| `skipped` | Not a text column (dates, numbers) | No lookup |

**Current scope:** resolution works at the level of *values*, not individual rows. If three customers are all named "Rahul", the agent knows the name is shared (and says so) but does not ask which customer is meant.

**Safety:** table and column names come from the LLM, so they are only used after being checked against the real schema and are quoted as identifiers. Values are passed as bound parameters.

---

## SQL Validation and Execution

Generated SQL passes through independent layers, so no single failure is enough to cause damage:

| # | Layer | Where | Protects against |
|---|---|---|---|
| 1 | **SQLGlot validation** | `app/tools/sql_validator.py` | Anything that is not exactly one `SELECT` / `UNION` / `WITH ... SELECT`; `SELECT INTO`; `INSERT`/`UPDATE`/`DELETE`/`MERGE`/`DROP`/`ALTER`/`CREATE`/`TRUNCATE` hidden anywhere in the statement (for example inside a CTE) |
| 2 | **Read-only database user** | `docker/postgres/init.sql` | Granted `SELECT` only. Catches what parsing cannot, e.g. `SELECT nextval(...)` looks like a query but changes a sequence; the user has no permission to do it |
| 3 | **Read-only transaction** | `app/tools/sql_executor.py` | `SET TRANSACTION READ ONLY`; the transaction is always rolled back |
| 4 | **Statement timeout** | `app/tools/sql_executor.py` | `SET LOCAL statement_timeout = 10000` (10 s): one slow query cannot hold a connection |
| 5 | **Row limit** | `app/tools/sql_executor.py` | At most 100 rows are returned; one extra row is fetched to set a `truncated` flag |

`execute_sql()` never raises: it returns `{success, columns, rows, row_count, truncated, error}`. The database error message is what is fed back to the model on a retry.

**Retry policy:** up to `MAX_ATTEMPTS = 3` attempts in total (the first try plus two corrections). Validation failures and database errors are retried. A query that runs but returns the *wrong* answer is not detected by this loop; see [Benchmarking and Evaluation](#benchmarking-and-evaluation).

---

## Redis Caching Strategy

**What is cached:** the database **schema** (table names, column names and types, primary and foreign keys), stored as JSON.

| Property | Value |
|---|---|
| Key | `text2sql:schema:v1:<host>:<port>:<database>:<schema>` |
| Expiry | `SCHEMA_CACHE_TTL` seconds (default `3600`) |
| Warm-up | Loaded into Redis when the API starts (FastAPI `lifespan`) |
| Manual refresh | `POST /schema/refresh` (use after changing tables or columns) |
| If Redis is down | Falls back to reading PostgreSQL on each call; the app keeps working |

The key contains the database address and a version (`v1`), so switching `DATABASE_URL` can never serve another database's schema, and a format change can invalidate old entries.

**How this reduces repeated work.** Reading the schema from PostgreSQL runs several catalog queries per table. The schema rarely changes, but one question used to read it several times: once when the workflow starts, and once per extracted entity (the lookup validates `table.column` names against it). With the cache, all of these are Redis reads.

Measured locally (3 tables):

| | Without cache | With Redis cache |
|---|---:|---:|
| One schema read | ≈ 19 ms | ≈ 1 ms |
| PostgreSQL schema reads for a question with 2 entities | 3 | 0 |

The same Redis instance also stores the rate-limiter counters (`text2sql:rate_limit:<ip>`).

**What is not cached:** LLM responses and query results. Every question calls the models again (see [Future Improvements](#future-improvements)).

---

## Performance Optimizations

Latency is dominated by the LLM calls, so most optimizations target them. The tooling below was used to find the bottleneck first (see [Benchmarking](#benchmarking-and-evaluation)).

| Optimization | What was done | Why |
|---|---|---|
| **Model selection per task** | `gpt-oss-120b` with default reasoning for SQL generation; `gpt-oss-120b` with **low reasoning** for rewriting and answering; `gpt-oss-20b` with low reasoning for entity extraction | Reasoning models spend generation time on hidden "thinking" tokens. Profiling showed the rewriter spending most of its time there to decide that a clear question was clear. SQL generation keeps default reasoning because correctness matters most there. |
| **Smaller model was tried and rejected for rewriting** | On 13 test questions, `gpt-oss-120b` (low reasoning) gave the expected classification 13/13; `gpt-oss-20b` 10/13 (it asked needless clarifying questions) | A needless clarifying question costs a whole extra user round trip, far more than the latency saved |
| **Parallel nodes** | `rewrite_question` and `resolve_entities` run concurrently (LangGraph fan-out); `combine` waits for both | Removes one sequential LLM wait (and its queue time) from every question |
| **Conditional routing** | See below | Skips LLM calls that cannot change the outcome |
| **Redis schema cache** | See [above](#redis-caching-strategy) | Removes repeated PostgreSQL metadata queries |
| **SQLAlchemy connection pooling** | Admin engine: `pool_size=5`, `max_overflow=10`, `pool_pre_ping`, `pool_recycle=1800`. Read-only engine: `pool_pre_ping` with SQLAlchemy's default pool settings | Avoids opening a new connection per query; `pool_pre_ping` drops dead connections before use |
| **Response streaming** | SSE: progress events, then the result rows as soon as the query has run, then the answer token by token | Total time is unchanged; the user sees results earlier |
| **Latency measurement** | Per-request timing middleware, per-node timing decorator, request IDs in every log line | You can't optimize what you can't see |

**Conditional routing that avoids LLM calls**

- Ambiguous or too-vague questions end the run **before** SQL generation and answer generation (two LLM calls skipped).
- Questions the model reports as unanswerable end the run **before** answer generation.
- Entities are re-resolved after rewriting **only if the rewrite changed the question**. For clear questions (the common case) extraction runs once.
- Rewriting and entity resolution run once per question; retries loop only back to `generate_sql`.
- Invalid SQL is retried without being executed.
- `REWRITE_ENABLED=false` removes the rewriter call entirely.

A successful question still makes **four LLM calls** (rewrite, extract, generate SQL, answer), two of which run in parallel.

**Measured effect of individual changes** (small samples, see caveats in the next section):

| Change | Measured result |
|---|---|
| Rewriter on low reasoning | Rewriter hidden-reasoning tokens in the profiled calls: 243 / 74 / 131 → 67 / 34 / 39; rewriter node time averaged ≈ 916 ms → ≈ 676 ms |
| Parallel rewrite + resolve | The phase before SQL generation: ≈ 1,350 ms (916 + 434, sequential) → ≈ 640 ms average over 3 questions |
| Low reasoning for the answer step | Median call time ≈ 627 ms → ≈ 489 ms on 8 identical inputs; answers checked equivalent on those 8 cases |
| Streaming | **[PLACEHOLDER: time to first result row / first answer token not yet measured]** |
| Connection pooling | **[PLACEHOLDER: not measured]** |

---

## Benchmarking and Evaluation

### Latency: what has been measured

All numbers below are **live runs against Groq on a development machine**, with very small samples. Groq's queue time varied from about 50 to 450 ms per call between runs, so single questions varied by seconds. Treat them as indicative, not as a benchmark result.

**Per-node profile, before optimization** (3 questions, average):

| Node | Average |
|---|---:|
| `rewrite_question` | 916 ms |
| `generate_sql` | 800 ms |
| `generate_answer` | 502 ms |
| `resolve_entities` | 434 ms |
| `load_schema`, `validate_sql`, `execute_sql` | 3-6 ms each |
| **Total** | **2,667 ms** |

PostgreSQL, Redis and SQLGlot are negligible; nearly all the time is LLM calls.

**After the optimizations above** (the same 3 questions): average **1,791 ms** (1,840 / 1,858 / 1,676 ms).

**Smoke benchmark with `benchmark.py`** (5 sequential requests to `POST /query` on the Dockerized backend; the build running at the time may not have included the latest changes):

| Question | Latency |
|---|---:|
| Show all customers | 1,689 ms |
| Show all products | 1,764 ms |
| Find customers from Hyderabad | 2,135 ms |
| Count the total number of customers | 1,536 ms |
| Show all orders | 6,864 ms |
| **Average / P50** | **2,798 ms / 1,764 ms** |

The "Show all orders" outlier was not investigated.

**P95 latency target:** the design goal of a P95 below 1 second is **not met** by any measurement above: typical requests take roughly 1.5-2 s. With five samples, P95 is just the slowest request.

| Metric | Value |
|---|---|
| P50 / P95 / P99 over ≥ 100 requests | **[PLACEHOLDER: run `benchmark.py --runs 20` and fill in]** |
| Concurrent load test (N simultaneous users) | **[PLACEHOLDER: not done. `benchmark.py` sends sequential requests, so it is not a load test]** |
| Time to first token with streaming | **[PLACEHOLDER]** |

### Running the benchmark

```bash
# backend must be running; this makes live Groq calls
uv run python benchmark.py                 # 5 questions, once each
uv run python benchmark.py --runs 20       # the list 20 times = 100 requests
uv run python benchmark.py --url http://localhost:8000/query
```

The script times a request only if the HTTP status is 200 **and** the agent's own `status` is `"success"` (a failed answer also returns HTTP 200). On HTTP 429 it waits the `Retry-After` time and retries; the wait is not counted as latency. It prints average, P50, P95 and min/max, and warns when there are too few samples for P95.

### Where time is spent: how to see it yourself

Every request and every node logs its duration:

```text
2026-12-12 14:30:00,123 | INFO | app.core.timing | req=3f9a1c2e | node=generate_sql duration_ms=750.50
2026-12-12 14:30:00,901 | INFO | app.main | req=3f9a1c2e | agent status=success attempts=1 rows=3 duration_ms=1810.22
```

The values above are an illustration of the log format, not measurements.

### Accuracy: generation vs. execution

These are two different questions and they are measured differently:

| | SQL generation accuracy | SQL execution accuracy |
|---|---|---|
| **Asks** | Does the generated SQL *text* match a reference query? | Does running the generated SQL return the same *result* as the reference query? |
| **Method** | Exact or normalized string/AST match | Execute both, compare result sets |
| **Weakness** | Penalizes correct queries written differently (different aliases, join order, equivalent filters) | Can pass a wrong query that happens to return the same rows, especially on small tables |
| **Used for** | Debugging the model's output | The metric that matters to users |

This project does **not** measure either yet. The values it tracks are weaker:

- `is_valid` means the SQL passed the safety/syntax checks: it says nothing about correctness.
- `status = success` means the SQL **ran** and an answer was written. A query that joins the wrong tables or filters the wrong column runs fine and is reported as a success.

The retry loop fixes SQL that *fails*, not SQL that is *wrong*.

| Evaluation | Result |
|---|---|
| Labelled question set (question + reference SQL) | **[PLACEHOLDER: no evaluation dataset exists yet]** |
| Execution accuracy | **[PLACEHOLDER]** |
| Retry rate (share of questions needing > 1 attempt) | **[PLACEHOLDER: `attempts` is returned by the API; aggregate it over the evaluation set]** |

---

## Installation and Setup

### Prerequisites

- Python 3.13
- [uv](https://docs.astral.sh/uv/)
- Node.js (the frontend image uses Node 22)
- A [Groq API key](https://console.groq.com/)
- PostgreSQL and Redis. The simplest route is Docker Compose (next section). To run the backend directly on your machine you need your own PostgreSQL and Redis, because `compose.yml` deliberately does **not** publish their ports to the host.

### Backend

```bash
git clone https://github.com/<your-username>/<your-repo>.git
cd <your-repo>

uv sync                      # creates .venv and installs dependencies
cp .env.example .env         # then edit .env (see "Environment Variables")

uv run uvicorn app.main:app --reload
```

Interactive API docs: <http://localhost:8000/docs>

Ask a question from the terminal without the API:

```bash
uv run python -m app.graph.run_agent "Which customers live in Hyderabad?"
uv run python -m app.graph.run_agent        # interactive mode; type "exit" to quit
```

> `.env.example` ships with `REDIS_URL=redis://redis:6379/0`. The hostname `redis` only exists inside Docker. When running the backend on your machine, use `redis://localhost:6379/0`, otherwise every Redis check waits for a DNS failure and the rate limiter rejects requests (see [Error Handling and Security](#error-handling-and-security)).

### Frontend (development)

```bash
cd frontend
npm install
npm run dev                  # http://localhost:5173
```

In development, Vite proxies `/api/*` to `http://127.0.0.1:8000` (override with the `BACKEND_URL` environment variable), so no CORS configuration is needed.

### Tests

```bash
uv run pytest
```

- LLM calls are replaced by scripted fake models in `tests/conftest.py`: the suite does not call Groq. One test that does (`test_llm_invoke_returns_response`) is skipped unless `RUN_LIVE_TESTS=1`.
- Many tests run SQL against the real PostgreSQL read-only connection, and `tests/database/` needs a reachable Redis (skipped if there is none).
- The rate limiter is switched off for tests.
- **Known issue:** some integration tests assume specific sample rows (listed at the top of `tests/tools/test_entity_lookup.py`) that differ from the data in `docker/postgres/init.sql`. **[TODO: align the seed data and the tests]**

---

## Environment Variables

`.env.example`:

```dotenv
# --- Required ---------------------------------------------------------------
GROQ_API_KEY=your_groq_api_key_here

# Admin connection: used only to read the schema (tables, columns, keys)
DATABASE_URL=postgresql+psycopg://postgres:your_password@localhost:5432/postgres
# Read-only connection: used for entity lookups and for executing generated SQL
READONLY_DATABASE_URL=postgresql+psycopg://sql_agent_user:your_readonly_password@localhost:5432/postgres

# Redis (use redis://redis:6379/0 inside Docker Compose)
REDIS_URL=redis://localhost:6379/0

# --- Docker Compose only ----------------------------------------------------
# Compose builds the two database URLs from these two values
POSTGRES_PASSWORD=your_postgres_password
DB_PASSWORD=your_db_password        # must match the password of sql_agent_user (see note below)

# --- Optional (defaults shown) ----------------------------------------------
# LOG_LEVEL=INFO                    # DEBUG also logs /health checks
# CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173
# SCHEMA_CACHE_TTL=3600             # seconds before the cached schema expires
# RATE_LIMIT_REQUESTS=10            # requests allowed per window, per client IP
# RATE_LIMIT_WINDOW_SECONDS=60
# REWRITE_ENABLED=true              # false skips the query-rewriting LLM call
# VITE_API_BASE_URL=http://localhost:8000   # frontend build argument (Docker Compose)
```

| Variable | Used by | Notes |
|---|---|---|
| `GROQ_API_KEY` | `app/agents/llm.py` | Required |
| `DATABASE_URL` | `app/database/connection.py` | Must start with `postgresql+psycopg://` |
| `READONLY_DATABASE_URL` | `app/database/readonly_connection.py` | The app fails at start-up if it is missing |
| `REDIS_URL` | `app/database/redis_client.py` | Default `redis://localhost:6379/0` |
| `POSTGRES_PASSWORD`, `DB_PASSWORD` | `compose.yml` | Compose only |
| `LOG_LEVEL` | `app/core/logging_config.py` | Default `INFO` |
| `CORS_ORIGINS` | `app/main.py` | Comma-separated browser origins allowed to call the API |
| `SCHEMA_CACHE_TTL` | `app/database/schema_cache.py` | Default `3600` |
| `RATE_LIMIT_REQUESTS`, `RATE_LIMIT_WINDOW_SECONDS` | `app/core/rate_limit.py` | Defaults `10` and `60` |
| `REWRITE_ENABLED` | `app/graph/nodes.py` | Default `true` |
| `VITE_API_BASE_URL` | `frontend/Dockerfile`, `frontend/src/api.js` | Set at **build** time; defaults to `/api` (the Vite dev proxy) when empty |
| `BACKEND_URL` | `frontend/vite.config.js` | Target of the dev proxy; default `http://127.0.0.1:8000` |
| `RUN_LIVE_TESTS` | tests | Set to `1` to run the test that calls Groq |

**Never commit `.env`.** It is listed in `.gitignore`.

---

## Running with Docker Compose

`compose.yml` starts four services:

| Service | Image / build | Exposed on the host |
|---|---|---|
| `postgres` | `postgres:16-alpine`, initialised from `docker/postgres/init.sql` | *nothing* (internal network only) |
| `redis` | `redis:7-alpine` | *nothing* (internal network only) |
| `backend` | `./Dockerfile` (Python 3.13 + uv, non-root user) | `8000` |
| `frontend` | `./frontend/Dockerfile` (multi-stage build, served with `vite preview`) | `80` |

Create a `.env` with at least these three values (Compose reads it):

```dotenv
GROQ_API_KEY=your_groq_api_key_here
POSTGRES_PASSWORD=choose_a_password
DB_PASSWORD=choose_a_password_for_the_read_only_user
```

> **Important:** `docker/postgres/init.sql` creates the read-only role with the password written in its `CREATE ROLE sql_agent_user ... PASSWORD '...'` line. **Change that line to your own password and set `DB_PASSWORD` to the same value.** The script only runs when the database volume is empty; if you change it later, run `docker compose down -v` first (this deletes the database volume).

Start everything:

```bash
docker compose up --build -d
docker compose ps            # postgres, redis and backend should become "healthy"
docker compose logs -f backend
```

| URL | What |
|---|---|
| <http://localhost> | Frontend |
| <http://localhost:8000/docs> | Interactive API docs |
| <http://localhost:8000/health> | Health check |

The backend container reports healthy when `/health` succeeds, and `/health` runs `SELECT 1` with the read-only user, so *healthy* means the API is up **and** can reach the database. The frontend starts only after the backend is healthy.

The sample database (`customers`, `products`, `orders`) contains a few rows created by `init.sql`. To use your own data, replace `init.sql` or point `DATABASE_URL` and `READONLY_DATABASE_URL` at your database and create a `SELECT`-only user for it.

Stop everything:

```bash
docker compose down          # keep the database volume
docker compose down -v       # also delete the database volume
```

---

## API Documentation

Interactive docs are served by FastAPI at `/docs`. The values in the examples below are illustrative (model wording varies from run to run).

| Method | Path | Purpose | Rate limited |
|---|---|---|---|
| `GET` | `/` | Service message | no |
| `GET` | `/health` | Database connectivity check | no |
| `GET` | `/schema` | Schema as the agent sees it (from the Redis cache) | no |
| `POST` | `/schema/refresh` | Re-read the schema from PostgreSQL and update the cache | no |
| `POST` | `/query` | Ask a question, get one complete response | yes |
| `POST` | `/query/stream` | Same, streamed as Server-Sent Events | yes |

The rate limiter allows `RATE_LIMIT_REQUESTS` (default 10) requests per `RATE_LIMIT_WINDOW_SECONDS` (default 60) per client IP, counted across both query endpoints together.

### `POST /query`

Request:

```bash
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"question": "Which customers live in Hyderabad?"}'
```

Response (`200`; with the sample data from `init.sql`):

```json
{
  "question": "Which customers live in Hyderabad?",
  "status": "success",
  "answer": "Three customers live in Hyderabad: Rahul, Sneha and Vikram.",
  "sql": "SELECT name FROM customers WHERE city = 'Hyderabad'",
  "is_valid": true,
  "attempts": 1,
  "columns": ["name"],
  "rows": [{"name": "Rahul"}, {"name": "Sneha"}, {"name": "Vikram"}],
  "row_count": 3,
  "truncated": false,
  "entities": [
    {
      "value": "Hyderabad",
      "entity_type": "city",
      "status": "resolved",
      "match_type": "exact",
      "matches": [{"value": "Hyderabad", "attribute": "customers.city"}],
      "message": "'Hyderabad' -> 'Hyderabad' (exact match)."
    }
  ],
  "rewritten_question": null,
  "assumptions": [],
  "clarification": null
}
```

`status` is one of:

| `status` | Meaning |
|---|---|
| `success` | SQL ran; `answer` summarises the rows |
| `unanswerable` | The question is not answerable from this database; `answer` says why |
| `needs_clarification` | See below |
| `failed` | No working SQL after 3 attempts |
| `error` | Unexpected problem while running the agent (e.g. LLM unreachable) |

All of these return HTTP **200**: check `status`, not just the HTTP code.

### Clarification flow

Step 1. An ambiguous question (illustrative response; the options are written by the model):

```bash
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"question": "Show me everything"}'
```

```json
{
  "question": "Show me everything",
  "status": "needs_clarification",
  "answer": "Which data would you like to see?",
  "sql": null,
  "clarification": {
    "question": "Which data would you like to see?",
    "options": ["All customers", "All orders", "All products"]
  }
}
```

(Other fields are present with their empty defaults.)

Step 2. Send the **same question** plus the user's choice:

```bash
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{
        "question": "Show me everything",
        "clarification": {
          "question": "Which data would you like to see?",
          "answer": "All customers"
        }
      }'
```

When a rewrite happened, the response includes `rewritten_question` and `assumptions`, so the user can see how the question was interpreted.

### `POST /query/stream`

Same request body as `/query`; the response is `text/event-stream`:

```bash
curl -N -X POST http://localhost:8000/query/stream \
  -H "Content-Type: application/json" \
  -d '{"question": "Which customers live in Hyderabad?"}'
```

| Event | When | Data |
|---|---|---|
| `progress` | A workflow step starts | `{"step": "generate_sql", "label": "Writing SQL"}` |
| `result` | The query has run, **before** the answer is written | `{"sql", "columns", "rows", "row_count", "truncated"}` |
| `token` | Each piece of the answer text | `{"text": "Three cust"}` |
| `done` | Always last | The complete response, identical in shape to `POST /query` |

Only the answer step is streamed; tokens from the rewriter, extractor and SQL generator are internal and never sent.

### `GET /health`, `GET /schema`, `POST /schema/refresh`

```json
// GET /health
{"status": "ok", "database": "connected"}

// GET /schema  (and POST /schema/refresh)
{"tables": {"customers": {"columns": [...], "primary_key": [...], "foreign_keys": [...]}},
 "schema_text": "customers(\n    customer_id INTEGER PRIMARY KEY, ...\n)"}
```

### Errors

Every error uses the same body, and `request_id` matches the `X-Request-ID` response header and the server logs:

```json
{"detail": "Rate limit exceeded. Please try again in 42 seconds.", "request_id": "3f9a1c2e"}
```

| HTTP status | When |
|---|---|
| `422` | Invalid request body; `detail` is a list of `{loc, msg, type}` |
| `429` | Rate limit exceeded; includes a `Retry-After` header |
| `503` | Database unreachable, or Redis unreachable for the rate limiter |
| `500` | Unexpected server error (generic message; details only in the logs) |
| `404`, `405` | Unknown path, wrong method |

---

## Frontend Overview

A single-page React app (React 19, Vite) in `frontend/`.

- **Question box** with example questions (Enter submits, Shift+Enter adds a line).
- **Streaming result card**: a progress label ("Writing SQL", "Running the query", ...) while the agent works, then the SQL and the results table as soon as rows arrive, then the answer typing out as markdown.
- **"Interpreted as" panel**: the rewritten question, the assumptions made, and chips showing how typed names were resolved (e.g. `laptops → Laptop`).
- **Clarification card**: option buttons plus a free-text field; choosing re-sends the original question with the answer.
- **Schema sidebar** (tables, columns, primary/foreign keys) and a list of the last 20 questions.
- **Status indicator** showing whether the backend is reachable.
- Light and dark themes follow the system setting; the layout stacks on small screens.

`frontend/src/api.js` reads the SSE stream with `fetch` (the browser's `EventSource` only supports `GET`), and a new question cancels the one still streaming.

The Docker image builds the app and serves it with `vite preview`. Vite's documentation describes this as a way to preview a production build, not as a production web server; a dedicated static server (e.g. Nginx) would be the next step for real deployments.

---

## Error Handling and Security

### Error handling

- **One error format** (`{"detail", "request_id"}`) for validation, HTTP, database and unexpected errors, via global exception handlers (`app/core/errors.py`).
- **Unexpected exceptions** become a generic 500; the traceback is written to the log with the request ID. Responses never contain stack traces, SQL, hostnames or passwords.
- **The catch-all lives in the request middleware**, so even error responses carry the CORS headers; otherwise a browser would show a CORS error instead of the real one.
- **Agent-level problems** (`failed`, `error`, `unanswerable`) are returned as normal responses with a `status`, and logged as warnings.
- **Graceful degradation:** if Redis is down, the schema cache falls back to PostgreSQL. If the rewriter or entity extractor fails, the question continues without them.
- **Logging:** every line has the format `timestamp | level | module | req=<id> | message`; every HTTP request logs method, path, status and duration; every graph node logs `node=<name> duration_ms=<n>`. The user's question text is never logged. `/health` is logged at `DEBUG` level so Docker's health checks do not flood the log.

### Security measures

- **Read-only access:** separate `SELECT`-only database role, validation, read-only transaction, timeout and row limit (see [SQL Validation and Execution](#sql-validation-and-execution)).
- **Injection:** entity values are bound parameters; LLM-supplied table and column names are checked against the real schema and quoted; wildcard characters in values are escaped.
- **Rate limiting:** Redis counter per client IP (default 10 requests per 60 s) on both query endpoints, implemented as an atomic Lua script. It is **fail-closed**: if Redis is unreachable the request is rejected with 503, so a broken limiter cannot let the Groq quota be drained.
- **CORS** allow-list (`CORS_ORIGINS`), limited to `GET`/`POST` and the `Content-Type` header.
- **Request IDs:** a client-supplied `X-Request-ID` is accepted only if it is short and alphanumeric, so it cannot inject fake log lines.
- **Containers:** the backend runs as a non-root user; PostgreSQL and Redis are not published to the host.
- **Secrets:** `.env` is git-ignored and excluded from Docker images.

### Known limitations

- **No authentication.** Anyone who can reach the API can query the database it points to; the sample database contains no sensitive data.
- **The rate limit is per connection IP.** Behind a reverse proxy or Docker's network gateway, many users can appear as one IP and share a single budget. `X-Forwarded-For` is deliberately not trusted because any client can forge it. A fixed window also allows a short burst of up to twice the limit across a window boundary.
- **Redis down means the query endpoints are down** (fail-closed by design).
- **The sample read-only role password is hard-coded in `init.sql`**; change it before using the stack for anything beyond local development.
- **Validation is syntactic.** It cannot tell a correct query from a wrong one; see [accuracy](#accuracy-generation-vs-execution).

---

## Future Improvements

- **Conversational follow-ups.** Questions like "now only the ones from Chennai" need the previous turns; today each question is rewritten on its own. This needs conversation history sent with each request.
- **Human-in-the-loop with LangGraph checkpointing.** Clarification is currently stateless (the client re-sends the question). Using LangGraph's `interrupt()`/`Command(resume=...)` with a checkpointer would let the graph pause and resume server-side.
- **Row-level disambiguation.** Today "Rahul" shared by three customers is reported as ambiguous, but the user is not asked which customer is meant.
- **Evaluation harness.** A labelled question set with reference SQL, reporting execution accuracy, retry rate and failure categories.
- **Proper load testing** with concurrent users, and P95/P99 reporting.
- **Caching beyond the schema:** query results or repeated questions, with a clear invalidation strategy.
- **Metrics and dashboards** (e.g. Prometheus and Grafana) for request counts, error rate and latency percentiles.
- **Authentication and per-user rate limits;** a sliding-window limiter.
- **A production frontend server** (e.g. Nginx) instead of `vite preview`.
- **Align sample data and tests** so the full test suite passes against the Docker sample database.
- Reduce latency further; the largest remaining costs are the sequential `generate_sql` → `generate_answer` calls and Groq queue time.

---

## Learning Outcomes

Building this project covered:

- Designing a multi-step **LLM workflow as a graph** (LangGraph): shared typed state, conditional edges, cycles for retry, and parallel fan-out/fan-in.
- Using **multiple models** for different tasks and checking each choice against test cases instead of assuming.
- **Structured LLM output** with Pydantic, and defensive parsing for models that return malformed JSON.
- **Safe SQL execution** for untrusted, model-generated queries: layered defenses (parsing, database permissions, read-only transactions, timeouts, row limits).
- **Entity resolution** against a live database (exact, plural, partial, fuzzy matching) and the difference between extracting a name and resolving it.
- **Profiling before optimizing:** per-node timing, token counts and Groq's own queue/generation timings, to see that LLM calls (not the database) dominate latency.
- **Caching and graceful degradation** with Redis, including cache keys, expiry and fallbacks.
- **FastAPI** middleware, dependencies, exception handlers, lifespan events and Server-Sent Events streaming.
- **Rate limiting** with atomic Redis scripts, and the fail-open vs. fail-closed trade-off.
- **Docker and Docker Compose:** multi-stage builds, health checks, startup ordering, internal networking.
- **Testing LLM applications** with scripted fake models.
- The difference between **SQL that runs and SQL that is correct**, and why execution accuracy needs a labelled dataset.



**Author:** **[PLACEHOLDER: your name and links (GitHub, LinkedIn)]**
