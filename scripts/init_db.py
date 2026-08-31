#!/usr/bin/env python3
"""Initialize the OPW DuckDB database schema.

Connects to (creating if needed) data/opw.duckdb and ensures the `prices`
table exists. No rows are inserted.
"""
import os
import sys

import duckdb

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "opw.duckdb")

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS prices (
    dt DATE,
    cat1 VARCHAR,
    cat2 VARCHAR,
    cat3 VARCHAR,
    product_code VARCHAR,
    brand VARCHAR,
    product_name VARCHAR,
    supermarket_code VARCHAR,
    price DOUBLE,
    offers VARCHAR,
    PRIMARY KEY (dt, product_code, supermarket_code)
)
"""


def main() -> int:
    con = duckdb.connect(DB_PATH)
    try:
        con.execute(CREATE_SQL)

        exists = con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'prices'"
        ).fetchone()[0]
        cols = [
            row[0]
            for row in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'prices' ORDER BY ordinal_position"
            ).fetchall()
        ]
    finally:
        con.close()

    print(f"DB path: {DB_PATH}")
    print(f"Table 'prices' exists: {bool(exists)}")
    print(f"Columns: {', '.join(cols)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
