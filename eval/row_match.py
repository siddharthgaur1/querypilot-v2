"""Does a generated query return the same rows as a correct one?

Row order, column names, column order and extra columns are ignored, because the
questions do not fix them. A missing column, a missing row or an extra row is wrong.

As a script it is a `command` check for llm-regressor: the model's answer on standard
input, the correct query in LLM_REGRESSOR_EXPECTED. Exit 0 = right, 1 = wrong,
2 = the check itself is broken.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from collections import Counter

from querypilot_v2.core.db import execute

DB_PATH = "data/fintech.db"


def _rows(sql: str, db_path: str) -> list[tuple]:
    found = execute(sql, db_path, 1_000_000, 10)[1]
    return [tuple(round(v, 6) if isinstance(v, float) else v for v in row) for row in found]


def compare(sql: str, reference: str, db_path: str = DB_PATH) -> tuple[bool, str]:
    """(right, reason). An error in the reference query is raised, not scored."""
    expected = _rows(reference, db_path)
    try:
        actual = _rows(sql, db_path)
    except (sqlite3.Error, sqlite3.Warning) as e:
        return False, f"SQL error: {e}"
    if len(actual) != len(expected):
        return False, f"{len(actual)} rows, expected {len(expected)}"
    if not expected:
        return True, "no rows, as expected"

    # For each expected column, the columns that hold the same values. Usually one, so
    # the search below for a combination that also matches row by row is short.
    wanted = Counter(expected)
    columns = [Counter(column) for column in zip(*actual)]
    options = [
        [i for i, have in enumerate(columns) if have == Counter(column)] for column in zip(*expected)
    ]

    def search(chosen: tuple[int, ...]) -> bool:
        if len(chosen) == len(options):
            return Counter(tuple(row[i] for i in chosen) for row in actual) == wanted
        return any(search((*chosen, i)) for i in options[len(chosen)] if i not in chosen)

    return (True, "right rows") if search(()) else (False, "right number of rows, wrong values")


def extract_sql(answer: str) -> str:
    """Same rule as agent._extract_sql, which cannot be imported without Chroma."""
    fence = re.search(r"```(?:sql)?\s*(.+?)(?:```|\Z)", answer, re.DOTALL | re.IGNORECASE)
    return fence.group(1).strip() if fence else answer.strip()


if __name__ == "__main__":
    try:
        right, reason = compare(extract_sql(sys.stdin.read()), os.environ["LLM_REGRESSOR_EXPECTED"])
    except Exception as e:  # noqa: BLE001 - whatever it is, it is not the model's fault
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        raise SystemExit(2) from e
    print(reason)
    raise SystemExit(0 if right else 1)
