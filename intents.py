"""
intents.py

Everything related to classifying a user query's INTENT and rendering the
response for each intent type. Kept separate from describe.py so "what
shape of answer does the user want" is its own concern, independent of
"what does the answer actually say" (the summary sentence, built from the
extracted filters, which stays in describe.py).

Only TWO intents exist:
    "table" - default/fallback. Any request that isn't explicitly a
              count/aggregation - "get me", "list", "show", "provide",
              "tabulate", "and all", or no shape word at all - renders as
              a Markdown table (capped at TABLE_MAX_ROWS rows).
    "count" - the user asked "how many" / "count of" / "number of" /
              "total count". Renders as the deterministic summary
              sentence, plus a one-line group-by breakdown if the query
              implies one (e.g. "how many vendors per country").

Both classification and the group-by detection are pure keyword checks -
no LLM call - since with only two buckets and clear trigger words, an LLM
classifier adds latency/cost without adding accuracy.

Contents:
    classify_intent()      - "table" or "count"
    detect_groupby_field() - which field (if any) a count query wants
                              broken down by
    render_table()          - renders the "table" intent
    render_count()          - renders the "count" intent

Usage (see describe.py):
    import intents

    intent = intents.classify_intent(user_query)
    if intent == "count":
        groupby_field = intents.detect_groupby_field(user_query)
        return intents.render_count(summary, rows, groupby_field)
    else:
        return intents.render_table(summary, rows, columns=display_columns)
"""

import re


# ==========================================================
# Intent classification - deterministic, keyword-only
# ==========================================================

VALID_INTENTS = {"count", "table"}

_COUNT_KEYWORD_RE = re.compile(
    r"\bhow many\b|\bcount of\b|\bnumber of\b|\btotal count\b", re.IGNORECASE
)


def classify_intent(user_query: str) -> str:
    """
    Classify user_query into "count" or "table".

    "count" only fires on explicit count phrasing ("how many", "count of",
    "number of", "total count"). Every other phrasing - "get me", "list",
    "show me", "provide", "tabulate", "and all", or no shape word
    whatsoever - defaults to "table", since "table" is now the general
    fallback shape (a full row-level view), not a narrowly-triggered one.
    """
    if _COUNT_KEYWORD_RE.search(user_query):
        return "count"
    return "table"


# ==========================================================
# Group-by detection for the "count" intent
# ==========================================================
#
# Only fires when the query has BOTH a grouping trigger word ("per", "by",
# "each", "breakdown", "group by") AND a recognizable field keyword. If
# either is missing, count falls back to a plain total (no breakdown).

_GROUPBY_TRIGGER_RE = re.compile(
    r"\bper\b|\bby\b|\beach\b|\bbreakdown\b|\bbroken down\b|\bgroup(?:ed)? by\b",
    re.IGNORECASE,
)

# Order matters: checked top-to-bottom, first match wins, so a query
# mentioning two field keywords resolves to the more specific/first-listed
# one rather than being ambiguous.
_GROUPBY_FIELD_KEYWORDS = [
    ("geo_coverage", [r"\bcountr(?:y|ies)\b", r"\bregions?\b", r"\bgeo(?:graph(?:y|ies))?\b", r"\blocations?\b"]),
    ("data_product", [r"\bdata products?\b"]),
    ("data_categorization", [r"\bdata categori[sz]ations?\b", r"\bcategor(?:y|ies)\b", r"\bcapabilit(?:y|ies)\b"]),
    ("therapeutic_area", [r"\btherapeutic areas?\b"]),
    ("market_research_type", [r"\bresearch types?\b", r"\bmarket research\b"]),
    ("type_of_source", [r"\bsource types?\b"]),
    ("parent_company", [r"\bparent compan(?:y|ies)\b"]),
    ("key_clients", [r"\bclients?\b"]),
]


def detect_groupby_field(user_query: str):
    """Return the field name to group by, or None if the query has no
    group-by trigger word or no recognizable field keyword."""
    if not _GROUPBY_TRIGGER_RE.search(user_query):
        return None
    for field, patterns in _GROUPBY_FIELD_KEYWORDS:
        for pattern in patterns:
            if re.search(pattern, user_query, re.IGNORECASE):
                return field
    return None


# ==========================================================
# Shared, pure (no LLM) row-formatting helpers
# ==========================================================

def _sanitize_cell(value: str) -> str:
    """
    Strip characters that break Markdown table structure. A stray newline
    or carriage return inside a cell (e.g. from how a value was scraped or
    entered into the DB) splits that table row across two lines, which the
    renderer then misreads as a new row - shifting every column after it
    for the rest of the table. Collapsing whitespace here prevents that.
    """
    value = value.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    value = value.replace("|", "/")
    return " ".join(value.split())  # also collapses tabs/repeated spaces


def _flatten_value(value):
    """Turn nested JSON values (dicts/lists) into a short readable string
    for display. dict keys are shown (values are usually URLs/notes that
    don't matter for a quick scan)."""
    if value is None:
        return ""
    if isinstance(value, dict):
        # e.g. {"Japan": "...", "Germany": "..."} -> "Japan, Germany"
        return ", ".join(str(k) for k in value.keys())
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def _build_table(rows: list) -> str:
    """Render a simple Markdown table from a list of row dicts."""
    if not rows:
        return ""

    columns = list(rows[0].keys())
    header = "| " + " | ".join(columns) + " |"
    separator = "| " + " | ".join("---" for _ in columns) + " |"
    body_lines = []
    for row in rows:
        cells = [_sanitize_cell(_flatten_value(row.get(col))) for col in columns]
        # Keep cells short so the table stays readable in a terminal/chat.
        cells = [c if len(c) <= 80 else c[:77] + "..." for c in cells]
        body_lines.append("| " + " | ".join(cells) + " |")

    return "\n".join([header, separator] + body_lines)


# Friendly display labels for raw column names, used for table headers and
# the group-by breakdown label - keeps output readable ("HQ Address")
# instead of the literal DB column name.
_FIELD_LABELS = {
    "vendor_site": "Website",
    "vendor_description": "Description",
    "parent_company": "Parent Company",
    "hq_address": "HQ Address",
    "type_of_source": "Source Type",
    "contact_info": "Contact Info",
    "geo_coverage": "Geo Coverage",
    "market_research_type": "Market Research Type",
    "therapeutic_area": "Therapeutic Area",
    "data_product": "Data Product",
    "data_categorization": "Data Categorization",
    "key_clients": "Key Clients",
}


# ==========================================================
# "table" intent - Markdown table of matching rows
# ==========================================================

TABLE_MAX_ROWS = 50


def render_table(summary: str, rows: list, columns: list = None, max_rows: int = TABLE_MAX_ROWS) -> str:
    """
    Render the "table" intent: summary sentence + a Markdown table.

    columns:
        None                 -> show every column present in each row
                                 (minus the internal "id" column, which
                                 has no user-facing meaning).
        list of field names  -> show ONLY those columns, in that order.
                                 This is how describe.py enforces "user
                                 asked for specific columns -> display
                                 only those" - the underlying rows
                                 themselves are untouched (full data),
                                 only what's rendered here is narrowed.
    """
    display_rows = rows[:max_rows]
    truncated = len(rows) > len(display_rows)

    if columns:
        filtered_rows = [{col: row.get(col) for col in columns} for row in display_rows]
    else:
        filtered_rows = [{k: v for k, v in row.items() if k != "id"} for row in display_rows]

    parts = [summary]
    if truncated:
        parts.append(f"Showing the first {len(display_rows)} of {len(rows)} rows:")
    parts.append(_build_table(filtered_rows))
    return "\n\n".join(parts)


# ==========================================================
# "count" intent - summary sentence + optional group-by breakdown
# ==========================================================

# Cap how many distinct groups get spelled out in the breakdown line, so a
# high-cardinality field (e.g. key_clients) doesn't produce an unreadable
# wall of text - still a "2 line" answer as intended.
BREAKDOWN_MAX_GROUPS = 15


def _compute_breakdown(rows: list, field: str) -> dict:
    """Count occurrences of each distinct value of `field` across rows.
    A row can contribute to multiple buckets (e.g. a vendor covering both
    India and Germany counts toward both), since that reflects the data
    shape (JSONB object/array columns can hold multiple values per row)."""
    counts = {}
    for row in rows:
        value = row.get(field)
        if not value:
            continue
        if isinstance(value, dict):
            keys = value.keys()
        elif isinstance(value, list):
            keys = value
        else:
            keys = [value]
        for key in keys:
            key = str(key).strip()
            if not key:
                continue
            counts[key] = counts.get(key, 0) + 1
    return counts


def render_count(summary: str, rows: list = None, groupby_field: str = None) -> str:
    """
    Render the "count" intent: the deterministic summary sentence, plus -
    if the query implied a group-by AND that field has values across the
    full row set - one breakdown line. Falls back to just the summary if
    no group-by was requested or the field has no data to break down.
    """
    if not groupby_field or not rows:
        return summary

    counts = _compute_breakdown(rows, groupby_field)
    if not counts:
        return summary

    sorted_items = sorted(counts.items(), key=lambda item: -item[1])
    shown = sorted_items[:BREAKDOWN_MAX_GROUPS]
    remaining = len(sorted_items) - len(shown)

    label = _FIELD_LABELS.get(groupby_field, groupby_field.replace("_", " ").title())
    breakdown_parts = [f"{name}: {count}" for name, count in shown]
    breakdown_line = f"By {label} - " + ", ".join(breakdown_parts)
    if remaining > 0:
        breakdown_line += f" (+{remaining} more)"

    return summary + "\n\n" + breakdown_line