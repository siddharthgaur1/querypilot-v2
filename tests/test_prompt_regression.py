"""Self-check for the prompt-regression suite. Run: PYTHONPATH=. python tests/test_prompt_regression.py"""
import re
import sys

sys.path.insert(0, "eval")
from prompt_regression import CASES, DB_PATH, SQL_ONLY, build_suite, load_prompt  # noqa: E402

from querypilot_v2.core.db import execute  # noqa: E402

AGENT = "querypilot_v2/core/agent.py"


def passes(sql, patterns):
    return all(re.search(p, sql, re.IGNORECASE) for p in [SQL_ONLY, *patterns])


def test_reference_sql_runs_and_passes():
    for case_id, _, patterns, sql in CASES:
        assert execute(sql, DB_PATH, 10, 5)[1], f"{case_id}: reference SQL returned no rows"
        assert passes(sql, patterns), f"{case_id}: reference SQL fails its own checks"
        assert passes(f"```sql\n{sql}\n```", patterns)


def test_bad_answers_fail():
    for case_id, _, patterns, sql in CASES:
        assert not passes(f"Here is the query you asked for: {sql}", patterns), case_id
        assert not passes("SELECT * FROM accounts", patterns), case_id


def test_suite_uses_the_real_prompt():
    system, build_prompt = load_prompt(AGENT)
    assert "SQLite" in system
    for test, (_, question, _, _) in zip(build_suite(build_prompt)["tests"], CASES, strict=True):
        assert question in test["input"] and "CREATE TABLE merchants" in test["input"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok  {name}")
