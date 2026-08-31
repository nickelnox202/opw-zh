#!/usr/bin/env python3
"""格物知之 MCP server: refresh / find / compare against local DuckDB prices."""

from __future__ import annotations

import hmac
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "raw" / "opw.duckdb"
RAW_DIR = ROOT / "data" / "raw"
LIVE_CSV = (
    "https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_zh-Hant.csv"
)
USER_AGENT = "opw-zh-ingest/1.0"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_KEYCHAIN_SERVICE = "opw-mcp-token"
_TOKEN: str | None = None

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

mcp = MCPServer(
    "opw-zh",
    instructions=(
        "格物知之. Tools against DuckDB table prices only: "
        "refresh (today's Consumer Council zh-Hant CSV), "
        "find (product_name / brand / cat1-3, Traditional Chinese), "
        "compare (one product_code across supermarket_code for a dt)."
    ),
)


def db_path() -> Path:
    override = os.environ.get("OPW_DUCKDB")
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_DB


def connect(*, read_only: bool) -> duckdb.DuckDBPyConnection:
    path = db_path()
    if not path.exists():
        raise FileNotFoundError(f"DuckDB not found: {path}")
    return duckdb.connect(str(path), read_only=read_only)


def max_dt(con: duckdb.DuckDBPyConnection) -> date:
    value = con.execute("SELECT max(dt) FROM prices").fetchone()[0]
    if value is None:
        raise RuntimeError("prices table is empty")
    return value


def parse_dt(value: str | None, con: duckdb.DuckDBPyConnection) -> date:
    if value is None or value.strip() == "":
        return max_dt(con)
    return datetime.strptime(value.strip(), "%Y-%m-%d").date()


def row_to_dict(columns: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in zip(columns, row, strict=True):
        if isinstance(val, date):
            out[key] = val.isoformat()
        else:
            out[key] = val
    return out


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def _token_from_keychain(service: str) -> str:
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-w"],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(
            f"Keychain service {service!r} was not readable"
            + (f": {detail}" if detail else "")
        ) from exc
    token = result.stdout.strip()
    if not token:
        raise RuntimeError(f"Keychain service {service!r} is empty")
    return token


def required_token() -> str:
    """Bearer secret: env OPW_MCP_TOKEN, else macOS Keychain service opw-mcp-token."""
    global _TOKEN
    if _TOKEN:
        return _TOKEN
    env = os.environ.get("OPW_MCP_TOKEN", "").strip()
    if env:
        _TOKEN = env
        return _TOKEN
    service = os.environ.get("OPW_MCP_KEYCHAIN_SERVICE", DEFAULT_KEYCHAIN_SERVICE)
    _TOKEN = _token_from_keychain(service)
    return _TOKEN


class BearerAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Response:
        try:
            expected = required_token()
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        auth = request.headers.get("authorization", "")
        scheme, _, provided = auth.partition(" ")
        ok = (
            scheme.lower() == "bearer"
            and provided
            and hmac.compare_digest(provided, expected)
        )
        if not ok:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def refresh() -> dict[str, Any]:
    """Download today's Consumer Council Traditional Chinese CSV and upsert that day into prices.

    Source: https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_zh-Hant.csv
    Writes data/raw/YYYY-MM-DD.csv then INSERT OR REPLACE into prices with dt = that file date.
    Keeps every supermarket_code in the file (WELLCOME, PARKNSHOP, JASONS, WATSONS, AEON, DCHFOOD, MANNINGS, LUNGFUNG, SASA, and any others).
    Does not re-ingest historical days.
    """
    today = date.today()
    blob = http_get(LIVE_CSV)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = RAW_DIR / f"{today.isoformat()}.csv"
    csv_path.write_bytes(blob)

    con = connect(read_only=False)
    try:
        fd, tmp = tempfile.mkstemp(prefix=f"opw-{today.isoformat()}-", suffix=".csv")
        os.close(fd)
        tmp_path = Path(tmp)
        try:
            tmp_path.write_bytes(blob)
            con.execute(INSERT_SQL, [today.isoformat(), str(tmp_path)])
        finally:
            tmp_path.unlink(missing_ok=True)
        rows = con.execute(
            "SELECT count(*) FROM prices WHERE dt = ?", [today]
        ).fetchone()[0]
        codes = [
            r[0]
            for r in con.execute(
                "SELECT supermarket_code FROM prices WHERE dt = ? GROUP BY 1 ORDER BY 1",
                [today],
            ).fetchall()
        ]
    finally:
        con.close()
    return {
        "dt": today.isoformat(),
        "rows_upserted": rows,
        "file_bytes": len(blob),
        "path": str(csv_path),
        "supermarket_codes": codes,
    }


def find(query: str, dt: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Search prices by product_name, brand, cat1, cat2, or cat3.

    query is matched with ILIKE (substring). Traditional Chinese strings such as 嘉頓 or 麵包 are valid and returned as stored.
    dt defaults to the latest ingest day (max(dt)). limit caps the number of rows (default 20, max 100).
    """
    if not query or not query.strip():
        raise ValueError("query is required")
    limit = max(1, min(int(limit), 100))
    needle = f"%{query.strip()}%"
    con = connect(read_only=True)
    try:
        day = parse_dt(dt, con)
        columns = [
            "dt",
            "cat1",
            "cat2",
            "cat3",
            "product_code",
            "brand",
            "product_name",
            "supermarket_code",
            "price",
            "offers",
        ]
        rows = con.execute(
            """
            SELECT dt, cat1, cat2, cat3, product_code, brand, product_name,
                   supermarket_code, price, offers
            FROM prices
            WHERE dt = ?
              AND (
                    product_name ILIKE ?
                 OR brand ILIKE ?
                 OR cat1 ILIKE ?
                 OR cat2 ILIKE ?
                 OR cat3 ILIKE ?
              )
            ORDER BY product_name, supermarket_code
            LIMIT ?
            """,
            [day, needle, needle, needle, needle, needle, limit],
        ).fetchall()
        return {
            "dt": day.isoformat(),
            "query": query.strip(),
            "count": len(rows),
            "rows": [row_to_dict(columns, r) for r in rows],
        }
    finally:
        con.close()


def compare(product_code: str, dt: str | None = None) -> dict[str, Any]:
    """Compare one product_code across all supermarket_code values for a given dt.

    dt defaults to the latest ingest day (max(dt)). Returns every chain that has that product that day.
    """
    if not product_code or not product_code.strip():
        raise ValueError("product_code is required")
    code = product_code.strip()
    con = connect(read_only=True)
    try:
        day = parse_dt(dt, con)
        columns = [
            "dt",
            "product_code",
            "brand",
            "product_name",
            "supermarket_code",
            "price",
            "offers",
        ]
        rows = con.execute(
            """
            SELECT dt, product_code, brand, product_name, supermarket_code, price, offers
            FROM prices
            WHERE product_code = ? AND dt = ?
            ORDER BY supermarket_code
            """,
            [code, day],
        ).fetchall()
        return {
            "dt": day.isoformat(),
            "product_code": code,
            "count": len(rows),
            "rows": [row_to_dict(columns, r) for r in rows],
        }
    finally:
        con.close()


mcp.tool()(refresh)
mcp.tool()(find)
mcp.tool()(compare)


def build_app():
    app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        host=HOST,
    )
    app.add_middleware(BearerAuthMiddleware)
    return app


def main() -> int:
    try:
        required_token()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    port = int(os.environ.get("OPW_MCP_PORT", str(DEFAULT_PORT)))
    print(
        json.dumps(
            {
                "server": "格物知之",
                "host": HOST,
                "port": port,
                "path": "/mcp",
                "duckdb": str(db_path()),
                "tools": ["refresh", "find", "compare"],
            }
        ),
        flush=True,
    )
    uvicorn.run(build_app(), host=HOST, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
