"""Shared rubric fixtures for the scoring protocol."""

from pipeline import PROTOCOL

PASS = {
    "status": "pass",
    "reason": "opened and rendered",
    "artifact_sha256": "fixture",
    "evidence": ["p1"],
}
CRITERIA = [
    ("P1", "positive", 2),
    ("P2", "positive", 2),
    ("D1", "negative", 2),
    ("D2", "negative", 2),
    ("A1", "functional", 3),
]


def design():
    criteria = []
    for cid, polarity, stage in CRITERIA:
        c = {
            "id": cid,
            "polarity": polarity,
            "stage": stage,
            "statement": cid,
            "target_artifacts": ["a.pdf"],
            "requires": ["evidence:" + cid],
            "routes": ["text"],
            "reference_ids": [],
        }
        if polarity == "positive":
            c["criterion_origin"] = {"retained_sources": [cid]}
        elif polarity == "negative":
            c.update(
                error_key=cid,
                error_trigger="Concrete error " + cid,
                allowed_case="Permitted alternative",
                criterion_origin={"retired_sources": [cid]},
            )
        else:
            c.update(routes=["agentic"], task_requirement_quote="Reset the prototype.")
        criteria.append(c)
    return {
        "task_id": "fixture",
        "protocol_version": PROTOCOL,
        "rubric_complete": True,
        "artifacts": ["a.pdf"],
        "excluded_artifacts": [],
        "reference_cards": {},
        "criteria": criteria,
        "stage1_checks": [
            {"id": kind, "kind": kind, "artifact": "a.pdf", "required": True}
            for kind in ("exists", "open", "render")
        ],
        "observation_nodes": [{"id": "evidence:" + c["id"], "stage": c["stage"]} for c in criteria],
    }


def verdict(value="met", negative=False):
    result = {
        "status": "resolved",
        "verdict": value,
        "reason": "Located observation",
        "evidence": [{"artifact": "a.pdf", "locator": "p1", "observation": "actual result"}],
    }
    if negative and value == "met":
        result["checked_scope"] = {
            "artifact": "a.pdf",
            "locator": "all relevant pages",
            "complete": True,
        }
    return result


def results(value="met"):
    return {c["id"]: verdict(value, c["polarity"] == "negative") for c in design()["criteria"]}
