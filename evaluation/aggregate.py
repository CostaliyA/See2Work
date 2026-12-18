"""Pool task results into RPR, TSR and judge agreement for one model and harness."""

import argparse
import json
from pathlib import Path

from pipeline import PROTOCOL


def aggregate(summaries):
    if not summaries or any(row.get("protocol") != PROTOCOL for row in summaries):
        raise ValueError(f"Expected {PROTOCOL} task summaries for one model and harness")
    if len({row["task_id"] for row in summaries}) != len(summaries):
        raise ValueError("Duplicate task results")
    for row in summaries:
        k, passed = row["K"], row["passed_criteria"]
        if type(k) is not int or k < 1:
            raise ValueError(f"{row['task_id']}: expected a positive criterion count")
        if passed is not None and (type(passed) is not int or not 0 <= passed <= k):
            raise ValueError(f"{row['task_id']}: invalid count of passed criteria")
    total = sum(row["K"] for row in summaries)
    complete = [row for row in summaries if row["passed_criteria"] is not None]
    result = {
        "tasks": len(summaries),
        "complete_tasks": len(complete),
        "criteria": total,
        "rpr_percent": None,
        "tsr_percent": None,
    }
    if len(complete) == len(summaries):
        result["rpr_percent"] = 100 * sum(row["passed_criteria"] for row in complete) / total
        result["tsr_percent"] = (
            100 * sum(row["passed_criteria"] == row["K"] for row in complete) / len(complete)
        )
    return result


def judge_agreement(runs):
    """Sol/Haiku agreement on resolved dual-judge decisions before adjudication."""
    decisions = agreed = 0
    for run in runs:
        for result in run.get("results", {}).values():
            votes = result.get("judge_votes", {})
            pair = [votes.get(role, {}) for role in ("sol", "haiku")]
            if all(vote.get("status") == "resolved" for vote in pair):
                decisions += 1
                agreed += pair[0]["verdict"] == pair[1]["verdict"]
    return {
        "decisions": decisions,
        "agreed": agreed,
        "agreement_percent": 100 * agreed / decisions if decisions else None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pool task results for one model and harness.")
    parser.add_argument(
        "results", type=Path, nargs="+", help="result.json files written by evaluate.py"
    )
    args = parser.parse_args(argv)
    runs = [json.loads(path.read_text(encoding="utf-8")) for path in args.results]
    metrics = aggregate([run["summary"] for run in runs])
    metrics["judge_agreement"] = judge_agreement(runs)
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
