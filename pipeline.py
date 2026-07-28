"""
pipeline.py

Core orchestration module for the vendor lookup pipeline (renamed from
test.py - this is the shared engine, not a test file):
    user query -> feature.extract_fields() -> sql_query.generate_sql_query()
    -> run against vendor_data_v2 -> describe.describe_results() -> bundle.

process_query() is the one function every front end calls:
    - app_fastapi.py's /chatbot endpoint calls it, and owns ALL persistence
      (queries_log.json, per-query data files, Excel export) itself - this
      module intentionally has no file-writing side effects for the
      RESULT data, since app_fastapi.py is the only interface that gets
      shipped to other teams (frontend devs get the endpoint, not this
      module or the Streamlit test client).
    - app.py (Streamlit) doesn't import this module at all - it only
      talks to the /chatbot HTTP endpoint.
    - This file's own __main__ block below is a lightweight CLI for
      quick manual testing without spinning up the API; it does not save
      anything to disk either, it just prints.

Caching (the one thing this module DOES persist to disk, since it's an
internal performance optimization, not a client-facing deliverable):
    A persistent cache (query_cache.json under CACHE_DIR) stores
    {"extracted_fields", "sql", "params"} keyed by a normalized version of
    the query text. On a repeat query, extract_fields() (the LLM call) and
    generate_sql_query() are skipped entirely and the cached values are
    reused - run_query() still executes fresh every time regardless of
    cache hit/miss, since the underlying DB data can change between calls.
"""

import json
from pathlib import Path

from feature import extract_fields
from sql_query import generate_sql_query, run_query
from describe import describe_results

CACHE_DIR = Path(__file__).resolve().parent / "cache"
CACHE_FILE = CACHE_DIR / "query_cache.json"


def _normalize_cache_key(user_query: str) -> str:
    """Case/whitespace-insensitive cache key so trivial retyping still
    hits the cache (e.g. 'Vendors In India' == 'vendors in india')."""
    return " ".join(user_query.strip().lower().split())


def _load_cache() -> dict:
    if not CACHE_FILE.exists():
        return {}
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        # A corrupted cache file should never break querying - just start fresh.
        return {}


def _save_cache(cache: dict) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, default=str)


def _get_cached(user_query: str):
    """Return (extracted_fields, sql, params) if this query was seen
    before, else None."""
    cache = _load_cache()
    entry = cache.get(_normalize_cache_key(user_query))
    if entry is None:
        return None
    return entry["extracted_fields"], entry["sql"], entry["params"]


def _store_in_cache(user_query: str, extracted: dict, sql: str, params: list) -> None:
    cache = _load_cache()
    cache[_normalize_cache_key(user_query)] = {
        "original_query": user_query,
        "extracted_fields": extracted,
        "sql": sql,
        "params": params,
    }
    _save_cache(cache)


def process_query(user_query: str) -> dict:
    """Run one query end-to-end and return the full result bundle.

    Checks the persistent cache first: on a hit, extract_fields() (the LLM
    call) and generate_sql_query() are both skipped and the cached values
    are reused. run_query() always executes fresh regardless, since cached
    SQL/params don't imply cached (possibly stale) row data.

    Purely functional otherwise - no files are written for the result
    itself. Callers (e.g. app_fastapi.py) own persistence.
    """
    cached = _get_cached(user_query)
    if cached is not None:
        extracted, sql, params = cached
        from_cache = True
    else:
        extracted = extract_fields(user_query)
        sql, params = generate_sql_query(extracted)
        _store_in_cache(user_query, extracted, sql, params)
        from_cache = False

    try:
        rows = run_query(extracted)
        error = None
    except Exception as e:
        rows = []
        error = str(e)

    description = describe_results(user_query, extracted, rows) if error is None else None

    return {
        "query": user_query,
        "extracted_fields": extracted,
        "sql": sql,
        "params": params,
        "row_count": len(rows),
        "rows": rows,
        "description": description,
        "error": error,
        "from_cache": from_cache,
    }


def print_result(result: dict):
    print("\n" + "=" * 80)
    if result["error"]:
        print(f"QUERY FAILED: {result['error']}")
        print("=" * 80)
        return

    print("ANSWER" + (" (from cache)" if result.get("from_cache") else ""))
    print("=" * 80)
    print(result["description"])

    print("\n" + "=" * 80)
    print("EXTRACTED FIELDS")
    print("=" * 80)
    print(json.dumps(result["extracted_fields"], indent=2))

    print("\n" + "=" * 80)
    print("GENERATED SQL")
    print("=" * 80)
    print(result["sql"])
    print("\nParams:")
    print(json.dumps(result["params"], indent=2))

    print("\n" + "=" * 80)
    print(f"RAW RESULTS ({result['row_count']} rows)")
    print("=" * 80)
    print(json.dumps(result["rows"], indent=2, default=str))
    print("=" * 80)


if __name__ == "__main__":
    print("Vendor Query Pipeline (CLI - prints only, does not save to disk)")
    print("Type 'exit' or 'quit' to stop.\n")

    while True:
        user_query = input("Enter your query: ").strip()

        if user_query.lower() in {"exit", "quit"}:
            print("Exiting...")
            break

        if not user_query:
            print("Please enter a valid query.\n")
            continue

        try:
            result = process_query(user_query)
            print_result(result)
            print("-" * 80)
        except Exception as e:
            print(f"\nError: {e}\n")