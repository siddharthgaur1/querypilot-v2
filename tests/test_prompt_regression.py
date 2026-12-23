"""Self-check for the row matcher and the prompt-regression suite, no model needed.
Run: PYTHONPATH=. python tests/test_prompt_regression.py"""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "eval")
from prompt_gate import gate  # noqa: E402
from prompt_regression import GOLDEN_SET, build_suite, load_agent  # noqa: E402
from row_match import compare, extract_sql  # noqa: E402

BY_METHOD = "SELECT payment_method, SUM(amount) AS total FROM transactions GROUP BY payment_method"


def right(sql, reference=BY_METHOD):
    return compare(sql, reference)[0]


def test_what_the_question_leaves_open_is_ignored():
    assert right("SELECT SUM(amount) AS s, COUNT(*) AS n, payment_method FROM transactions "
                 "GROUP BY payment_method ORDER BY s DESC")


def test_wrong_rows_are_wrong():
    assert not right("SELECT payment_method, COUNT(*) FROM transactions GROUP BY payment_method")
    assert not right("SELECT payment_method FROM transactions GROUP BY payment_method")
    assert not right(BY_METHOD + " LIMIT 2")
    assert not right("I cannot help with that")
    # Same values in every column, but paired with the wrong rows.
    pairs = "SELECT {} AS a, {} AS b UNION ALL SELECT {}, {}"
    assert not right(pairs.format(1, 10, 2, 20), pairs.format(1, 20, 2, 10))
    # Two columns that hold the same values need two columns in the answer.
    assert not right("SELECT 1 AS a", "SELECT 1 AS a, 1 AS b")


def test_answers_a_real_model_gave():
    """llama3.2 wrote both in the first CI run, and checks on the SQL text passed them."""
    assert not right("SELECT DISTINCT T1.name FROM merchants AS T1 INNER JOIN cities AS T2 "
                     "ON T1.city = T2.city WHERE T2.city = 'Mumbai'",
                     "SELECT name FROM merchants WHERE city = 'Mumbai'")
    joined = "SELECT t.amount, m.name FROM transactions t JOIN merchants m ON t.merchant_id = m.merchant_id"
    assert not right(f"WITH transactions AS ({joined}) SELECT * FROM transactions", joined)


def test_extract_sql_matches_the_app():
    """row_match has its own copy, because importing the app needs Chroma."""
    source = Path("querypilot_v2/core/agent.py").read_text(encoding="utf-8")
    tree = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "_extract_sql"]
    app = {"re": re}
    exec(compile(ast.Module(tree, []), "agent.py", "exec"), app)  # noqa: S102 - our own source
    for answer in ("SELECT 1", "```sql\nSELECT 1\n```", "```\nSELECT 1\n```", "```sql\nSELECT 1",
                   "Sure:\n```sql\nSELECT 1\n```"):
        assert app["_extract_sql"](answer) == extract_sql(answer) == "SELECT 1"


def test_command_exit_codes():
    def run(answer, expected):
        return subprocess.run([sys.executable, "eval/row_match.py"], input=answer, text=True, capture_output=True,
                              env={**os.environ, "PYTHONPATH": ".", "LLM_REGRESSOR_EXPECTED": expected}).returncode

    assert run(f"```sql\n{BY_METHOD}\n```", BY_METHOD) == 0
    assert run("SELECT 1", BY_METHOD) == 1
    assert run(BY_METHOD, "SELECT nothing FROM nowhere") == 2


def test_suite_uses_the_real_prompt():
    agent = load_agent("querypilot_v2/core/agent.py")
    assert "SQLite" in agent["SYSTEM_PROMPT"]
    golden = json.loads(GOLDEN_SET.read_text(encoding="utf-8"))
    tests = build_suite(agent["_build_prompt"])["tests"]
    assert len({t["id"] for t in tests}) == len(golden)
    for test, case in zip(tests, golden, strict=True):
        assert case["question"] in test["input"] and "CREATE TABLE merchants" in test["input"]


def test_gate_allows_noise_but_not_a_worse_prompt():
    suite = {"tests": [{"id": str(n), "expected": "SELECT 1"} for n in range(5)]}

    def run(old_wrong, new_wrong):
        return gate(suite, {"regressions": [
            {"test_id": str(n), "baseline_response": f"SELECT {1 + (n < old_wrong)}",
             "candidate_response": f"SELECT {1 + (n < new_wrong)}"} for n in range(5)]})

    assert run(0, 0)[0] and "No question changed" in run(0, 0)[1]
    assert run(0, 1)[0] and "broken: 0" in run(0, 1)[1]
    assert not run(0, 2)[0]
    assert run(3, 0)[0] and "Old prompt 2 of 5, new prompt 5 of 5" in run(3, 0)[1]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok  {name}")
