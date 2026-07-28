"""
app.py

Streamlit front-end for MANUAL TESTING ONLY. It does not import
pipeline.py or call the pipeline in-process - it talks exclusively to the
FastAPI /chatbot endpoint (see app_fastapi.py) over HTTP, the same way any
other client would. This keeps the pipeline behind a single process
boundary (the API) rather than having two different call paths into it.

Requires the FastAPI app to be running first:
    uvicorn app_fastapi:app --reload --host 0.0.0.0 --port 8000

Then, in a separate terminal:
    streamlit run app.py

Configure the API base URL via the CHATBOT_API_URL env var if it's not
running on localhost:8000 (e.g. CHATBOT_API_URL=http://my-host:8000).

Layout per query, top to bottom:
    1. Input         - the query text box
    2. Output         - the rendered description (table or count+breakdown)
    3. Downloads      - the FULL fetched data (every column, unfiltered by
                        display logic) as Excel and JSON
    4. Generated SQL  - the SQL + bound params the API returned
    5. Extracted fields - the raw JSON from the extraction step
"""

import io
import json
import os

import pandas as pd
import requests
import streamlit as st

API_BASE_URL = os.getenv("CHATBOT_API_URL", "http://localhost:8000")
CHATBOT_ENDPOINT = f"{API_BASE_URL}/chatbot"

st.set_page_config(page_title="AIDER CHATBOT (API test client)", page_icon="🔎", layout="wide")

st.title("🔎 AIDER CHATBOT")
st.caption(
    "Ask a question in plain English - e.g. "
    "\"get me vendors providing Clinical Data from India\""
)
st.caption(f"Calling API at: `{CHATBOT_ENDPOINT}`")

if "history" not in st.session_state:
    st.session_state.history = []  # list of result dicts, most recent first


def _call_chatbot_api(user_query: str) -> dict:
    """POST to /chatbot and return the JSON result bundle. Raises for
    network errors or non-2xx responses so the caller can surface them."""
    response = requests.post(CHATBOT_ENDPOINT, json={"query": user_query}, timeout=120)
    response.raise_for_status()
    return response.json()


def _flatten_for_export(rows: list) -> list:
    """
    Turn nested JSONB values (dicts/lists) into flat, readable strings for
    Excel/JSON export, e.g.:
        {"Japan": "...", "Germany": "..."} -> "Japan, Germany"
        ["Clinical Data", "Claims Data"]    -> "Clinical Data, Claims Data"
    Excel in particular can't hold nested structures in a cell, so this
    keeps both export formats consistent with each other. The internal
    "id" column is dropped - it has no user-facing meaning.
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


def _to_excel_bytes(rows: list) -> bytes:
    df = pd.DataFrame(_flatten_for_export(rows))
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Results")
    return buffer.getvalue()


def _to_json_bytes(rows: list) -> bytes:
    return json.dumps(_flatten_for_export(rows), indent=2, default=str).encode("utf-8")


def _render_result(result: dict, key_prefix: str):
    """Render one query's full result bundle: description, downloads,
    generated SQL, and extracted fields - in that order."""

    if result.get("error"):
        st.error(f"Query failed: {result['error']}")
        return

    # --- 2. Output ---
    st.subheader("Answer")
    description = result.get("description")
    if description is None:
        st.warning(
            "No description was returned. Check that the /chatbot API "
            "response includes a 'description' field."
        )
    else:
        st.markdown(description)

    # --- 3. Downloads (always the FULL fetched data, every column,
    # regardless of which columns the description text chose to display) ---
    rows = result.get("rows", [])
    if rows:
        col1, col2 = st.columns(2)
        with col1:
            st.download_button(
                label="⬇️ Download Excel",
                data=_to_excel_bytes(rows),
                file_name=f"{key_prefix}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"{key_prefix}_xlsx",
            )
        with col2:
            st.download_button(
                label="⬇️ Download JSON",
                data=_to_json_bytes(rows),
                file_name=f"{key_prefix}.json",
                mime="application/json",
                key=f"{key_prefix}_json",
            )
    else:
        st.caption("No rows to download.")

    # --- 4. Generated SQL ---
    with st.expander("Generated SQL"):
        st.code(result.get("sql", ""), language="sql")
        st.write("Params:")
        st.json(result.get("params", []))

    # --- 5. Extracted fields ---
    with st.expander("Extracted fields (from the LLM extraction step)"):
        st.json(result.get("extracted_fields", {}))


with st.form("query_form", clear_on_submit=True):
    # --- 1. Input ---
    user_query = st.text_input("Enter your query", placeholder="e.g. address of vendor IQVIA")
    submitted = st.form_submit_button("Run Query")

if submitted:
    if not user_query.strip():
        st.warning("Please enter a query.")
    else:
        with st.spinner("Calling /chatbot..."):
            try:
                result = _call_chatbot_api(user_query.strip())
            except requests.exceptions.ConnectionError:
                result = {
                    "query": user_query.strip(),
                    "extracted_fields": {},
                    "sql": "",
                    "params": [],
                    "row_count": 0,
                    "rows": [],
                    "description": None,
                    "error": (
                        f"Could not reach the API at {CHATBOT_ENDPOINT}. "
                        "Is app_fastapi.py running (uvicorn app_fastapi:app)?"
                    ),
                    "saved_path": None,
                }
            except requests.exceptions.RequestException as e:
                result = {
                    "query": user_query.strip(),
                    "extracted_fields": {},
                    "sql": "",
                    "params": [],
                    "row_count": 0,
                    "rows": [],
                    "description": None,
                    "error": f"API request failed: {e}",
                    "saved_path": None,
                }
        st.session_state.history.insert(0, result)

# --- Render history, most recent query first ---
for i, result in enumerate(st.session_state.history):
    st.markdown("---")
    st.markdown(f"**Query:** {result['query']}")
    _render_result(result, key_prefix=f"query_{len(st.session_state.history) - i}")
    if result.get("saved_path"):
        st.caption(f"Saved to: {result['saved_path']}")

if not st.session_state.history:
    st.info("Run a query above to see results here.")