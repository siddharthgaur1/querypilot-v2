"""Prepare the inputs for llm-regressor: does a changed prompt still produce the right SQL?

    python eval/prompt_regression.py BASE_AGENT_PY PR_AGENT_PY OUT_DIR

Writes baseline.txt and candidate.txt (the system prompt from each version of
core/agent.py) and suite.yaml. .github/workflows/prompt-regression.yml runs both
prompts on the same model and fails if the new one breaks a check.

The checks read the SQL text and do not run it, so they catch lost structure (prose
instead of SQL, a wrong table, a missing GROUP BY), not every wrong answer.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from querypilot_v2.core.db import table_chunks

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


def load_prompt(agent_py: str):
    """SYSTEM_PROMPT and _build_prompt from one version of agent.py.

    Read from source, because importing agent.py would pull in Chroma and the
    embedding model, and the base branch's copy is not importable at all.
    """
    wanted = [
        node for node in ast.parse(Path(agent_py).read_text(encoding="utf-8")).body
        if (isinstance(node, ast.FunctionDef) and node.name == "_build_prompt")
        or (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SYSTEM_PROMPT")
    ]
    namespace: dict = {}
    exec(compile(ast.Module(wanted, []), agent_py, "exec"), namespace)  # noqa: S102 - our own source
    return namespace["SYSTEM_PROMPT"], namespace["_build_prompt"]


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


def main(base_agent: str, pr_agent: str, out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "baseline.txt").write_text(load_prompt(base_agent)[0], encoding="utf-8")
    prompt, build_prompt = load_prompt(pr_agent)
    (out / "candidate.txt").write_text(prompt, encoding="utf-8")
    # JSON is valid YAML, which saves a dependency.
    (out / "suite.yaml").write_text(json.dumps(build_suite(build_prompt), indent=2), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:4])
