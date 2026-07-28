import json
from pathlib import Path
from psycopg2.extras import Json
from database.db import get_connection


def normalize_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, dict):
        return value
    value = str(value).strip()
    if not value or value.upper() in ("N/A", "NA", "NONE", "NULL"):
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def normalize_json_field(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    return {}


def load_vendor_data(json_path: str | None = None) -> dict:
    """
    Create vendor_data_v2 if missing, truncate it, and reload it from
    the vendor JSON file. Returns a small summary dict instead of
    printing, so it's safe to call from an API endpoint.

    json_path defaults to data/aider_database.json under the project root.
    """
    BASE_DIR = Path(__file__).resolve().parent.parent
    json_file = Path(json_path) if json_path else BASE_DIR / "data" / "aider_database.json"

    if not json_file.exists():
        raise FileNotFoundError(f"Vendor data file not found: {json_file}")

    conn = get_connection()
    cur = conn.cursor()

    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS vendor_data_v2 (
                id SERIAL PRIMARY KEY,
                vendor_name TEXT, vendor_site TEXT, vendor_description TEXT,
                parent_company TEXT, hq_address TEXT, type_of_source TEXT,
                contact_info TEXT, geo_coverage JSONB, market_research_type JSONB,
                therapeutic_area JSONB, data_product JSONB,
                data_categorization JSONB, key_clients JSONB
            );
        """)
        conn.commit()

        cur.execute("TRUNCATE TABLE vendor_data_v2 RESTART IDENTITY;")
        conn.commit()

        with open(json_file, "r", encoding="utf-8") as f:
            vendors = json.load(f)
        if not isinstance(vendors, list):
            raise ValueError("JSON file must contain a list of vendors.")

        insert_query = """
            INSERT INTO vendor_data_v2 (
                vendor_name, vendor_site, vendor_description, parent_company,
                hq_address, type_of_source, contact_info, geo_coverage,
                market_research_type, therapeutic_area, data_product,
                data_categorization, key_clients
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s);
        """

        for vendor in vendors:
            cur.execute(insert_query, (
                vendor.get("Vendor Name", ""),
                vendor.get("Vendor Site", ""),
                vendor.get("Vendor Description", ""),
                vendor.get("Parent Company", ""),
                vendor.get("HQ Address", ""),
                vendor.get("Type of source", ""),
                vendor.get("Contact Info (email, phone, contact link)", ""),
                Json(normalize_json_field(vendor.get("Geo Coverage"))),
                Json(normalize_json_field(vendor.get("Market Research Type"))),
                Json(normalize_json_field(vendor.get("Therapeutic Area"))),
                Json(normalize_list(vendor.get("Data Product"))),
                Json(normalize_json_field(vendor.get("Data Categorization"))),
                Json(normalize_list(vendor.get("Key Clients/Partnerships"))),
            ))

        conn.commit()
        return {"status": "ok", "inserted": len(vendors), "source_file": str(json_file)}

    except Exception as e:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    result = load_vendor_data()
    print(f"Successfully inserted {result['inserted']} vendors.")