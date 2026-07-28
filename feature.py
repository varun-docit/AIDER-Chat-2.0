import os
import re
import json
from pathlib import Path

from groq import Groq

from config import GROQ_API_KEY, GROQ_MODEL_NAME
from prompt import SYSTEM_PROMPT
from country_utils import resolve_country
from fuzzy_utils import fuzzy_correct_field

_client = Groq(api_key=GROQ_API_KEY)
_MODEL_NAME = GROQ_MODEL_NAME

# Safety net for the small extraction model (configured via GROQ_MODEL_NAME
# in config.py) missing an
# obvious generic field request (e.g. "address of vendor X" -> hq_address
# stays null). Only fires when the LLM left the field falsy, so it can never
# override a specific value the LLM already extracted, and it never conflicts
# with R5b precedence in the prompt (that only concerns fields already set).
#
# Keywords are kept deliberately narrow and unambiguous to avoid false
# positives against fields with overlapping vocabulary (e.g. "locations" is
# intentionally left out here since the prompt already uses it for both
# hq_address ["HQ location"] and geo_coverage ["locations they serve"] -
# that ambiguity is better resolved by the LLM using query context than by
# a blind keyword match).
_FALLBACK_KEYWORDS = {
    "hq_address": [r"\baddress\b", r"\bheadquarters\b", r"\bhq\b"],
    "vendor_description": [r"\bdescription\b", r"\boverview\b", r"\babout\b"],
    "contact_info": [r"\bcontact\b", r"\bemail\b", r"\bphone\b", r"\bmobile number\b"],
    "parent_company": [r"\bparent company\b", r"\bparent organization\b"],
    # Added after observing the small model default to contact_info=true for
    # ANY "named vendor + generic field request" query shape it hadn't seen
    # a worked example for (e.g. "data categorizations of vendor X" ->
    # wrongly extracted contact_info instead of data_categorization). This
    # only fills in the correct field if the LLM left it falsy - it does NOT
    # remove an incorrectly-set contact_info, so the prompt-level fix (see
    # prompt.py Examples 10/11) is still the primary defense; this is the
    # deterministic backstop.
    "data_categorization": [r"\bdata categori[sz]ations?\b", r"\bcategori[sz]ations?\b"],
    "data_product": [r"\bdata products?\b", r"\btheir (?:data )?products\b"],
}
_FALLBACK_PATTERNS = {
    field: re.compile("|".join(keywords), re.IGNORECASE)
    for field, keywords in _FALLBACK_KEYWORDS.items()
}

# "location"/"locations" is ambiguous on its own - the prompt uses it for
# BOTH hq_address ("HQ location") and geo_coverage ("locations they serve").
# It's only safe to treat as hq_address intent when a specific vendor_name
# is present ("location of ResearchFox" -> address). With no vendor named,
# "locations" almost always means geo_coverage ("vendors in these
# locations"), so it's handled separately rather than in _FALLBACK_KEYWORDS.
_LOCATION_PATTERN = re.compile(r"\blocations?\b", re.IGNORECASE)


def _apply_keyword_fallback(user_query: str, result: dict) -> None:
    """Mutate result in place, filling in fields the LLM missed."""
    for field, pattern in _FALLBACK_PATTERNS.items():
        if not result.get(field) and pattern.search(user_query):
            result[field] = True

    if (
        not result.get("hq_address")
        and result.get("vendor_name")
        and _LOCATION_PATTERN.search(user_query)
    ):
        result["hq_address"] = True

# Fields that get spelling-corrected against known DB values.
# vendor_name and geo_coverage are deliberately excluded:
#   - vendor_name  -> kept as the raw extracted value
#   - geo_coverage -> resolved separately via country_utils (see below)
FUZZY_CORRECTED_FIELDS = [
    "parent_company",
    "type_of_source",
    "market_research_type",
    "therapeutic_area",
    "data_categorization",
    "data_product",
    "key_clients",
]

# Where vendor_metadata.json lives. Override with the METADATA_FILE_PATH
# env var if your project layout differs (e.g. metadata.py sits in a
# separate "database" or "scripts" folder rather than next to main.py).
_DEFAULT_METADATA_CANDIDATES = [
    os.environ.get("METADATA_FILE_PATH"),
    str(Path(__file__).resolve().parent / "vendor_metadata.json"),
    str(Path(__file__).resolve().parent / "metadata" / "vendor_metadata.json"),
    str(Path(__file__).resolve().parent / "database" / "vendor_metadata.json"),
]

_metadata_cache = None


def _get_metadata() -> dict:
    """
    Load vendor_metadata.json directly from disk (no dependency on
    metadata.py's DB imports) and cache it for reuse across calls.

    Loudly warns - rather than silently skipping - if the file can't be
    found, since that means every fuzzy-corrected field will silently
    pass typos through uncorrected.
    """
    global _metadata_cache
    if _metadata_cache is not None:
        return _metadata_cache

    for candidate in _DEFAULT_METADATA_CANDIDATES:
        if not candidate:
            continue
        path = Path(candidate)
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    _metadata_cache = json.load(f)
                    print(f"Loaded metadata from: {path}")
                    return _metadata_cache
            except Exception as e:
                print(f"Warning: found {path} but failed to parse it ({e}).")

    print(
        "Warning: vendor_metadata.json not found in any known location "
        f"({[c for c in _DEFAULT_METADATA_CANDIDATES if c]}). "
        "Fuzzy correction will be skipped - set METADATA_FILE_PATH to fix this."
    )
    _metadata_cache = {}
    return _metadata_cache


def _resolve_geo_coverage(geo_coverage):
    """
    Turn the raw geo_coverage strings the LLM extracted into:
      - a canonicalized geo_coverage list (for display/logging)
      - a flat, de-duplicated alias list (for SQL ILIKE ANY(%s) matching)

    Countries that can't be resolved fall back to the raw string as-is,
    so nothing the user typed is silently dropped from the query.

    geo_coverage may also be:
      - None  -> no countries mentioned at all
      - True  -> a generic request ("their countries", "covering areas")
                 with no specific country named - nothing to resolve
    """
    if not geo_coverage or isinstance(geo_coverage, bool):
        return geo_coverage, None

    canonical_values = []
    all_aliases = set()

    for raw in geo_coverage:
        resolved = resolve_country(raw)
        if resolved:
            canonical_values.append(resolved["canonical_name"])
            all_aliases.update(resolved["aliases"])
        else:
            # Could not resolve (e.g. a region name like "Nordics", not a country) -
            # keep the original text so it's still searchable.
            canonical_values.append(raw)
            all_aliases.add(raw)

    # de-duplicate canonical_values while preserving order
    seen = set()
    deduped_canonical = []
    for v in canonical_values:
        if v not in seen:
            seen.add(v)
            deduped_canonical.append(v)

    # A vendor tagged "Global" implicitly serves every country, including
    # whatever specific country/region was asked for - so also match rows
    # whose geo_coverage key is Global (or a synonym). This is intentionally
    # one-directional: searching for "India" should also surface Global
    # vendors, but searching for "Global" should NOT pull in every country's
    # vendors - that's why this only runs here, on the specific-value path,
    # and is never added to a bare country's own alias resolution.
    _GLOBAL_COVERAGE_SYNONYMS = {"Global", "Worldwide", "Globally"}
    all_aliases.update(_GLOBAL_COVERAGE_SYNONYMS)

    return deduped_canonical, sorted(all_aliases)


def extract_fields(user_query: str) -> dict:
    response = _client.chat.completions.create(
        model=_MODEL_NAME,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {
                "role": "system",
                "content": SYSTEM_PROMPT
            },
            {
                "role": "user",
                "content": user_query
            }
        ]
    )

    result = json.loads(response.choices[0].message.content)

    # Deterministic safety net: catch obvious field requests the 8B model
    # missed (see _FALLBACK_KEYWORDS above). Never overrides a value the
    # LLM already extracted - only fills in fields still left null.
    _apply_keyword_fallback(user_query, result)

    # Enforce: vendor_site is always shown alongside vendor results,
    # even if the user didn't explicitly ask for the website - whether
    # a specific vendor was named or the query returns many vendors.
    if not result.get("vendor_site"):
        result["vendor_site"] = True

    # Resolve geo_coverage into canonical country names + a flat alias list
    # ready to bind as ILIKE ANY(%s) against the Geo Coverage JSON keys.
    canonical, aliases = _resolve_geo_coverage(result.get("geo_coverage"))
    result["geo_coverage"] = canonical
    result["geo_coverage_aliases"] = aliases

    # Fuzzy-correct every other free-text field against known DB values,
    # so a minor spelling mistake still matches real records.
    # vendor_name and geo_coverage are intentionally skipped (see above).
    metadata = _get_metadata()
    for field in FUZZY_CORRECTED_FIELDS:
        if result.get(field):
            result[field] = fuzzy_correct_field(result[field], metadata.get(field))

    return result


if __name__ == "__main__":

    print("Vendor Field Extraction")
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
            result = extract_fields(user_query)

            print("\nExtracted Fields:")
            print(json.dumps(result, indent=4))
            print("-" * 80)

        except Exception as e:
            print(f"\nError: {e}\n")
            
            
def reset_metadata_cache() -> None:
    """Force the next extract_fields() call to re-read vendor_metadata.json
    from disk. Call this right after metadata is rebuilt via the API."""
    global _metadata_cache
    _metadata_cache = None