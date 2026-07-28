"""
fuzzy_utils.py

Generic fuzzy-correction helper used to fix minor spelling mistakes in
LLM-extracted field values by matching them against the known valid
values pulled from the database (see metadata.py / vendor_metadata.json).

This is intentionally NOT used for:
  - vendor_name    -> kept as the raw value the user/LLM produced
  - geo_coverage   -> resolved separately via country_utils.resolve_country,
                      which uses ISO country data + aliases, not metadata

Every other free-text field (parent_company, type_of_source,
market_research_type, therapeutic_area, data_categorization,
data_product, key_clients) is corrected against metadata so that a
misspelled extraction (e.g. "Oncology") still matches the vendor
records stored under the canonical spelling ("Oncology").
"""

import difflib

DEFAULT_CUTOFF = 0.75


def fuzzy_correct_value(value: str, valid_values, cutoff: float = DEFAULT_CUTOFF) -> str:
    """
    Correct a single string value against a list of known-good values.
    Case-insensitive matching; returns the canonically-cased valid value
    on a hit, otherwise returns the original value unchanged.
    """
    if not value or not valid_values:
        return value

    lookup = {v.lower(): v for v in valid_values}

    # Exact case-insensitive hit - no need for fuzzy matching.
    if value.lower() in lookup:
        return lookup[value.lower()]

    matches = difflib.get_close_matches(value.lower(), lookup.keys(), n=1, cutoff=cutoff)
    return lookup[matches[0]] if matches else value


def fuzzy_correct_field(extracted, valid_values, cutoff: float = DEFAULT_CUTOFF):
    """
    Apply fuzzy_correct_value across a field's extracted value, which may
    be a single string, a list of strings, or None/True/False (passed
    through untouched).
    """
    if extracted is None or isinstance(extracted, bool):
        return extracted

    if isinstance(extracted, list):
        return [fuzzy_correct_value(v, valid_values, cutoff) for v in extracted]

    if isinstance(extracted, str):
        return fuzzy_correct_value(extracted, valid_values, cutoff)

    return extracted