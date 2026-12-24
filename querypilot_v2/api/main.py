"""FastAPI backend: schema-RAG-augmented NL->SQL, query history + feedback in
Postgres, SQLite DB upload/(re)indexing, and a token-streaming WebSocket."""
from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from querypilot_v2 import storage
from querypilot_v2.config import (
    DATA_DIR,
    DEFAULT_DB_PATH,
    MAX_UPLOAD_MB,
)
from querypilot_v2.core import db as core_db
from querypilot_v2.core.agent import ask
from querypilot_v2.core.llm import has_llm_backend
from querypilot_v2.rag.history_rag import index_query
from querypilot_v2.rag.schema_rag import index_schema, schema_summary

log = structlog.get_logger()

DEFAULT_DB_NAME = os.path.basename(DEFAULT_DB_PATH)


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init_pool()
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(DEFAULT_DB_PATH):
        index_schema(DEFAULT_DB_PATH, DEFAULT_DB_NAME)
        log.info("default_db_indexed", db=DEFAULT_DB_NAME)
    yield
    storage.close_pool()


app = FastAPI(title="querypilot-v2", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class QueryRequest(BaseModel):
    question: str
    db_path: str | None = None


class FeedbackRequest(BaseModel):
    query_id: int
    rating: int  # 1 or -1
    correction: str = ""


def _resolve_db(db_path: str | None) -> tuple[str, str]:
    path = db_path or DEFAULT_DB_PATH
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail=f"database not found: {path}")
    return path, os.path.basename(path)


def _answer(question: str, path: str, name: str, on_event: Callable[[dict], None] | None = None) -> dict:
    """Ask, save to history, and return the response body. Shared by /query and /query/stream."""
    start = time.perf_counter()
    result = ask(question, path, name, on_event=on_event)
    latency_ms = (time.perf_counter() - start) * 1000

    query_id = storage.save_query(
        name, question, result.sql, len(result.rows), result.error, result.corrected,
        result.confidence, latency_ms, result.retrieved_schemas,
    )

    if result.error:
        raise HTTPException(status_code=400, detail=result.error)

    return {
        "query_id": query_id,
        "sql": result.sql,
        "results": result.records(),
        "explanation": result.explanation,
        "confidence": result.confidence,
        "retrieved_schemas": [c["table"] for c in result.retrieved_schemas],
        "latency_ms": round(latency_ms, 1),
    }


@app.post("/query")
def query(req: QueryRequest):
    path, name = _resolve_db(req.db_path)
    return _answer(req.question, path, name)


@app.get("/history")
def history(limit: int = 20, offset: int = 0):
    return storage.list_history(limit=limit, offset=offset)


@app.post("/feedback")
def feedback(req: FeedbackRequest):
    if req.rating not in (1, -1):
        raise HTTPException(status_code=400, detail="rating must be 1 or -1")
    storage.save_feedback(req.query_id, req.rating, req.correction)
    # Few-shot history grows only from confirmed-correct queries (see rag/history_rag.py).
    # A stable id makes a repeated thumbs-up an upsert, not a duplicate example.
    if req.rating == 1:
        q = storage.get_query(req.query_id)
        if q and not q["error"]:
            index_query(q["db_name"], q["question"], q["sql"], doc_id=f"query-{req.query_id}")
    return {"status": "ok"}


@app.get("/schema")
def schema(db_path: str | None = None):
    _, name = _resolve_db(db_path)
    return {"db_name": name, "tables": schema_summary(name)}


@app.post("/upload-db")
async def upload_db(file: UploadFile):
    if not file.filename.endswith(".db"):
        raise HTTPException(status_code=400, detail="only .sqlite/.db files are accepted")

    # basename only + resolve-inside-DATA_DIR guards against path traversal
    # (e.g. "../../etc/passwd.db") — same pattern used across the other repos.
    safe_name = os.path.basename(file.filename)
    dest = os.path.abspath(os.path.join(DATA_DIR, safe_name))
    if not dest.startswith(os.path.abspath(DATA_DIR) + os.sep):
        raise HTTPException(status_code=400, detail="invalid filename")

    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    contents = await file.read(max_bytes + 1)
    if len(contents) > max_bytes:
        raise HTTPException(status_code=413, detail=f"database larger than {MAX_UPLOAD_MB} MB")

    # Validate a side file, then swap it in: a bad upload never replaces an existing DB.
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        f.write(contents)
    if not core_db.is_sqlite_db(tmp):
        os.remove(tmp)
        raise HTTPException(status_code=400, detail="not a valid SQLite database")
    os.replace(tmp, dest)

    n_tables = index_schema(dest, safe_name)
    return {"db_name": safe_name, "tables_indexed": n_tables}


@app.get("/health")
def health():
    return {"status": "ok", "llm_backend": has_llm_backend(), "db_connected": storage.ping()}


@app.websocket("/query/stream")
async def query_stream(ws: WebSocket):
    """Send {"question": ...}, receive the progress events of `ask`, then one `result` (the
    same body as POST /query) or one `error`."""
    await ws.accept()
    try:
        req = QueryRequest.model_validate(await ws.receive_json())
        path, name = _resolve_db(req.db_path)

        # `ask` blocks for as long as the model writes, so it runs in a thread and hands its
        # events to this loop. None marks the end.
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[dict | None] = asyncio.Queue()
        answer = asyncio.create_task(asyncio.to_thread(
            _answer, req.question, path, name, lambda event: loop.call_soon_threadsafe(events.put_nowait, event),
        ))
        answer.add_done_callback(lambda _: events.put_nowait(None))
        while (event := await events.get()) is not None:
            await ws.send_json(jsonable_encoder(event))
        final = {"event": "result", **await answer}
    except WebSocketDisconnect:
        return
    except ValueError:  # not JSON, or no question in it
        final = {"event": "error", "detail": 'send {"question": "..."}'}
    except HTTPException as e:
        final = {"event": "error", "detail": e.detail}
    except Exception:  # noqa: BLE001 - tell the client, keep the details in the log
        log.exception("query_stream_failed")
        final = {"event": "error", "detail": "query failed"}
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):  # the client may have left
        await ws.send_json(jsonable_encoder(final))
        await ws.close()
