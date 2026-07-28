"""
app_fastapi.py

FastAPI front-end for the vendor lookup pipeline defined in pipeline.py:
    user query -> pipeline.process_query() -> respond + persist.

This is the ONLY interface shipped to other teams (frontend devs get this
endpoint, not pipeline.py or the Streamlit test client) - so ALL result
persistence lives here, not in pipeline.py. Everything is saved under an
"outputs/" folder next to this file:
    - outputs/queries_log.json         - combined, human-readable log of every query
    - outputs/query_<n>.json            - per-query raw row data
    - outputs/excel_exports/output_<timestamp>.xlsx - per-query Excel export

pipeline.py itself has no file-writing side effects for result data (it
does maintain its own internal query cache on disk, but that's a private
performance optimization, not part of the response contract).

Endpoint:
    POST /chatbot
        body: {"query": "get me vendors providing Clinical Data from India"}
        returns: the full result bundle from process_query(), plus:
                 "saved_path" - path to this query's query_<n>.json
                 "excel_path" - path to this query's output_<timestamp>.xlsx

Run with:
    uvicorn app_fastapi:app --reload --host 0.0.0.0 --port 8000

Then:
    curl -X POST http://localhost:8000/chatbot \
         -H "Content-Type: application/json" \
         -d '{"query": "address of vendor IQVIA"}'
"""

import json
from datetime import datetime
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from groq import Groq
from pydantic import BaseModel, Field
from database.normalized_db import load_vendor_data
from metadata.metadata import build_metadata
import feature
from config import GROQ_API_KEY, GROQ_MODEL_NAME
from pipeline import process_query

OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"
LOG_FILE = OUTPUT_DIR / "queries_log.json"
EXCEL_OUTPUT_DIR = OUTPUT_DIR / "excel_exports"

app = FastAPI(
    title="AIDER CHATBOT API",
    description="Natural-language vendor lookup over vendor_data_v2.",
    version="1.0.0",
)

# Wide-open CORS so any front end (a JS client, curl, etc.) can call this -
# tighten allow_origins to specific domains before production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatbotRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Plain-English vendor query")


class ChatbotResponse(BaseModel):
    query: str
    extracted_fields: dict
    sql: str
    params: list
    row_count: int
    rows: list
    description: str | None
    error: str | None
    from_cache: bool = False
    is_greeting: bool = False
    saved_path: str | None
    excel_path: str | None


# ==========================================================
# Persistence - owned entirely by this endpoint
# ==========================================================

def _next_query_index() -> int:
    """
    Look at existing query_<n>.json files under OUTPUT_DIR and return the
    next free index, so files number sequentially (query_1.json,
    query_2.json, ...) across runs instead of restarting from 1 each time.
    """
    existing = OUTPUT_DIR.glob("query_*.json")
    max_index = 0
    for path in existing:
        stem = path.stem  # "query_3"
        suffix = stem.removeprefix("query_")
        if suffix.isdigit():
            max_index = max(max_index, int(suffix))
    return max_index + 1


def _append_to_log(result: dict) -> None:
    """
    Add {"user_query", "sql_query", "description"} to the combined log.

    queries_log.json holds a single JSON array, kept pretty-printed for
    readability - so this reads the existing array (if any), appends the
    new entry, and rewrites the whole file with indent=2. If the file is
    missing or corrupted, it starts fresh rather than crashing the run.
    """
    if LOG_FILE.exists():
        try:
            with open(LOG_FILE, "r", encoding="utf-8") as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = []
        except (json.JSONDecodeError, OSError):
            entries = []
    else:
        entries = []

    entries.append({
        "user_query": result["query"],
        "sql_query": result["sql"],
        "description": result["description"],
    })

    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, default=str)


def _save_query_data(result: dict, index: int) -> Path:
    """Save {"query", "data"} for this single query to its own numbered
    file, where "data" is the raw list of returned rows."""
    filename = OUTPUT_DIR / f"query_{index}.json"
    payload = {
        "query": result["query"],
        "data": result["rows"],
    }
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)
    return filename


def save_result(result: dict) -> Path:
    """
    Save this query's results in two places:
      - add an entry to queries_log.json (pretty-printed, combined, all queries)
      - write a new query_<n>.json with just this query's raw row data

    Returns the path to the per-query data file.
    """
    OUTPUT_DIR.mkdir(exist_ok=True)
    _append_to_log(result)
    index = _next_query_index()
    return _save_query_data(result, index)


def _flatten_for_export(rows: list) -> list:
    """
    Turn nested JSONB values (dicts/lists) into flat, readable strings for
    Excel, e.g.:
        {"Japan": "...", "Germany": "..."} -> "Japan, Germany"
        ["Clinical Data", "Claims Data"]    -> "Clinical Data, Claims Data"
    Excel can't hold nested structures in a cell. The internal "id" column
    is dropped - it has no user-facing meaning.
    """
    flat_rows = []
    for row in rows:
        flat_row = {}
        for col, value in row.items():
            if col == "id":
                continue
            if isinstance(value, dict):
                flat_row[col] = ", ".join(str(k) for k in value.keys())
            elif isinstance(value, list):
                flat_row[col] = ", ".join(str(v) for v in value)
            else:
                flat_row[col] = value
        flat_rows.append(flat_row)
    return flat_rows


def _save_excel(rows: list) -> Path | None:
    """
    Write the FULL fetched data (every column) to
    outputs/excel_exports/output_<timestamp>.xlsx.
    Returns None (and skips writing) if there are no rows to export.
    """
    if not rows:
        return None

    EXCEL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = EXCEL_OUTPUT_DIR / f"output_{timestamp}.xlsx"

    df = pd.DataFrame(_flatten_for_export(rows))
    with pd.ExcelWriter(filename, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Results")

    return filename


# ==========================================================
# Greeting detection - small LLM call, no pipeline run
# ==========================================================
#
# A tiny, separate LLM call (NOT the extraction model's job) that:
#   1. Decides whether the message is just a greeting/small-talk opener
#      ("hi", "hii", "heyyy", "yo", "good morning", etc. - including
#      misspellings/elongations a regex would miss) vs. an actual vendor
#      query.
#   2. If it IS a greeting, writes a short, natural reply that introduces
#      the chatbot, using the CHATBOT_INFO baked into the prompt below -
#      so the wording can vary naturally instead of being a single fixed
#      canned string, while staying accurate about real capabilities.
#
# Kept intentionally small/cheap (json_object mode, temperature 0 for the
# is_greeting decision) - this must not become a second full extraction
# call. If it's NOT a greeting, the pipeline runs exactly as normal.

_greeting_client = Groq(api_key=GROQ_API_KEY)

CHATBOT_INFO = """
You are the greeting responder for the AIDER Chatbot, a natural-language
vendor lookup assistant over a vendor database.

What the chatbot actually does:
- Finds vendors by country/region, data product, therapeutic area, data
  categorization, market research type, source type (open/paid), parent
  company, or key clients.
- Looks up a specific named vendor's website, address, contact info,
  description, or parent company.
- Counts vendors matching a filter, optionally broken down by a field
  (e.g. "how many vendors per country").

Example queries a user could ask next:
- "get me vendors providing Clinical Data from India"
- "address of vendor IQVIA"
- "how many open vendors are there per therapeutic area"
"""

_GREETING_SYSTEM_PROMPT = f"""
You classify a single user message for a vendor-lookup chatbot.

Decide if the message is ONLY a greeting or small-talk opener - things
like "hi", "hii", "heyy", "hello", "yo", "sup", "good morning", "howdy",
including misspellings, repeated letters, or extra punctuation - with NO
actual vendor question in it.

If the message ALSO contains a real request (e.g. "hi, get me vendors
from japan"), it is NOT a pure greeting - treat is_greeting as false, so
the real pipeline can handle it.

If is_greeting is true, write a short, warm, natural 2-4 sentence reply
(as the "response" field) that welcomes the user and explains what the
chatbot can do, based on this reference info:
{CHATBOT_INFO}
Vary the wording naturally - don't just repeat the reference info
verbatim. Keep it concise, friendly, and include 1-2 example queries.

If is_greeting is false, set "response" to an empty string.

Return ONLY valid JSON, no markdown, in exactly this shape:
{{"is_greeting": true or false, "response": "..."}}
"""


def _check_greeting(user_query: str):
    """
    Ask the small LLM whether user_query is a bare greeting.
    Returns the reply string if it is, otherwise None (so the caller
    falls through to the normal pipeline).

    Fails safe: if the LLM call itself errors out (rate limit, network,
    bad JSON, etc.), treat it as "not a greeting" rather than blocking
    the user's actual query.
    """
    try:
        response = _greeting_client.chat.completions.create(
            model=GROQ_MODEL_NAME,
            temperature=0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _GREETING_SYSTEM_PROMPT},
                {"role": "user", "content": user_query},
            ],
        )
        result = json.loads(response.choices[0].message.content)
        if result.get("is_greeting"):
            return result.get("response") or CHATBOT_INFO.strip()
        return None
    except Exception:
        return None


@app.post("/admin/load-database")
def load_database():
    """
    Reload vendor_data_v2 from data/aider_database.json.
    DESTRUCTIVE: truncates the table first, then reloads from the file.
    """
    try:
        result = load_vendor_data()
        return result
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DB load failed: {e}")


@app.post("/admin/refresh-metadata")
def refresh_metadata():
    """
    Rebuild vendor_metadata.json from the current vendor_data_v2 contents,
    then invalidate feature.py's in-memory cache so the next query uses
    the fresh values immediately (no server restart needed).
    """
    try:
        metadata = build_metadata()
        feature.reset_metadata_cache()
        return {
            "status": "ok",
            "fields": list(metadata.keys()),
            "counts": {k: len(v) for k, v in metadata.items()},
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Metadata refresh failed: {e}")

# ==========================================================
# Endpoint
# ==========================================================

@app.post("/chatbot", response_model=ChatbotResponse)
def chatbot(request: ChatbotRequest):
    """
    Run one query end-to-end through pipeline.process_query(), then persist
    it (queries_log.json + query_<n>.json + output_<timestamp>.xlsx).

    A bare greeting ("hi", "hii", "heyyy", "good morning", etc.) is caught
    by a small LLM classifier and skips the pipeline and persistence
    entirely, replying with a short intro to the chatbot instead.
    """
    query = request.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query must not be empty.")

    greeting_reply = _check_greeting(query)
    if greeting_reply is not None:
        return ChatbotResponse(
            query=query,
            extracted_fields={},
            sql="",
            params=[],
            row_count=0,
            rows=[],
            description=greeting_reply,
            error=None,
            from_cache=False,
            is_greeting=True,
            saved_path=None,
            excel_path=None,
        )

    try:
        result = process_query(query)
    except Exception as e:
        # Extraction/SQL-build failures that happen before process_query's
        # own try/except (e.g. the LLM call itself failing) land here.
        raise HTTPException(status_code=500, detail=f"Pipeline error: {e}")

    saved_path = None
    excel_path = None
    if result.get("error") is None:
        try:
            saved_path = str(save_result(result))
        except Exception as e:
            # Don't fail the whole request just because saving to disk
            # failed - the user still gets their answer back.
            saved_path = None
            result["_save_warning"] = f"Result was not saved to disk: {e}"

        try:
            excel_file = _save_excel(result.get("rows", []))
            excel_path = str(excel_file) if excel_file else None
        except Exception as e:
            excel_path = None
            result["_excel_warning"] = f"Excel export failed: {e}"

    result["saved_path"] = saved_path
    result["excel_path"] = excel_path
    return result


@app.get("/health")
def health():
    return {"status": "ok"}