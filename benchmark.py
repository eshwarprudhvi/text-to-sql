"""Latency benchmark for POST /query (live: every question calls Groq).

    uv run python benchmark.py                 # 5 questions, once each
    uv run python benchmark.py --runs 4        # the list 4 times = 20 requests
    uv run python benchmark.py --url http://localhost:8000/query

Only requests that really succeeded are timed: HTTP 200 AND the agent's own
status == "success" (a failed or refused answer returns 200 too). Anything
else is listed separately and left out of the statistics.

The API allows 10 requests/minute per IP (app/core/rate_limit.py). On a 429 this
script waits the time the server asks for and retries; that wait is never
counted as latency.
"""

import argparse
import math
import statistics
import time

import httpx

QUESTIONS = [
    "Show all customers",
    "Show all products",
    "Find customers from Hyderabad",
    "Count the total number of customers",
    "Show all orders",
]

MAX_429_RETRIES = 3


def percentile(sorted_values: list[float], p: float) -> float:
    """Nearest-rank percentile: the smallest value that p% of requests are at or below."""
    return sorted_values[max(math.ceil(p / 100 * len(sorted_values)) - 1, 0)]


def timed_request(client: httpx.Client, url: str, question: str) -> tuple[float, str]:
    """Return (milliseconds, problem). `problem` is "" when the request succeeded."""
    for _ in range(MAX_429_RETRIES + 1):
        start = time.perf_counter()
        try:
            response = client.post(url, json={"question": question})
        except httpx.HTTPError as error:
            return 0.0, f"{type(error).__name__}: {error}"
        elapsed = (time.perf_counter() - start) * 1000

        if response.status_code == 429:
            wait = int(response.headers.get("Retry-After", "5"))
            print(f"    rate limited, waiting {wait}s (not counted)")
            time.sleep(wait)
            continue

        if response.status_code != 200:
            detail = response.json().get("detail") if response.content else ""
            return elapsed, f"HTTP {response.status_code}: {detail}"

        status = response.json().get("status")
        if status != "success":
            return elapsed, f"agent status={status}"
        return elapsed, ""

    return 0.0, "still rate limited after retries"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--url", default="http://localhost:8000/query")
    parser.add_argument("--runs", type=int, default=1, help="times to repeat the question list")
    args = parser.parse_args()

    latencies: list[float] = []
    problems: list[tuple[str, str]] = []

    with httpx.Client(timeout=60) as client:
        for run in range(args.runs):
            for question in QUESTIONS:
                ms, problem = timed_request(client, args.url, question)
                if problem:
                    problems.append((question, problem))
                    print(f"  FAIL  {question}\n        {problem}")
                else:
                    latencies.append(ms)
                    print(f"  {ms:7.0f} ms  {question}")

    print()
    if not latencies:
        print("No successful requests: nothing to report.")
    else:
        ordered = sorted(latencies)
        print(f"Successful requests: {len(ordered)}   Failed: {len(problems)}")
        print(f"  Average : {statistics.mean(ordered):7.0f} ms")
        print(f"  P50     : {statistics.median(ordered):7.0f} ms")
        print(f"  P95     : {percentile(ordered, 95):7.0f} ms")
        print(f"  Min/Max : {ordered[0]:.0f} / {ordered[-1]:.0f} ms")
        if len(ordered) < 20:
            print(f"\n  Only {len(ordered)} samples: P95 is simply the slowest request. "
                  "Use --runs 4 or more before trusting it.")

    if problems:
        print(f"\n{len(problems)} request(s) failed; see FAIL lines above.")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
