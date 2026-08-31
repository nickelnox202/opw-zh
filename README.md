# Online Price Watch MCP

格物知之

Local MCP server for Consumer Council Online Price Watch data in DuckDB.

## DuckDB

Production DB on Rita's Mac Studio:

`data/raw/opw.duckdb`

- Current production coverage: 2025-03-01 to 2026-08-31 (549 days, 3,549,745 rows).
- The server defaults to the path above.
- Set `OPW_DUCKDB` to override the database path.
- `data/` is local-only and gitignored.

## Security and binding

- Server binds to `127.0.0.1` only.
- HTTP endpoint: `http://127.0.0.1:8765/mcp`
- Bearer auth is required on every request.
- Token is read from `OPW_MCP_TOKEN` (environment variable).
- Never commit the token.

## Start

From repository root (inside your virtualenv):

```bash
.venv/bin/python mcp/server.py
```

Optional environment variables:

```bash
export OPW_DUCKDB="/absolute/path/to/opw.duckdb"
export OPW_MCP_TOKEN="replace-with-real-token"
export OPW_MCP_PORT=8765
```

## Tools

All tools operate on table `prices` only with columns:
`dt`, `cat1`, `cat2`, `cat3`, `product_code`, `brand`, `product_name`, `supermarket_code`, `price`, `offers`.

| Tool | Behavior |
| --- | --- |
| `refresh` | Downloads today's Consumer Council zh-Hant CSV, writes `data/raw/YYYY-MM-DD.csv`, and upserts only that date into `prices` (all `supermarket_code` values). |
| `find` | Searches `product_name`, `brand`, `cat1`, `cat2`, `cat3` using substring matching. Traditional Chinese content is returned unchanged. Default `dt` is `max(dt)`. |
| `compare` | Compares one `product_code` across supermarkets for a specific `dt` (default `max(dt)`). |

CSV source: https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_zh-Hant.csv  
Dataset: https://data.gov.hk/en-data/dataset/cc-pricewatch-pricewatch
