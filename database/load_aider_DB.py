import json
from pathlib import Path

from psycopg2.extras import Json
from db import get_connection

# ---------------------------------
# Connect to PostgreSQL
# ---------------------------------
conn = get_connection()
cur = conn.cursor()

try:
    # ---------------------------------
    # Create Table
    # ---------------------------------
    cur.execute("""
        CREATE TABLE IF NOT EXISTS vendor_data (
            id SERIAL PRIMARY KEY,
            data JSONB NOT NULL
        );
    """)

    conn.commit()
    print("Table 'vendor_data' is ready.")
    
    # ---------------------------------
    # Clear Existing Data
    # ---------------------------------
    cur.execute("TRUNCATE TABLE vendor_data RESTART IDENTITY;")
    conn.commit()

    print("Existing data cleared.")

    # ---------------------------------
    # Read JSON File
    # ---------------------------------
    BASE_DIR = Path(__file__).resolve().parent.parent
    json_file = BASE_DIR / "data" / "aider_database.json"

    with open(json_file, "r", encoding="utf-8") as file:
        vendors = json.load(file)

    if not isinstance(vendors, list):
        raise ValueError("JSON file must contain a list of vendor records.")

    # ---------------------------------
    # Optional: Clear existing data
    # Uncomment the next two lines if you
    # want a fresh import every time.
    # ---------------------------------
    # cur.execute("TRUNCATE TABLE vendor_data RESTART IDENTITY;")
    # conn.commit()

    # ---------------------------------
    # Insert Data
    # ---------------------------------
    insert_query = """
        INSERT INTO vendor_data (data)
        VALUES (%s);
    """

    for vendor in vendors:
        cur.execute(insert_query, (Json(vendor),))

    conn.commit()

    print(f"Successfully inserted {len(vendors)} records.")

except Exception as e:
    conn.rollback()
    print(f"Error: {e}")

finally:
    cur.close()
    conn.close()
    print("Database connection closed.")