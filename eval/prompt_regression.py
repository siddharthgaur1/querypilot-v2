"""Prepare the inputs for llm-regressor: does a changed prompt still produce right answers?

    python eval/prompt_regression.py BASE_AGENT_PY PR_AGENT_PY OUT_DIR [QUESTIONS_JSON]

Writes baseline.txt and candidate.txt (the system prompt from each version of
core/agent.py) and suite.yaml, with the golden questions by default.
.github/workflows/prompt-regression.yml runs both prompts on one model. Each answer
is run on the demo database by eval/row_match.py, and eval/prompt_gate.py compares
the two scores.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from row_match import DB_PATH, compare

from querypilot_v2.core.db import table_chunks

GOLDEN_SET = Path(__file__).resolve().parent / "golden_set.json"


def load_agent(agent_py: str) -> dict:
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
    return namespace


def build_suite(build_prompt, questions: Path = GOLDEN_SET) -> dict:
    """Every table is in the context, so a retrieval miss cannot look like a prompt regression."""
    chunks = table_chunks(DB_PATH)
    tests = []
    for n, case in enumerate(json.loads(Path(questions).read_text(encoding="utf-8")), 1):
        right, reason = compare(case["expected_sql"], case["expected_sql"])
        assert right, f"{case['question']}: {reason}"
        tests.append({
            "id": f"{n:02d} {case['question']}",
            "input": build_prompt(case["question"], chunks, [])[1]["content"],
            "expected": case["expected_sql"],
            "category": case["category"],
            "checks": [{"type": "command", "run": "python eval/row_match.py", "only_new_failures": True}],
        })
    return {"tests": tests}


def main(base_agent: str, pr_agent: str, out_dir: str, questions: str | Path = GOLDEN_SET) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    agent = load_agent(pr_agent)
    (out / "baseline.txt").write_text(load_agent(base_agent)["SYSTEM_PROMPT"], encoding="utf-8")
    (out / "candidate.txt").write_text(agent["SYSTEM_PROMPT"], encoding="utf-8")
    # JSON is valid YAML, which saves a dependency.
    suite = build_suite(agent["_build_prompt"], Path(questions))
    (out / "suite.yaml").write_text(json.dumps(suite, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
