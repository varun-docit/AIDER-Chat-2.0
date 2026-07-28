"""
country_utils.py

Resolves a possibly-misspelled country string typed by a user into a
canonical country plus a de-duplicated list of alias strings. The alias
list is what gets passed into SQL as ILIKE ANY(%s) against the free-text
country lists stored as keys inside the 'Geo Coverage' JSON object.
"""

import difflib
import pycountry

# Pre-build a flat list of every known country name variant for fuzzy matching.
_ALL_COUNTRY_NAMES = []
for c in pycountry.countries:
    _ALL_COUNTRY_NAMES.append(c.name)
    if hasattr(c, "official_name"):
        _ALL_COUNTRY_NAMES.append(c.official_name)
    if hasattr(c, "common_name"):
        _ALL_COUNTRY_NAMES.append(c.common_name)


def _fuzzy_correct(raw_name: str) -> str:
    """Try to fix minor spelling mistakes before handing off to pycountry."""
    lookup = {name.lower(): name for name in _ALL_COUNTRY_NAMES}
    matches = difflib.get_close_matches(raw_name.lower(), lookup.keys(), n=1, cutoff=0.72)
    return lookup[matches[0]] if matches else raw_name


def resolve_country(raw_name: str):
    """
    Resolve a user-supplied country string into a canonical record plus
    alias list. Returns None if the country cannot be resolved at all.

    Return shape:
    {
        "canonical_name": "Japan",
        "alpha_2": "JP",
        "alpha_3": "JPN",
        "aliases": ["Japan", "JP", "JPN", "japan", ...]
    }
    """
    if not raw_name:
        return None

    raw_name = raw_name.strip()
    country = None

    for candidate in (raw_name, _fuzzy_correct(raw_name)):
        try:
            country = pycountry.countries.lookup(candidate)
            break
        except LookupError:
            continue

    if country is None:
        return None

    aliases = {country.name}
    if hasattr(country, "official_name"):
        aliases.add(country.official_name)
    if hasattr(country, "common_name"):
        aliases.add(country.common_name)
    aliases.add(country.alpha_2)
    aliases.add(country.alpha_3)
    aliases.add(raw_name)  # keep the user's original wording too, just in case

    return {
        "canonical_name": country.name,
        "alpha_2": country.alpha_2,
        "alpha_3": country.alpha_3,
        "aliases": sorted(a for a in aliases if a),
    }


if __name__ == "__main__":
    for test in ["japan", "Jappan", "USA", "United states", "brasil"]:
        print(test, "->", resolve_country(test))