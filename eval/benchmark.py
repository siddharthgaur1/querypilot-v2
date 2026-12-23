"""Run the golden query set (eval/golden_set.json, ported from the original
QueryPilot's manually-curated 20-question set) through the live ask() pipeline
and report right-rows / exact-match / execution-success per category.

Requires a working LLM backend (ANTHROPIC_API_KEY or a local Ollama daemon) --
every case makes a real LLM call, so repeated runs cost real money or a local
GPU/CPU cycle. Results are NOT committed pre-computed; run this yourself and
paste the printed summary into the README's Results table.

Usage:
    python eval/benchmark.py --db data/fintech.db
    python eval/benchmark.py --rescore eval/results/run.json   # no model needed
"""
from __future__ import annotations

import argparse
import json
import re
import time
from collections import defaultdict
from pathlib import Path

from row_match import compare

GOLDEN_SET_FILE = Path(__file__).resolve().parent / "golden_set.json"


def _normalize_sql(sql: str) -> str:
    """Loose equality for exact-match scoring. It marks correct SQL that is written
    differently as a miss; right_rows is the measure to read."""
    return re.sub(r"\s+", " ", sql.strip().rstrip(";")).strip().lower()


def _summary(per_case: list[dict]) -> dict:
    by_category: dict[str, list[dict]] = defaultdict(list)
    for r in per_case:
        by_category[r["category"]].append(r)
    by_category["overall"] = per_case
    return {
        cat: {
            "n": len(rows),
            "right_rows_pct": round(100 * sum(r["right_rows"] for r in rows) / len(rows), 1),
            "exact_match_pct": round(100 * sum(r["exact_match"] for r in rows) / len(rows), 1),
            "execution_success_pct": round(100 * sum(r["exec_success"] for r in rows) / len(rows), 1),
        }
        for cat, rows in by_category.items()
    }


def _score_rows(case: dict, db_path: str) -> dict:
    right, reason = compare(case["sql"], case["expected_sql"], db_path) if case["sql"] else (False, "no SQL")
    return {**case, "right_rows": right, "rows_detail": reason}


def rescore(results: dict, db_path: str) -> dict:
    """Score the SQL of an earlier run again, without a model."""
    per_case = [_score_rows(case, db_path) for case in results["per_case"]]
    return {"summary": _summary(per_case), "per_case": per_case}


def run_benchmark(db_path: str, db_name: str, golden_set_file: Path = GOLDEN_SET_FILE) -> dict:
    # Imported here because they load Chroma, which rescoring does not need.
    from querypilot_v2.core.agent import ask
    from querypilot_v2.core.llm import has_llm_backend

    if not has_llm_backend():
        raise RuntimeError(
            "No LLM backend available (set ANTHROPIC_API_KEY or run a local Ollama daemon)."
        )

    cases = json.loads(golden_set_file.read_text(encoding="utf-8"))
    per_case = []
    for case in cases:
        t0 = time.perf_counter()
        result = ask(case["question"], db_path, db_name)
        latency = time.perf_counter() - t0
        exact_match = bool(result.sql) and _normalize_sql(result.sql) == _normalize_sql(case["expected_sql"])
        per_case.append(_score_rows({
            "question": case["question"],
            "category": case["category"],
            "sql": result.sql,
            "expected_sql": case["expected_sql"],
            "exec_success": not bool(result.error),
            "exact_match": exact_match,
            "latency_s": round(latency, 3),
        }, db_path))

    return {"summary": _summary(per_case), "per_case": per_case}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="data/fintech.db")
    parser.add_argument("--db-name", default="fintech")
    parser.add_argument("--out", type=Path, help="also write summary + per-case results as JSON here")
    parser.add_argument("--rescore", type=Path, help="score an earlier --out file again, without a model")
    args = parser.parse_args()
    if args.rescore:
        out = rescore(json.loads(args.rescore.read_text(encoding="utf-8")), args.db)
    else:
        out = run_benchmark(args.db, args.db_name)
    print(json.dumps(out["summary"], indent=2))
    if args.out:
        args.out.write_text(json.dumps(out, indent=2), encoding="utf-8")
