"""
sql_query.py

Builds a parameterized SELECT against vendor_data_v2 from the field-extraction
JSON produced by feature.extract_fields().

Table shape (see insert_data.py):
    vendor_name, vendor_site, vendor_description, parent_company,
    hq_address, type_of_source, contact_info          -> TEXT
    geo_coverage, market_research_type,
    therapeutic_area, data_categorization              -> JSONB object
        (free-text names as keys, e.g. {"Japan": "...", "Germany": "..."})
    data_product, key_clients                          -> JSONB array
        (e.g. ["Clinical Data", "Claims Data"])

Extracted field values follow one of three shapes:
    None   -> field not requested, ignore entirely
    True   -> field requested generically ("their clients") -> SELECT only,
              no WHERE filter
    list   -> field requested with specific value(s) -> SELECT + WHERE filter
    str    -> only vendor_name comes through as a bare string

Everything is bound via %s placeholders (psycopg2 parameter substitution),
never string-interpolated, since extracted values ultimately come from
user input run through an LLM.
"""

from database.db import get_connection
import re

TABLE = "vendor_data_v2"

# Column order mirrors the schema / SYSTEM_PROMPT field order.
SCHEMA_ORDER = [
    "vendor_name",
    "vendor_site",
    "vendor_description",
    "parent_company",
    "hq_address",
    "type_of_source",
    "contact_info",
    "geo_coverage",
    "market_research_type",
    "therapeutic_area",
    "data_product",
    "data_categorization",
    "key_clients",
]

TEXT_COLUMNS = {
    "vendor_name", "vendor_site", "vendor_description",
    "parent_company", "hq_address", "type_of_source", "contact_info",
}
JSONB_OBJECT_COLUMNS = {
    "geo_coverage", "market_research_type", "therapeutic_area", "data_categorization",
}
JSONB_ARRAY_COLUMNS = {"data_product", "key_clients"}


def _wildcard(values):
    """Wrap each value for a substring ILIKE match."""
    return [f"%{v}%" for v in values]


def generate_sql_query(extracted: dict):
    """
    Turn an extracted-fields dict into (sql, params) ready for
    cur.execute(sql, params).

    SELECT always includes every column in SCHEMA_ORDER (plus id) -
    which columns the user actually asked to see is a DISPLAY concern now,
    handled downstream (in describe.py), not a fetch concern. This function
    only decides which ROWS match, via WHERE - it never narrows which
    columns come back from the DB.

    Returns:
        sql: str      - SELECT statement with %s placeholders
        params: list  - values to bind, in order
    """
    select_cols = ["id"] + SCHEMA_ORDER
    where_clauses = []
    params = []

    for field in SCHEMA_ORDER:
        value = extracted.get(field)

        if value is None:
            # No filter and no generic request for this field - nothing to
            # add to WHERE. (Column is still fetched regardless - see
            # select_cols above.)
            continue

        # Generic request ("their clients") -> no filter, just a display
        # hint for describe.py. Doesn't affect WHERE or SELECT here.
        if isinstance(value, bool):
            continue

        # vendor_name is the only field that comes through as a bare string
        # (a single named-vendor lookup, e.g. "vendor ZS"). Use a whole-word
        # regex match (\y = word boundary in Postgres) rather than a blind
        # substring ILIKE - otherwise short names like "ZS" also match
        # anywhere they appear inside an unrelated name, e.g. "UzStat"
        # contains the letters "zS" but is not the vendor being asked about.
        # This still matches multi-word names ("ZS Associates") and vendors
        # whose name IS the substring one word at a time - it just requires
        # the match to sit on a word boundary rather than mid-word.
        if isinstance(value, str):
            value = value.strip()
            if not value:
                continue
            where_clauses.append(f"{field} ~* %s")
            params.append(rf"\y{re.escape(value)}\y")
            continue

        if isinstance(value, list):
            values = [str(v).strip() for v in value if str(v).strip()]
            if not values:
                continue

            # vendor_name can also arrive as a list (multiple vendors named
            # in one query, e.g. "ZS and IQVIA" -> R6 array). It needs the
            # same word-boundary (\y...\y) protection as the single-string
            # case above - otherwise it falls through to the generic
            # ILIKE ANY(%s) substring match below, and a short name like
            # "ZS" wildcarded as "%ZS%" matches unrelated vendors whose name
            # merely contains those letters mid-word (e.g. "UzStat").
            if field == "vendor_name":
                or_clauses = []
                for v in values:
                    or_clauses.append(f"{field} ~* %s")
                    params.append(rf"\y{re.escape(v)}\y")
                where_clauses.append("(" + " OR ".join(or_clauses) + ")")
                continue

            # Prefer the alias list produced by country_utils for geo_coverage
            # (covers ISO codes, official/common names, user's raw wording).
            if field == "geo_coverage" and extracted.get("geo_coverage_aliases"):
                match_values = extracted["geo_coverage_aliases"]
            else:
                match_values = values

            if field in JSONB_OBJECT_COLUMNS:
                # Substring match, not exact - some rows store composite
                # keys like "United States, India" rather than one country
                # per key, so an exact match on "India" alone would miss it.
                where_clauses.append(
                    f"EXISTS (SELECT 1 FROM jsonb_object_keys({field}) AS key_ "
                    f"WHERE key_ ILIKE ANY(%s))"
                )
                params.append(_wildcard(match_values))

            elif field in JSONB_ARRAY_COLUMNS:
                # Same reasoning - some rows store a single comma-joined
                # string as one array element instead of separate elements
                # per value, so substring matching is needed here too.
                where_clauses.append(
                    f"EXISTS (SELECT 1 FROM jsonb_array_elements_text({field}) AS elem_ "
                    f"WHERE elem_ ILIKE ANY(%s))"
                )
                params.append(_wildcard(match_values))

            elif field in TEXT_COLUMNS:
                where_clauses.append(f"{field} ILIKE ANY(%s)")
                params.append(_wildcard(match_values))

            continue

    sql = f"SELECT {', '.join(select_cols)} FROM {TABLE}"
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
    sql += " ORDER BY vendor_name;"

    return sql, params


def run_query(extracted: dict):
    """
    Build and execute the query, returning a list of dicts (column -> value).
    """
    sql, params = generate_sql_query(extracted)

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        columns = [desc[0] for desc in cur.description]
        rows = [dict(zip(columns, row)) for row in cur.fetchall()]
        return rows
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    import json

    # Sample extracted-fields dict, as produced by feature.extract_fields()
    sample = {
        "vendor_name": None,
        "vendor_site": None,
        "vendor_description": None,
        "parent_company": None,
        "hq_address": None,
        "type_of_source": None,
        "contact_info": None,
        "geo_coverage": ["India"],
        "geo_coverage_aliases": ["IN", "IND", "India", "Republic of India"],
        "market_research_type": None,
        "therapeutic_area": True,
        "data_product": True,
        "data_categorization": ["Clinical Landscape Definition", "Healthcare Ecosystem Definition"],
        "key_clients": True,
    }

    sql, params = generate_sql_query(sample)
    print("SQL:\n", sql)
    print("\nParams:\n", json.dumps(params, indent=2))

    # Uncomment to actually run against the DB:
    # for row in run_query(sample):
    #     print(row)