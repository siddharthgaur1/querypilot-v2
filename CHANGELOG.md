# Changelog

## [Unreleased]

2026-12-24:

- The UI shows the SQL while the model writes it, then the rows, then the self-check and summary. If a WebSocket can't connect, it falls back to `POST /query`.
- `WS /query/stream` now runs the same pipeline as `POST /query`. It used to skip the retry, the self-check and the summary, never saved failed questions, and blocked the server while the model was writing. Its `result` event has the `/query` body (`execution_ms` is gone, `latency_ms` takes its place).
- `docker-compose.yml`: the `hf_cache` volume keeps the embedding model, so a new `api` container no longer downloads it again. `docker compose down -v` removes it with the other volumes.

2026-12-23:

- Prompt: no `LIMIT` unless the question asks for a top N or a single best. On `llama3.2`, 16 → 18 of 20 golden questions and 8 → 11 of 14 held-out ones return the right rows.
- `_extract_sql` accepts an answer whose closing code fence is missing.
- `eval/benchmark.py` scores the returned rows (`right_rows`), and `--rescore` applies that to a saved run. The 2026-09-13 run gets 75%, against 5% exact match. Five golden reference queries now select only what the question asks for.
- Pull requests that edit the prompt run the old and new versions against each other on `llama3.2` with llm-regressor (`.github/workflows/prompt-regression.yml`).

2026-09-28:

- Few-shot history (Chroma `history__<db>`) is indexed only when a user marks a query correct via `POST /feedback` (rating 1). Previously every query that executed was indexed, so wrong-but-valid SQL became a few-shot example.
- `/upload-db`: `MAX_UPLOAD_MB` cap (default 50, 413 past it); SQLite magic header + `PRAGMA quick_check` validation on a side file before it replaces anything. nginx `client_max_body_size` raised from the 1m default to 50m to match.
- `docker-compose.yml`: Chroma healthcheck (bash `/dev/tcp` GET of `/api/v2/heartbeat`; the image has no curl); the API waits for it.
- nginx: 30 req/min per IP (burst 10, 429) on `/api/query` and the `/api/query/stream` handshake. CI runs `nginx -t`.

2026-09-13:

- First live golden-set run: `llama3.2` (3B) via local Ollama on CPU, all 20 questions — 5.0% exact match, 95.0% execution success. Raw results in `eval/results/2026-09-13-ollama-llama3.2.json`; table and caveats in the README's Results section.
- `docker-compose.yml`: Chroma server image `0.5.20` → `1.5.9` (persist path `/data`). The client had already moved to `chromadb==1.5.9`, which cannot talk to a 0.5.x server, so the compose stack was broken for the RAG path.
- `eval/benchmark.py`: `--out` writes summary plus per-case results as JSON.

Baseline snapshot as of the portfolio hygiene pass (2026-08-04):

- Production rebuild of QueryPilot v1: FastAPI + schema-aware RAG (Chroma) + Postgres query history + Docker Compose, replacing the Streamlit + full-schema-dump approach.
- Ported v1's manually-curated 20-question golden set (`eval/golden_set.json`) and rewrote the benchmark script (`eval/benchmark.py`) against this repo's actual `ask()` pipeline — v1's benchmark compared two internal approaches this repo doesn't have, so it wasn't a straight copy.
- No exact-match/execution-success numbers against the golden set are committed yet — running `eval/benchmark.py` needs a live LLM backend; tracked as an open issue.
- This repo was briefly and incorrectly archived in favor of the older, weaker `querypilot` during the Phase 1 prune — restored and corrected.
