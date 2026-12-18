"""Three-stage orchestration of the See2Work scoring protocol.

Validation, observation and judge callbacks are passed in. This module calls no model and never
modifies a submission.
"""

from collections import Counter

PROTOCOL = "see2work"
# Rubrics may declare their format as "three-stage-v7-independent"; it is scored the same way.
RUBRIC_VERSIONS = {PROTOCOL, "three-stage-v7-independent"}
AUDIO_CAPABILITIES = {
    "native_audio_input",
    "non_speech_audio_perception",
    "timestamped_evidence",
}
CHECK_KINDS = {"exists", "open", "render", "parameters"}
PAIRED_FIELDS = (
    "positive_requirement",
    "negative_failure_modes",
    "positive_view",
    "negative_view",
    "parameter_checks",
)


def validate_report(report):
    if not isinstance(report, dict):
        raise TypeError("validation report must be an object")
    if report.get("status") not in ("pass", "fail", "blocked"):
        raise ValueError("validation status must be pass/fail/blocked")
    if not report.get("reason"):
        raise ValueError("validation reason required")
    if report["status"] == "fail" and report.get("cause") != "submission":
        raise ValueError("only proven submission failures may trigger zero")
    if report["status"] in ("pass", "fail") and (
        not report.get("evidence") or not report.get("artifact_sha256")
    ):
        # Missing-file failures cannot have a file hash; adapters use the MISSING sentinel.
        raise ValueError("validation requires evidence and artifact_sha256 (or MISSING)")


def gate(design, reports):
    expected = {c["id"] for c in design["stage1_checks"] if c["required"]}
    if set(reports) - expected:
        raise ValueError("unknown validation check")
    for r in reports.values():
        validate_report(r)
    failed = [k for k, r in reports.items() if r["status"] == "fail"]
    if failed:
        return {"status": "fail", "task_score": 0.0, "failed_checks": failed}
    if any(r["status"] == "blocked" for r in reports.values()):
        return {"status": "blocked", "task_score": None}
    if expected - set(reports):
        return {"status": "pending", "task_score": None}
    return {"status": "pass", "task_score": None}


def _check_scope(design, checks, criteria):
    artifacts = set(design["artifacts"])
    excluded = {x["path"] for x in design.get("excluded_artifacts", [])}
    if excluded & artifacts:
        raise ValueError("excluded project ZIP in gate")
    if not checks or not criteria:
        raise ValueError("empty design")
    if len({c["id"] for c in checks}) != len(checks):
        raise ValueError("duplicate checks")
    if len({c["id"] for c in criteria}) != len(criteria):
        raise ValueError("duplicate criteria")
    if any(c["kind"] not in CHECK_KINDS for c in checks):
        raise ValueError("unknown validation check kind")
    if any(c["artifact"] not in artifacts for c in checks):
        raise ValueError("gate targets an excluded artifact")
    actual = {(c["artifact"], c["kind"]) for c in checks if c["required"]}
    if not {(a, k) for a in artifacts for k in ("open", "render")} <= actual:
        raise ValueError("every required artifact needs open and render/play")
    if not {(a, "exists") for a in artifacts} <= actual:
        raise ValueError("explicit existence checks required")
    for c in criteria:
        targets = c["target_artifacts"]
        if excluded & set(targets + c.get("comparison_artifacts", [])):
            raise ValueError("excluded ZIP dependency")
        if not targets or set(targets) - artifacts:
            raise ValueError("a scored artifact must be covered by validation")
        if c["stage"] == 2 and len(targets) != 1:
            raise ValueError("non-agentic criterion must have exactly one artifact owner")


def _check_polarity(criteria):
    negative_sources, positive_sources, error_keys = set(), set(), set()
    for c in criteria:
        polarity = c.get("polarity")
        if c["stage"] == 3:
            if polarity != "functional":
                raise ValueError("stage3 polarity must be functional")
            if "parameter_checks" in c:
                raise ValueError("delivery parameters belong to stage1 validation")
            continue
        if any(k in c for k in PAIRED_FIELDS):
            raise ValueError("paired or mechanical criterion in stage2")
        if polarity not in ("positive", "negative"):
            raise ValueError("explicit independent polarity required")
        if not c.get("statement"):
            raise ValueError("independent statement required")
        origin = c.get("criterion_origin", {})
        if polarity == "positive":
            positive_sources.update(origin.get("retained_sources", []))
            continue
        if not c.get("error_trigger") or not c.get("allowed_case"):
            raise ValueError("concrete error and boundary required")
        key = c.get("error_key")
        if not key or key in error_keys:
            raise ValueError("duplicate error family")
        error_keys.add(key)
        negative_sources.update(origin.get("retired_sources", []))
    if positive_sources & negative_sources:
        raise ValueError("same source requirement scored positive and negative")
    if not any(c.get("polarity") == "positive" for c in criteria):
        raise ValueError("positive achievements required")


def check_design(design):
    """Validate a rubric and return its observation nodes keyed by ID."""
    checks, criteria = design["stage1_checks"], design["criteria"]
    _check_scope(design, checks, criteria)
    _check_polarity(criteria)
    observations = {o["id"]: o for o in design["observation_nodes"]}
    if len(observations) != len(design["observation_nodes"]):
        raise ValueError("duplicate observation nodes")
    for c in criteria:
        if c["stage"] not in (2, 3):
            raise ValueError("invalid stage")
        if not set(c["requires"]) <= observations.keys():
            raise ValueError("unknown observation")
        if c["stage"] == 3:
            if "agentic" not in c["routes"] or not c.get("task_requirement_quote"):
                raise ValueError("stage3 must be authorized by task requirement")
        elif "agentic" in c["routes"]:
            raise ValueError("stage2 cannot perform agentic operations")
        if c.get("dimension") == "audio" and "audio_specialist" not in c["routes"]:
            raise ValueError("perceptual audio must use dedicated audio judge")
        require_video_change = c.get("require_verified_video_change", False)
        if type(require_video_change) is not bool:
            raise ValueError("require_verified_video_change must be boolean")
        if require_video_change and (
            c["stage"] != 2 or not c["target_artifacts"][0].lower().endswith((".mp4", ".mov", ".m4v"))
        ):
            raise ValueError("verified video change requires a designated stage-2 video")
        if any(observations[n]["stage"] != c["stage"] for n in c["requires"]):
            raise ValueError("observation stage does not match criterion")
    return observations


def blocked(reason):
    return {"status": "blocked", "reason": reason}


def validate_verdict(result, criterion=None):
    if not isinstance(result, dict):
        raise TypeError("judge verdict must be an object")
    if result.get("status") == "blocked":
        if "verdict" in result or not result.get("reason"):
            raise ValueError("blocked needs reason, no verdict")
        return
    if result.get("status") != "resolved":
        raise ValueError("invalid judge result")
    if (
        result.get("verdict") not in ("met", "unmet")
        or not result.get("reason")
        or not result.get("evidence")
    ):
        raise ValueError("binary verdict needs reason and evidence")
    evidence = result["evidence"]
    if not isinstance(evidence, list) or not all(
        isinstance(item, dict) and item.get("artifact") and item.get("locator") for item in evidence
    ):
        raise ValueError("verdict requires evidence with an artifact and locator")
    if criterion and not any(
        item["artifact"] in criterion["target_artifacts"] for item in evidence
    ):
        raise ValueError("verdict requires located evidence on a designated artifact")
    if criterion and criterion.get("polarity") == "negative" and result["verdict"] == "met":
        scope = result.get("checked_scope", {})
        if (
            not isinstance(scope, dict)
            or scope.get("complete") is not True
            or not scope.get("locator")
            or scope.get("artifact") not in criterion["target_artifacts"]
        ):
            raise ValueError(
                "confirming error absence requires complete, located scope on the scored artifact"
            )


def summarize(design, g, results):
    by_id = {c["id"]: c for c in design["criteria"]}
    if set(results) - set(by_id):
        raise ValueError("unknown criterion result")
    for cid, r in results.items():
        if r.get("status") != "skipped_task_gate":
            validate_verdict(r, by_id[cid])
    counts = Counter(r.get("status") for r in results.values())
    k = len(by_id)
    resolved = counts["resolved"]
    complete = design.get("rubric_complete", False)
    passed, basis = None, "not_final"
    if complete and g["status"] == "fail":
        passed, basis = 0, "task_gate_failure"
    elif complete and g["status"] == "pass" and resolved == k:
        passed = sum(r["verdict"] == "met" for r in results.values())
        basis = "equal_binary_criteria"
    return {
        "task_id": design["task_id"],
        "protocol": PROTOCOL,
        "gate": g,
        "K": k,
        "resolved": resolved,
        "blocked": counts["blocked"],
        "skipped": counts["skipped_task_gate"],
        "pending": k - len(results),
        "semantic_coverage": resolved / k,
        "rubric_complete": complete,
        "positive_count": sum(c.get("polarity") == "positive" for c in by_id.values()),
        "negative_count": sum(c.get("polarity") == "negative" for c in by_id.values()),
        "functional_count": sum(c.get("stage") == 3 for c in by_id.values()),
        "passed_criteria": passed,
        "task_score": passed / k if passed is not None else None,
        "all_pass": passed == k if passed is not None else None,
        "score_basis": basis,
    }


def call_adapter(operation, callback, *args):
    try:
        return callback(*args)
    except Exception as exc:  # noqa: BLE001 - adapter errors block the criterion
        return blocked(f"{operation} tool exception: {type(exc).__name__}: {exc}")


def _observe(c, nodes, observe, cache):
    """Collect the stage-2 observations a criterion requires, or return a blocking reason."""
    payload = {}
    for nid in c["requires"]:
        if nid not in cache:
            cache[nid] = call_adapter("observation", observe, nodes[nid])
        ev = cache[nid]
        if isinstance(ev, dict) and ev.get("status") == "blocked":
            return None, ev.get("reason") or "observation missing"
        if not isinstance(ev, dict) or ev.get("status") != "ready" or not ev.get("payload"):
            return None, "observation must contain actual evidence"
        payload[nid] = ev["payload"]
    return payload, None


def run(design, validate, observe, verify, bindings=None):
    """Run stage 1, then stage-2 content and stage-3 functional criteria.

    validate(check) returns a validation report; observe(node) returns
    {"status": "ready", "payload": ...}; verify(criterion, observations, selected_bindings)
    returns a verdict. Functional criteria receive no precomputed observations: their
    judges inspect a private submission copy. The evaluator cannot verify which model a
    callback uses; deployments are responsible for their bindings.
    """
    nodes = check_design(design)
    bindings = bindings or {}
    reports, results, trace = {}, {}, []
    checks = [check for check in design["stage1_checks"] if check["required"]]
    # Parameter checks may reuse native renders, so they run last.
    for check in sorted(checks, key=lambda check: check["kind"] == "parameters"):
        trace.append({"stage": 1, "check": check["id"]})
        r = call_adapter("validation", validate, check)
        try:
            validate_report(r)
        except (TypeError, ValueError) as exc:
            r = blocked(f"invalid validation report: {exc}")
        reports[check["id"]] = r
        if r["status"] == "fail":
            break
    g = gate(design, reports)
    if g["status"] != "pass":
        for c in design["criteria"]:
            results[c["id"]] = {
                "status": "skipped_task_gate",
                "reason": "stage1 " + g["status"],
                "model_called": False,
            }
    else:
        cache = {}
        for stage in (2, 3):
            for c in (x for x in design["criteria"] if x["stage"] == stage):
                trace.append({"stage": stage, "criterion": c["id"]})
                selected = {route: bindings.get(route) for route in c["routes"]}
                if stage == 2 and "audio_specialist" in c["routes"]:
                    binding = selected["audio_specialist"]
                    if (
                        not binding
                        or not binding.get("model")
                        or not AUDIO_CAPABILITIES <= set(binding.get("capabilities", []))
                    ):
                        results[c["id"]] = blocked(
                            "dedicated audio judge binding/capabilities unavailable; "
                            "no text fallback"
                        )
                        continue
                payload, failure = ({}, None) if stage == 3 else _observe(c, nodes, observe, cache)
                if failure:
                    results[c["id"]] = blocked(failure)
                    continue
                verdict = call_adapter("verification", verify, c, payload, selected)
                try:
                    validate_verdict(verdict, c)
                except (TypeError, ValueError) as e:
                    verdict = blocked("invalid judge evidence/schema: " + str(e))
                results[c["id"]] = verdict
    return {
        "summary": summarize(design, g, results),
        "validation": reports,
        "results": results,
        "trace": trace,
    }
