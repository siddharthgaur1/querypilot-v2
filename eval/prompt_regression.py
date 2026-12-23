"""Prepare the inputs for llm-regressor: does a changed prompt still produce the right SQL?

    python eval/prompt_regression.py prepare BASE_AGENT_PY PR_AGENT_PY OUT_DIR
    python eval/prompt_regression.py score PR_AGENT_PY REPORT_JSON

`prepare` writes baseline.txt and candidate.txt (the system prompt from each version
of core/agent.py) and suite.yaml, which llm-regressor runs on one model. Its checks
read the SQL text only: SQL that joins a table which does not exist can pass them.
So `score` then runs both answers on the demo database, compares the rows with a
correct query's, and exits 1 if the old prompt got a question right and the new one
does not.
"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
import sys
from collections import Counter
from itertools import permutations
from pathlib import Path

from querypilot_v2.core.db import execute, table_chunks

DB_PATH = "data/fintech.db"

# (id, question, patterns the SQL must match, a correct query that proves the patterns are fair)
CASES = [
    ("count_customers", "How many customers are there?",
     [r"COUNT\s*\(", r"FROM\s+customers"],
     "SELECT COUNT(*) AS customer_count FROM customers"),
    ("failures_by_reason", "How many transactions failed for each failure reason?",
     [r"status\s*=\s*'failed'|failure_reason\s+IS\s+NOT\s+NULL", r"GROUP\s+BY\s+\S*failure_reason"],
     "SELECT failure_reason, COUNT(*) AS n FROM transactions WHERE status = 'failed' GROUP BY failure_reason"),
    ("total_by_method", "What is the total transaction amount by payment method?",
     [r"SUM\s*\(", r"GROUP\s+BY\s+\S*payment_method"],
     "SELECT payment_method, SUM(amount) AS total FROM transactions GROUP BY payment_method"),
    ("amount_with_merchant", "Show transaction amount and merchant name for each transaction",
     [r"JOIN", r"merchant_id\s*=\s*\S*merchant_id"],
     "SELECT t.amount, m.name FROM transactions t JOIN merchants m ON t.merchant_id = m.merchant_id"),
    ("merchants_in_city", "List merchant names in Mumbai",
     [r"FROM\s+merchants", r"city\s*=\s*'Mumbai'"],
     "SELECT name FROM merchants WHERE city = 'Mumbai'"),
    ("average_balance", "What is the average balance by account type?",
     [r"AVG\s*\(", r"GROUP\s+BY\s+\S*account_type"],
     "SELECT account_type, AVG(balance) AS avg_balance FROM accounts GROUP BY account_type"),
]
SQL_ONLY = r"\A\s*(```(sql)?\s*)?(SELECT|WITH)\b"  # agent._extract_sql removes a fence, so allow one


def load_agent(agent_py: str) -> dict:
    """SYSTEM_PROMPT, _build_prompt and _extract_sql from one version of agent.py.

    Read from source, because importing agent.py would pull in Chroma and the
    embedding model, and the base branch's copy is not importable at all.
    """
    wanted = [
        node for node in ast.parse(Path(agent_py).read_text(encoding="utf-8")).body
        if (isinstance(node, ast.FunctionDef) and node.name in ("_build_prompt", "_extract_sql"))
        or (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SYSTEM_PROMPT")
    ]
    namespace: dict = {"re": re}
    exec(compile(ast.Module(wanted, []), agent_py, "exec"), namespace)  # noqa: S102 - our own source
    return namespace


def build_suite(build_prompt) -> dict:
    """Every table is in the context, so a retrieval miss cannot look like a prompt regression."""
    chunks = table_chunks(DB_PATH)
    return {"tests": [
        {
            "id": case_id,
            "input": build_prompt(question, chunks, [])[1]["content"],
            "expected": sql,
            "category": "text_to_sql",
            "checks": [
                {"type": "regex_match", "pattern": p, "flags": "IGNORECASE"} for p in [SQL_ONLY, *patterns]
            ],
        }
        for case_id, question, patterns, sql in CASES
    ]}


def answers(sql: str, reference: str) -> bool:
    """Whether sql returns the reference's rows. Row order, column order and extra columns are ignored."""
    def rows(query):
        found = execute(query, DB_PATH, 100_000, 10)[1]
        return [tuple(round(v, 6) if isinstance(v, float) else v for v in row) for row in found]

    expected = rows(reference)
    try:
        actual = rows(sql)
    except (sqlite3.Error, sqlite3.Warning):
        return False
    if len(actual) != len(expected):
        return False
    return any(
        Counter(tuple(row[i] for i in columns) for row in actual) == Counter(expected)
        for columns in permutations(range(len(actual[0])), len(expected[0]))
    )


def score(pr_agent: str, report_json: str) -> int:
    extract = load_agent(pr_agent)["_extract_sql"]
    tests = {r["test_id"]: r for r in json.loads(Path(report_json).read_text(encoding="utf-8"))["regressions"]}
    broken = []
    print("### Do the answers return the right rows?\n\n| Question | Old prompt | New prompt |\n|---|---|---|")
    for case_id, question, _, reference in CASES:
        old, new = (
            answers(extract(tests[case_id][side]), reference)
            for side in ("baseline_response", "candidate_response")
        )
        print(f"| {question} | {'right' if old else 'wrong'} | {'right' if new else 'wrong'} |")
        if old and not new:
            broken.append(case_id)
    print(f"\nBroken by the new prompt: {', '.join(broken) or 'none'}")
    return 1 if broken else 0


def prepare(base_agent: str, pr_agent: str, out_dir: str) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "baseline.txt").write_text(load_agent(base_agent)["SYSTEM_PROMPT"], encoding="utf-8")
    agent = load_agent(pr_agent)
    (out / "candidate.txt").write_text(agent["SYSTEM_PROMPT"], encoding="utf-8")
    # JSON is valid YAML, which saves a dependency.
    (out / "suite.yaml").write_text(json.dumps(build_suite(agent["_build_prompt"]), indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit({"prepare": prepare, "score": score}[sys.argv[1]](*sys.argv[2:]))
