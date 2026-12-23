"""Self-check for the prompt-regression suite. Run: PYTHONPATH=. python tests/test_prompt_regression.py"""
import json
import re
import sys
import tempfile

sys.path.insert(0, "eval")
from prompt_regression import CASES, DB_PATH, SQL_ONLY, answers, build_suite, load_agent, score  # noqa: E402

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
    agent = load_agent(AGENT)
    assert "SQLite" in agent["SYSTEM_PROMPT"]
    for test, (_, question, _, _) in zip(build_suite(agent["_build_prompt"])["tests"], CASES, strict=True):
        assert question in test["input"] and "CREATE TABLE merchants" in test["input"]


def test_answers_compares_rows():
    reference = {case_id: sql for case_id, _, _, sql in CASES}
    # Both came from llama3.2 in the first CI run and passed every text check.
    assert not answers("SELECT DISTINCT T1.name FROM merchants AS T1 INNER JOIN cities AS T2 "
                       "ON T1.city = T2.city WHERE T2.city = 'Mumbai'", reference["merchants_in_city"])
    assert not answers("WITH transactions AS (SELECT t.amount, m.name FROM transactions t JOIN merchants m "
                       "ON t.merchant_id = m.merchant_id) SELECT * FROM transactions",
                       reference["amount_with_merchant"])
    # Another column order, an extra column and another row order are still right.
    assert answers("SELECT SUM(amount) AS s, COUNT(*) AS n, payment_method FROM transactions "
                   "GROUP BY payment_method ORDER BY s DESC", reference["total_by_method"])
    assert not answers("SELECT payment_method, COUNT(*) FROM transactions GROUP BY payment_method",
                       reference["total_by_method"])
    assert not answers("I cannot help with that", reference["total_by_method"])


def test_score_fails_only_on_a_new_mistake():
    def run(old, new):
        regressions = [{"test_id": case_id, "baseline_response": sql, "candidate_response": sql}
                       for case_id, _, _, sql in CASES]
        regressions[0].update(baseline_response=old, candidate_response=new)
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump({"regressions": regressions}, f)
            f.flush()
            return score(AGENT, f.name)

    right, wrong = "```sql\nSELECT COUNT(*) FROM customers\n```", "SELECT 1"
    assert run(right, right) == 0
    assert run(wrong, wrong) == 0
    assert run(wrong, right) == 0
    assert run(right, wrong) == 1


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok  {name}")
