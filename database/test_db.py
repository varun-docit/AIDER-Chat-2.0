from db import get_connection

conn = get_connection()
cur = conn.cursor()

try:
    cur.execute("""
        SELECT
            id,
            vendor_name,
            vendor_site,
            vendor_description,
            parent_company,
            hq_address,
            type_of_source,
            contact_info,
            geo_coverage,
            market_research_type,
            therapeutic_area,
            data_product,
            data_categorization,
            key_clients
        FROM vendor_data_v2
        LIMIT 5;
    """)

    rows = cur.fetchall()

    for row in rows:
        print("-" * 80)
        print(f"ID: {row[0]}")
        print(f"Vendor Name: {row[1]}")
        print(f"Vendor Site: {row[2]}")
        print(f"Vendor Description: {row[3]}")
        print(f"Parent Company: {row[4]}")
        print(f"HQ Address: {row[5]}")
        print(f"Type of Source: {row[6]}")
        print(f"Contact Info: {row[7]}")
        print(f"Geo Coverage: {row[8]}")
        print(f"Market Research Type: {row[9]}")
        print(f"Therapeutic Area: {row[10]}")
        print(f"Data Product: {row[11]}")
        print(f"Data Categorization: {row[12]}")
        print(f"Key Clients: {row[13]}")

finally:
    cur.close()
    conn.close()