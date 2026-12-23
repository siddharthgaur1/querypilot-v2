"""Decide whether a prompt change passes: python eval/prompt_gate.py SUITE_YAML REPORT_JSON

Compares how many questions each prompt got right. Even at temperature 0 the model
changes an answer now and then, so one question fewer is allowed and two fail.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from row_match import compare, extract_sql

MARGIN = 1


def gate(suite: dict, report: dict) -> tuple[bool, str]:
    responses = {r["test_id"]: r for r in report["regressions"]}
    scores = {"baseline_response": 0, "candidate_response": 0}
    changed = []
    for test in suite["tests"]:
        right = {
            side: compare(extract_sql(responses[test["id"]][side]), test["expected"])[0] for side in scores
        }
        for side in scores:
            scores[side] += right[side]
        if right["baseline_response"] != right["candidate_response"]:
            changed.append(f"- {'fixed' if right['candidate_response'] else 'broken'}: {test['id']}")
    old, new = scores.values()
    passed = new >= old - MARGIN
    lines = [
        f"### {'✅' if passed else '❌'} Questions answered with the right rows",
        "",
        f"Old prompt {old} of {len(suite['tests'])}, new prompt {new} of {len(suite['tests'])}.",
        "",
        *(changed or ["No question changed."]),
    ]
    return passed, "\n".join(lines)


if __name__ == "__main__":
    ok, text = gate(*(json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:3]))
    print(text)
    raise SystemExit(0 if ok else 1)
