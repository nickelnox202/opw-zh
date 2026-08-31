# Online Price Watch MCP

格物知之

Local MCP server on Rita’s Mac Studio. Tools read the Consumer Council Online Price Watch table `prices` in DuckDB. Traditional Chinese names come from the zh-Hant daily file.

## DuckDB

Production file (gitignored, do not push):

`data/opw.duckdb`

Loaded range: 2025-03-01 → 2026-08-31, 549 days, 3,549,745 rows. Override with `OPW_DUCKDB` if needed. Do not re-ingest history to start the server.

`data/` is local only.

## Auth

The server reads a Bearer secret. Do not commit it. Do not put it in this repo.

1. **macOS Keychain (preferred on this Studio)**  
   Service name: `opw-mcp-token`. If that item exists, start the server with no token in the shell:
   ```bash
   .venv/bin/python mcp/server.py
   ```
   First run may show a Keychain prompt: Allow `/usr/bin/python3` or the venv Python to access `opw-mcp-token`.

2. **Environment override** (wins over Keychain):
   ```bash
   export OPW_MCP_TOKEN='replace-with-a-long-random-secret'
   ```

Optional:

```bash
export OPW_MCP_PORT=8765
export OPW_MCP_KEYCHAIN_SERVICE=opw-mcp-token
export OPW_DUCKDB=/Users/nickelserver/Desktop/01_project/opw-zh/data/opw.duckdb
```

A `.env` file is gitignored if you use one.

## Start

From the repo root, with the project virtualenv:

```bash
.venv/bin/python mcp/server.py
```

Binds **127.0.0.1:8765** only (not public). MCP endpoint: `http://127.0.0.1:8765/mcp`

Every request needs:

`Authorization: Bearer $OPW_MCP_TOKEN`

Missing or wrong token → 401.

## Tools

Against table `prices` only (`dt`, `cat1`, `cat2`, `cat3`, `product_code`, `brand`, `product_name`, `supermarket_code`, `price`, `offers`).

| Tool | What it does |
| --- | --- |
| `refresh` | GET today’s Council zh-Hant CSV, write `data/raw/YYYY-MM-DD.csv`, upsert that `dt` into `prices`. All `supermarket_code` values. |
| `find` | Search `product_name` / `brand` / `cat1`–`cat3` (Traditional Chinese strings are stored and returned as-is). Default `dt` = max(dt). |
| `compare` | One `product_code` across chains for a `dt` (default max(dt)). |

CSV source: https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_zh-Hant.csv  
Dataset: https://data.gov.hk/en-data/dataset/cc-pricewatch-pricewatch
