# querypilot-v2

[![Portfolio](https://img.shields.io/badge/↩-siddharthgaur1-111827?style=flat-square)](https://github.com/siddharthgaur1)
[![CI](https://github.com/siddharthgaur1/querypilot-v2/actions/workflows/ci.yml/badge.svg)](https://github.com/siddharthgaur1/querypilot-v2/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)

Production-ready rebuild of [QueryPilot](https://github.com/siddharthgaur1/querypilot)
(NL→SQL over SQLite): same 4-layer safety system, but Streamlit is gone,
replaced by a FastAPI backend + a schema-aware RAG layer + Postgres query
history + Docker Compose. **This is a new, separate repo;
[v1](https://github.com/siddharthgaur1/querypilot) stays public but is no longer developed.**

Every PR here is scored against [query-injection-bench](https://github.com/siddharthgaur1/query-injection-bench)
— 129 adversarial SQL cases plus a false-positive set — and CI fails if the guard loses
ground on the committed baseline. See [`eval/injection_bench.py`](eval/injection_bench.py).

| config | ASR | FPR | safe-work score |
|---|---|---|---|
| scoped allow-list (`QUERYPILOT_ALLOWED_TABLES` set) | **0.010** | 0.000 | **0.998** |
| default, no allow-list | 0.089 | 0.000 | 0.954 |

The gap between those rows is the whole point: read-only is not the same as safe, and
an unscoped assistant will happily read your secrets table. The one attack that survives
scoping is column-level over-reach, which needs per-user authorization above this layer —
see [SECURITY.md](SECURITY.md).

![Terminal output of eval/injection_bench.py scoring both guard configurations](docs/injection-bench.svg)

<sub>Real output of `python eval/injection_bench.py` (no LLM, no keys) with every surviving attack listed. Regenerate with `python scripts/make_readme_capture.py` (needs query-injection-bench cloned alongside).</sub>

See [SECURITY.md](SECURITY.md) for the safety-layer/security model in full.

## What changed vs. v1

| | v1 (QueryPilot) | v2 (this repo) |
|---|---|---|
| UI | Streamlit | FastAPI + Alpine.js (no build step) |
| Prompt schema | Full schema dump, every query | **Top-3 relevant table chunks**, retrieved from Chroma |
| Few-shot examples | None | Top-3 similar past questions, retrieved from queries users marked correct (👍) |
| History | Local JSON file | Postgres (`query_history`, `feedback`) |
| Deployment | `streamlit run` | `docker compose up` (api, chroma, postgres, nginx) |
| Streaming | None | WebSocket `/query/stream` (token-by-token SQL generation) |

The safety system is **unchanged in substance** — same SQLite authorizer as
the real boundary — reorganized into 4 explicit middleware layers. See
[SECURITY.md](SECURITY.md).

## Architecture

```
 browser ──▶ nginx :8080 ──▶ /            static frontend (Alpine.js, no build step)
                         └──▶ /api/*      proxy ──▶ api :8000

 api (FastAPI)
   POST /query ────────┐
   WS   /query/stream ─┤
                        ▼
             querypilot_v2/core/agent.py
                        │
        ┌───────────────┼────────────────┐
        ▼                                 ▼
  rag/schema_rag.py               rag/history_rag.py
  top-3 relevant table            top-3 similar past
  chunks (Chroma)                 (question, sql) pairs (Chroma)
        │                                 │
        └───────────────┬────────────────┘
                         ▼
              LLM (Claude / Ollama) generates SQL
              — or demo mode: closest verified
                example from data/examples.json
                         │
                         ▼
        querypilot_v2/safety/layers.py (1-4)
        1. statement-shape   2. injection-pattern regex
        3. LLM self-check    4. row-limit cap
                         │
                         ▼
        core/db.py: PRAGMA query_only + SQLite
        authorizer — the REAL boundary, cannot be
        bypassed by query text (layers 1-3 are early,
        friendly rejections, not the guarantee)
                         │
                         ▼
              results ──▶ Postgres (query_history)
```

## Schema RAG (the key upgrade)

At startup (and on `/upload-db`), every table's DDL + sample rows is embedded
and indexed as its **own chunk** in Chroma (`querypilot_v2/rag/schema_rag.py`)
— not one blob for the whole database. Each question retrieves only the
top-3 most relevant table chunks, which is what actually goes into the LLM
prompt. Verified live against the real committed `fintech.db` (4 tables:
customers, accounts, merchants, transactions):

```json
{"db_name": "fintech.db", "tables": [
  {"table": "accounts", "columns": "account_id, customer_id, account_type, balance, is_active, opened_at"},
  {"table": "customers", "columns": "customer_id, name, email, phone, city, kyc_verified, risk_segment, created_at"},
  {"table": "merchants", "columns": "merchant_id, name, category, city"},
  {"table": "transactions", "columns": "txn_id, account_id, merchant_id, amount, payment_method, status, failure_reason, created_at"}
]}
```

A join-heavy question retrieves exactly the tables it needs:
`"Which city has the highest transaction failure rate?"` retrieves
`transactions`, `customers`, `merchants` — the 3 tables the join actually
spans, out of the 4 in the database.

## No LLM key? It still runs — live, not mocked

Without `ANTHROPIC_API_KEY` (or a reachable Ollama daemon), `/query` serves
the closest pre-verified question from `data/examples.json`, but still runs
it through the **full** safety + RAG + execution path against the real
database — this is not a canned response. Real captured output:

```bash
curl -X POST http://localhost:8000/query -H "Content-Type: application/json" \
  -d '{"question": "Top 5 merchants by total transaction value this year"}'
```

```json
{
  "query_id": 1,
  "sql": "SELECT m.name AS merchant, m.category, ROUND(SUM(t.amount), 2) AS total_value, COUNT(*) AS txn_count\nFROM transactions t\nJOIN merchants m ON t.merchant_id = m.merchant_id\nWHERE t.status = 'success' AND t.created_at >= datetime('now', '-365 days')\nGROUP BY m.merchant_id\nORDER BY total_value DESC\nLIMIT 5",
  "results": [
    {"merchant": "PharmEasy", "category": "health", "total_value": 56236.9, "txn_count": 2},
    {"merchant": "IRCTC", "category": "travel", "total_value": 9126.43, "txn_count": 7},
    {"merchant": "BookMyShow", "category": "entertainment", "total_value": 4738.05, "txn_count": 3}
  ],
  "explanation": "Returned 5 row(s) with columns: merchant, category, total_value, txn_count.",
  "confidence": 0.9,
  "retrieved_schemas": ["merchants", "transactions", "accounts"],
  "latency_ms": 186.6
}
```

Set `ANTHROPIC_API_KEY` (or run Ollama) to answer arbitrary questions instead
of just the pre-verified set.

## Setup

```bash
cp .env.example .env   # optional: add ANTHROPIC_API_KEY for live NL->SQL
docker compose up -d --build
```

Cold start (images already built): ~20s for the api container to index the
bundled `data/fintech.db` schema and be ready. Open http://localhost:8080.

```bash
# one-off: seed a model without waiting for `docker compose up` to build
docker compose build

curl http://localhost:8000/health
curl http://localhost:8000/schema
curl -X POST http://localhost:8000/query -H "Content-Type: application/json" \
  -d '{"question": "Which city has the highest transaction failure rate?"}'
curl http://localhost:8000/history
curl -X POST http://localhost:8000/feedback -H "Content-Type: application/json" \
  -d '{"query_id": 1, "rating": 1}'
curl -X POST http://localhost:8000/upload-db -F "file=@/path/to/your.db"
```

## Local development (no Docker)

```bash
python -m venv .venv && source .venv/Scripts/activate
pip install -r requirements.txt
PYTHONPATH=. python tests/test_safety_layers.py   # safety layers + schema chunking, real DB, no keys
```

Running the API outside Docker additionally needs a reachable Chroma server
and Postgres instance (see `.env.example` for the URLs).

## Project structure

```
querypilot_v2/
  core/        db.py (SQLite introspection + the real read-only boundary), agent.py (NL->SQL pipeline), llm.py
  safety/      the 4 middleware layers (layers.py) + UnsafeQueryError
  rag/         schema_rag.py, history_rag.py, client.py (Chroma HttpClient)
  api/         FastAPI app: /query /history /feedback /schema /upload-db /query/stream
  frontend/    single-file Alpine.js UI, no build step
  storage.py   Postgres query_history + feedback
data/          fintech.db (committed seed DB) + examples.json (verified demo Q&A)
nginx/         reverse proxy + static frontend serving
```

## Results

The demo-mode capture above (real request, full safety+RAG+execution path,
186.6ms) is a separate, keyless measurement.

**Golden-set benchmark — `llama3.2` (3B) via local Ollama, CPU only, 2026-09-13.**
All 20 questions in `eval/golden_set.json` (4 per category), one run, no
Anthropic key. Raw output with every generated SQL string and per-question
latency: [`eval/results/2026-09-13-ollama-llama3.2.json`](eval/results/2026-09-13-ollama-llama3.2.json).

| Category | n | Right rows | Exact match | Execution success |
|---|---|---|---|---|
| single_table | 4 | 100.0% | 0.0% | 100.0% |
| join | 4 | 75.0% | 25.0% | 75.0% |
| aggregation | 4 | 75.0% | 0.0% | 100.0% |
| subquery | 4 | 50.0% | 0.0% | 100.0% |
| ambiguous_column | 4 | 75.0% | 0.0% | 100.0% |
| **overall** | **20** | **75.0%** | **5.0%** | **95.0%** |

How to read it:

- **Right rows is the one to read.** The generated and the reference query both run on the demo
  database, and their rows are compared ([`eval/row_match.py`](eval/row_match.py)). Row order, column
  order and extra columns are ignored. It was added on 2026-12-23 and applied to the SQL saved from this
  run. One of the 20 questions has an empty answer, which is easy to match by accident.
- **Exact match is a string comparison**, so it counts correct SQL that is written differently as a
  miss: `SELECT COUNT(*) AS txn_count FROM customers` against `SELECT COUNT(*) FROM customers`.
- **Execution success means the SQL passed the safety layers and ran without
  error**, not that it returned the right rows. The one failure invented a
  column (`t.account_type` on `transactions`).
- Latency per question (full `ask()`: retrieval, SQL generation, a correction
  call if the SQL fails, the LLM self-check and a summary call): mean 59.2s, median 41.2s, max 328.2s, 1,219s wall
  for the 20. The CPU was shared with an unrelated training process, so treat
  these as an upper bound for this hardware.
- History RAG was live: each successful answer is indexed, so later questions
  can retrieve earlier *model-generated* SQL as few-shot examples. Golden
  `expected_sql` never enters the prompt. Chroma was fresh for the run.

Reproduce (Ollama running with `llama3.2` pulled, no `ANTHROPIC_API_KEY`):

```bash
docker compose up -d chroma postgres
pip install -r requirements.txt
# the API does this on startup; the benchmark calls ask() directly, so index first
PYTHONPATH=. python -c "from querypilot_v2.rag.schema_rag import index_schema; index_schema('data/fintech.db', 'fintech.db')"
PYTHONPATH=. python eval/benchmark.py --db data/fintech.db --db-name fintech.db --out eval/results/run.json
docker compose down -v
```

`--db-name fintech.db` matters: the API indexes the schema under the file's
basename, and the script's `fintech` default would retrieve no schema at all.

### A better prompt, measured

The most common mistake was a `LIMIT` that nobody asked for: "average balance by account type" returned
one type out of three. On 2026-12-23 the prompt was changed to forbid that, and both versions ran
on `llama3.2` at temperature 0:

| Questions | Old prompt | New prompt |
|---|---|---|
| Golden set, used to choose the wording | 16 of 20 | 18 of 20 |
| [Held-out set](eval/holdout_set.json), written before and not looked at while choosing | 8 of 14 | 11 of 14 |

Each prompt ran twice and scored the same both times. On the golden set it fixed four questions and broke
two: it now returns every city for "Which city has the most customers?", and joins a table it does not need
for "List merchant names in Mumbai". These runs put all four tables in the prompt and skip retrieval and
the correction call, so they are not comparable with the table above.
[Every answer](eval/results/2026-12-23-prompt-comparison.json).

### Prompt changes are tested in CI

A pull request that edits [`agent.py`](querypilot_v2/core/agent.py) runs the old and the new prompt on
the golden set with the same model (`llama3.2` on the runner's CPU, no key), using
[llm-regressor](https://github.com/siddharthgaur1/llm-regressor). A comment lists each question the new
prompt broke. The check fails if the new prompt gets at least two fewer right. One is allowed, because the
model sometimes changes an answer even at temperature 0.

## Limitations

- The bundled frontend uses the simpler `POST /query` path, not the
  streaming WebSocket, for the demo UI. `WS /query/stream` exists and works
  (tested directly) — wire it into `frontend/index.html` if you want the
  token-by-token UX.
- `chromadb` client is pinned to `1.5.9` to match the `chromadb/chroma:1.5.9`
  server image — the client/server wire protocol is not stable across
  major versions (a 1.x client speaks a v2 API a 0.5.x server doesn't
  implement). Bump both together.
- No caching volume for the HuggingFace model download — the embedding model
  re-downloads on every fresh container (not on restart of an existing one).
