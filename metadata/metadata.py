"""
metadata.py

Builds metadata from vendor_data_v2.

The metadata is later supplied to the LLM so it knows the valid values
for each searchable field.

Run:

    python metadata.py

Output:

    vendor_metadata.json
"""

import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from database.db import get_connection

METADATA_FILE = Path(__file__).resolve().parent / "vendor_metadata.json"

print(f"\nWriting metadata to:\n{METADATA_FILE.resolve()}\n")

TEXT_FIELDS = [
    "vendor_name",
    "parent_company",
    "type_of_source"
]

JSON_OBJECT_FIELDS = [
    "geo_coverage",
    "market_research_type",
    "therapeutic_area",
    "data_categorization"
]

JSON_ARRAY_FIELDS = [
    "data_product",
    "key_clients"
]


def build_metadata():

    conn = get_connection()
    cur = conn.cursor()

    metadata = {}

    try:

        # ----------------------------------------------------
        # TEXT FIELDS
        # ----------------------------------------------------

        print("\n==============================")
        print("Processing TEXT_FIELDS")
        print("==============================")

        for field in TEXT_FIELDS:

            print(f"\nProcessing: {field}")

            cur.execute(f"""
                SELECT DISTINCT {field}
                FROM vendor_data_v2
                WHERE {field} IS NOT NULL
                  AND TRIM({field}) <> ''
            """)

            metadata[field] = sorted(
                {
                    row[0].strip()
                    for row in cur.fetchall()
                    if row[0]
                }
            )

            print(f"Total values: {len(metadata[field])}")
            print("First 5 values:")

            for value in metadata[field][:5]:
                print(f"  - {value}")

        # ----------------------------------------------------
        # JSON OBJECT FIELDS
        # ----------------------------------------------------

        print("\n==============================")
        print("Processing JSON_OBJECT_FIELDS")
        print("==============================")

        for field in JSON_OBJECT_FIELDS:

            print(f"\nProcessing: {field}")

            cur.execute(f"""
                SELECT DISTINCT key
                FROM vendor_data_v2,
                     jsonb_object_keys({field}) AS key
            """)

            values = set()

            for row in cur.fetchall():

                key = row[0]

                if not key:
                    continue

                if field == "geo_coverage":

                    for country in key.split(","):

                        country = country.strip()

                        if country:
                            values.add(country)

                else:

                    values.add(key.strip())

            metadata[field] = sorted(values)

            print(f"Total values: {len(metadata[field])}")
            print("First 5 values:")

            for value in metadata[field][:5]:
                print(f"  - {value}")

        # ----------------------------------------------------
        # JSON ARRAY FIELDS
        # ----------------------------------------------------

        print("\n==============================")
        print("Processing JSON_ARRAY_FIELDS")
        print("==============================")

        for field in JSON_ARRAY_FIELDS:

            print(f"\nProcessing: {field}")

            cur.execute(f"""
                SELECT DISTINCT value
                FROM vendor_data_v2,
                     jsonb_array_elements_text({field}) AS value
            """)

            metadata[field] = sorted(
                {
                    row[0].strip()
                    for row in cur.fetchall()
                    if row[0]
                }
            )

            print(f"Total values: {len(metadata[field])}")
            print("First 5 values:")

            for value in metadata[field][:5]:
                print(f"  - {value}")

    finally:

        cur.close()
        conn.close()

    print("\n==============================")
    print("FINAL METADATA")
    print("==============================")

    print("\nMetadata Keys:")

    for key in metadata.keys():
        print(f"  - {key}")

    print("\nSummary:")

    for key, values in metadata.items():
        print(f"{key}: {len(values)} values")

    with open(METADATA_FILE, "w", encoding="utf-8") as f:

        json.dump(
            metadata,
            f,
            indent=4,
            ensure_ascii=False
        )

    print("\nMetadata successfully written!")

    return metadata


def load_metadata():

    if not METADATA_FILE.exists():

        return build_metadata()

    with open(METADATA_FILE, "r", encoding="utf-8") as f:

        return json.load(f)


def reload_metadata():

    return build_metadata()


if __name__ == "__main__":

    metadata = build_metadata()

    print(f"\nMetadata written to:\n{METADATA_FILE}\n")