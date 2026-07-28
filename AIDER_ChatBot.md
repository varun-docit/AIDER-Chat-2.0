# AIDER Chatbot — Code Documentation

This document describes every script in the project: what it does (**Role**), what it
receives (**Input**), what it produces (**Output**), and where its output is persisted, if
at all (**Where Saving**). Files are ordered by pipeline flow — setup → database →
extraction → SQL → rendering → API → UI.

---

## 1. config.py

- **Role:** Loads environment variables (via `.env`) and exposes the Groq API key and
  model name used everywhere an LLM call is made.
- **Input:** `.env` file — `GROQ_API_KEY`, `GROQ_MODEL_NAME`.
- **Output:** Two importable constants — `GROQ_API_KEY`, `GROQ_MODEL_NAME`.
- **Where Saving:** Nothing saved — config values only, held in memory for other modules
  to import.

---

## 2. database/db.py

- **Role:** Creates and returns a single PostgreSQL connection, used by every module that
  talks to the DB.
- **Input:** `.env` file — `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`.
- **Output:** A live `psycopg2` connection object.
- **Where Saving:** Nothing saved — connection factory only.

---

## 3. database/normalized_db.py

- **Role:** Creates the `vendor_data_v2` table (the table the whole pipeline queries) and
  loads/normalizes vendor records into it from a JSON source file. This is the active
  loader script.
- **Input:** `data/aider_database.json` (list of raw vendor records with human-readable
  keys like `"Vendor Name"`, `"Geo Coverage"`, etc.).
- **Output:** Normalized rows inserted into `vendor_data_v2` (text columns kept as-is,
  JSONB-object fields kept as dicts, JSONB-array fields converted from
  comma-separated text to arrays).
- **Where Saving:** PostgreSQL — table `vendor_data_v2` (truncated and reloaded on each
  run).

---

## 4. database/load_aider_DB.py — *(not in use)*

- **Role:** Older/superseded loader. Creates a schema-less `vendor_data(id, data JSONB)`
  table and dumps raw vendor JSON straight into a single JSONB column. Replaced by
  `normalized_db.py`'s structured `vendor_data_v2` table. No other file references
  `vendor_data`.
- **Input:** `data/aider_database.json`.
- **Output:** Raw vendor JSON, one row per vendor, unstructured.
- **Where Saving:** PostgreSQL — table `vendor_data` (truncated and reloaded on each run;
  table itself is unused by the rest of the pipeline).

---

## 5. database/test_db.py

- **Role:** Manual smoke-test script — prints the first 5 rows of `vendor_data_v2` to
  confirm the table/connection are working. Not called by any other file.
- **Input:** None (reads directly from the DB).
- **Output:** Printed row data to the console.
- **Where Saving:** Nothing saved — console output only.

---

## 6. metadata/metadata.py

- **Role:** Scans `vendor_data_v2` and builds a lookup of all known/valid values per
  field (vendor names, countries, categories, etc.). This is what powers fuzzy spelling
  correction later in `feature.py`.
- **Input:** Live query results from `vendor_data_v2` (text columns, JSONB-object keys,
  JSONB-array elements).
- **Output:** A dict of `{field_name: [valid values]}`.
- **Where Saving:** `metadata/vendor_metadata.json` (overwritten on each run).

---

## 7. prompt.py

- **Role:** Holds the system prompt (schema definition + extraction rules + worked
  examples) that instructs the LLM how to turn a plain-English query into structured
  fields. No logic — just a large prompt string.
- **Input:** None (static text, imported by `feature.py`).
- **Output:** `SYSTEM_PROMPT` string constant.
- **Where Saving:** Nothing saved — in-memory constant only.

---

## 8. country_utils.py

- **Role:** Resolves a (possibly misspelled) country name typed by the user into a
  canonical country name plus a list of aliases (ISO codes, official/common names) for
  matching against the DB.
- **Input:** A raw country string, e.g. `"Jappan"`.
- **Output:** A dict — `canonical_name`, `alpha_2`, `alpha_3`, `aliases` — or `None` if
  unresolvable.
- **Where Saving:** Nothing saved — pure function, returns result to caller
  (`feature.py`).

---

## 9. fuzzy_utils.py

- **Role:** Generic spelling-correction helper — matches an LLM-extracted value (or list
  of values) against known-good values from `vendor_metadata.json`, fixing minor typos.
- **Input:** An extracted value (string/list/bool/None) and a list of valid values for
  that field.
- **Output:** The corrected value (or the original, unchanged, if no close match found).
- **Where Saving:** Nothing saved — pure function, returns result to caller
  (`feature.py`).

---

## 10. feature.py

- **Role:** The extraction step of the pipeline. Sends the user's query to the Groq LLM
  with `SYSTEM_PROMPT`, then cleans up the result: fills in fields the small model
  missed (keyword fallback), always forces `vendor_site=True`, resolves
  `geo_coverage` via `country_utils`, and fuzzy-corrects other fields via
  `fuzzy_utils` + `vendor_metadata.json`.
- **Input:** Raw user query string (plain English).
- **Output:** `extracted_fields` dict — one key per schema field (e.g. `vendor_name`,
  `geo_coverage`, `data_product`, etc.), each `None` / `True` / a string / or a list.
- **Where Saving:** Nothing saved — returns the dict to its caller (`pipeline.py`).

---

## 11. sql_query.py

- **Role:** Turns `extracted_fields` into a safe, parameterized SQL `SELECT` against
  `vendor_data_v2`, and can also execute it. Always fetches every column — filtering
  which columns to *display* is a separate, later concern.
- **Input:** `extracted_fields` dict (from `feature.py`).
- **Output:** `(sql, params)` tuple ready for `cur.execute()`; `run_query()` additionally
  returns the fetched rows as a list of dicts.
- **Where Saving:** Nothing saved here — reads from PostgreSQL (`vendor_data_v2`) and
  returns rows to the caller (`pipeline.py`).

---

## 12. intents.py

- **Role:** Classifies the user's query as `"count"` or `"table"` intent (keyword-based,
  no LLM), and renders the final answer text for each: `"table"` → Markdown table,
  `"count"` → summary sentence + optional group-by breakdown.
- **Input:** User query string, the deterministic summary sentence, the fetched rows,
  and (for tables) which columns to display.
- **Output:** A formatted Markdown string — the final answer text.
- **Where Saving:** Nothing saved — returns the string to its caller (`describe.py`).

---

## 13. describe.py

- **Role:** Builds the deterministic "There are N vendors..." summary sentence directly
  from `extracted_fields` (never LLM-generated), decides which columns should be shown
  for table-style answers, and dispatches to `intents.py` for final rendering.
- **Input:** User query string, `extracted_fields` dict, fetched rows (full result set).
- **Output:** The final user-facing description string.
- **Where Saving:** Nothing saved — returns the string to its caller (`pipeline.py`).

---

## 14. pipeline.py

- **Role:** The core orchestrator — runs one query end-to-end: check cache → extract
  fields → build SQL → run query → build description → return full result bundle. Also
  maintains its own query cache so repeat queries skip the LLM + SQL-build steps (the
  DB read itself always runs fresh).
- **Input:** Raw user query string.
- **Output:** A result dict — `query`, `extracted_fields`, `sql`, `params`, `row_count`,
  `rows`, `description`, `error`, `from_cache`.
- **Where Saving:** `cache/query_cache.json` — stores `{extracted_fields, sql, params}`
  keyed by normalized query text (this is the only file this module writes; final
  result data itself is NOT saved here — that's `main.py`'s job).

---

## 15. main.py *(app_fastapi.py)*

- **Role:** The FastAPI web server and the only interface shipped to other teams. Wraps
  `pipeline.process_query()`, adds a lightweight greeting-detector (small separate LLM
  call), and owns ALL persistence of results.
- **Input:** HTTP POST `/chatbot` with `{"query": "..."}`.
- **Output:** JSON response — same result bundle as `pipeline.py`, plus `saved_path`,
  `excel_path`, `is_greeting`.
- **Where Saving:**
  - `outputs/queries_log.json` — combined log of every query (appended each run)
  - `outputs/query_<n>.json` — raw row data for that one query
  - `outputs/excel_exports/output_<timestamp>.xlsx` — full data as Excel

---

## 16. app.py

- **Role:** Streamlit front-end for manual testing only. Talks to `main.py`'s
  `/chatbot` endpoint over HTTP (never imports the pipeline directly), and renders the
  answer, download buttons, generated SQL, and extracted fields for each query.
- **Input:** User-typed query (text box) → sent to the `/chatbot` HTTP endpoint.
- **Output:** Rendered UI — answer text, Excel/JSON download buttons, SQL + params,
  extracted fields — kept in `st.session_state.history` for the session.
- **Where Saving:** Nothing saved to disk by this file — Excel/JSON downloads are
  generated in-memory and handed to the browser via Streamlit's download button (the
  user chooses where to save them locally).

---

## Quick Reference — Persistent Files Created by This Project

| File/Folder | Created By | Purpose |
|---|---|---|
| `database` → `vendor_data_v2` table | `normalized_db.py` | Main vendor data table (in use) |
| `database` → `vendor_data` table | `load_aider_DB.py` | Old table (not in use) |
| `metadata/vendor_metadata.json` | `metadata.py` | Valid values per field, for fuzzy correction |
| `cache/query_cache.json` | `pipeline.py` | Cached extraction + SQL per query text |
| `outputs/queries_log.json` | `main.py` | Combined log of every query ever run |
| `outputs/query_<n>.json` | `main.py` | Raw row data per query |
| `outputs/excel_exports/output_<timestamp>.xlsx` | `main.py` | Full data export per query |