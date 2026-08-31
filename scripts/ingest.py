#!/usr/bin/env python3
"""Download official OPW daily CSVs and upsert them into data/opw.duckdb.

Zip packs and the live CSV are held in memory. Each CSV is written to a
temp file only long enough for DuckDB to read it, then deleted. Durable
files under data/raw/ are not kept.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DB_PATH = DATA_DIR / "opw.duckdb"

LIVE_CSV = (
    "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_zh-Hant.csv"
)
LIST_URL = "https://app.data.gov.hk/v1/historical-archive/list-file-versions"
GET_URL = "https://app.data.gov.hk/v1/historical-archive/get-file"
USER_AGENT = "opw-zh-ingest/1.0"
HISTORY_START = date(2025, 3, 1)
CSV_NAME_RE = re.compile(r"(20\d{6})-\d{4}-pricewatch_zh-Hant\.csv$", re.IGNORECASE)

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

INSERT_SQL = """
INSERT OR REPLACE INTO prices
SELECT
    ?::DATE AS dt,
    "貨品分類1" AS cat1,
    "貨品分類2" AS cat2,
    "貨品分類3" AS cat3,
    "貨品編號" AS product_code,
    "品牌" AS brand,
    "貨品名稱" AS product_name,
    "超市代號" AS supermarket_code,
    TRY_CAST("價格" AS DOUBLE) AS price,
    "優惠" AS offers
FROM read_csv(?, header=true, encoding='utf-8', auto_detect=true)
"""


def http_get(url: str, timeout: int = 120, retries: int = 3) -> bytes:
    last_err: Exception | None = None
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"GET failed after {retries} tries: {url}") from last_err


def encoded_live_url() -> str:
    return urllib.parse.quote(LIVE_CSV, safe="")


def list_archive(start: date, end: date) -> dict:
    qs = urllib.parse.urlencode(
        {
            "url": LIVE_CSV,
            "start": start.strftime("%Y%m%d"),
            "end": end.strftime("%Y%m%d"),
        }
    )
    payload = http_get(f"{LIST_URL}?{qs}")
    return json.loads(payload.decode("utf-8"))


def extract_csv_date(name: str) -> date | None:
    base = Path(name).name
    match = CSV_NAME_RE.search(base)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%d").date()


def upsert_csv_bytes(con: duckdb.DuckDBPyConnection, dt: date, content: bytes) -> None:
    fd, path = tempfile.mkstemp(prefix=f"opw-{dt.isoformat()}-", suffix=".csv")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        con.execute(INSERT_SQL, [dt.isoformat(), path])
    finally:
        Path(path).unlink(missing_ok=True)


def ingest_zip_pack(con: duckdb.DuckDBPyConnection, timestamp: str) -> tuple[list[date], int]:
    url = f"{GET_URL}?url={encoded_live_url()}&time={urllib.parse.quote(timestamp)}"
    blob = http_get(url)
    saved: list[date] = []
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            dt = extract_csv_date(info.filename)
            if dt is None:
                continue
            upsert_csv_bytes(con, dt, zf.read(info))
            saved.append(dt)
    return saved, len(blob)


def ingest_today(con: duckdb.DuckDBPyConnection, today: date) -> int:
    blob = http_get(LIVE_CSV)
    upsert_csv_bytes(con, today, blob)
    return len(blob)


def calendar_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def clear_raw_dir() -> int:
    if not RAW_DIR.exists():
        return 0
    removed = 0
    for path in RAW_DIR.glob("*.csv"):
        path.unlink()
        removed += 1
    return removed


def print_stats(
    con: duckdb.DuckDBPyConnection,
    today: date,
    downloaded_bytes: int,
    raw_remaining: int,
) -> None:
    days, min_dt, max_dt, row_count = con.execute(
        "SELECT count(DISTINCT dt), min(dt), max(dt), count(*) FROM prices"
    ).fetchone()
    present = {
        row[0]
        for row in con.execute("SELECT DISTINCT dt FROM prices").fetchall()
    }
    gaps = [
        d.isoformat()
        for d in calendar_days(HISTORY_START, today)
        if d not in present
    ]
    codes = [
        row[0]
        for row in con.execute(
            "SELECT supermarket_code FROM prices GROUP BY 1 ORDER BY 1"
        ).fetchall()
    ]
    print(f"days ingested: {days}")
    print(f"min(dt): {min_dt}")
    print(f"max(dt): {max_dt}")
    print(f"row count: {row_count}")
    print(f"downloaded bytes: {downloaded_bytes}")
    print(f"raw csvs remaining: {raw_remaining}")
    print(f"gap list ({len(gaps)}): {', '.join(gaps) if gaps else '(none)'}")
    print(f"supermarket_code count: {len(codes)}")
    print(f"supermarket_code values: {', '.join(codes)}")


def main() -> int:
    today = date.today()
    yesterday = today - timedelta(days=1)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(str(DB_PATH))
    downloaded_bytes = 0
    ingested: list[date] = []
    failed_packs: list[str] = []
    try:
        con.execute(CREATE_SQL)

        print(f"Listing archive {HISTORY_START.isoformat()} .. {yesterday.isoformat()}")
        meta = list_archive(HISTORY_START, yesterday)
        packs = meta.get("data-files") or []
        print(f"zip packs: {len(packs)}")

        for pack in packs:
            ts = pack.get("timestamp")
            if not ts:
                continue
            try:
                saved, nbytes = ingest_zip_pack(con, ts)
                downloaded_bytes += nbytes
                ingested.extend(saved)
                print(f"  pack {ts}: {len(saved)} csv(s)")
            except Exception as exc:  # noqa: BLE001 - skip pack, record gap later
                failed_packs.append(ts)
                print(f"  pack {ts}: FAILED ({exc}); skipping")

        print(f"Downloading live CSV for {today.isoformat()}")
        downloaded_bytes += ingest_today(con, today)
        ingested.append(today)

        raw_removed = clear_raw_dir()
        print(f"upserted files: {len(ingested)}")
        print(f"raw csvs deleted: {raw_removed}")
        if failed_packs:
            print(f"failed packs skipped: {', '.join(failed_packs)}")
        remaining = len(list(RAW_DIR.glob("*.csv"))) if RAW_DIR.exists() else 0
        print_stats(con, today, downloaded_bytes, remaining)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
