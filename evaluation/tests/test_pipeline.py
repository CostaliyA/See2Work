import base64
import hashlib
import unittest
from pathlib import Path

import evaluate
import pipeline
from tests.fixtures import PASS, design, results, verdict

GATE_PASS = {"status": "pass"}


def ready(_node):
    return {"status": "ready", "payload": ["actual pages"]}


class Scoring(unittest.TestCase):
    def test_all_met_scores_full(self):
        summary = pipeline.summarize(design(), GATE_PASS, results())
        self.assertEqual(summary["protocol"], pipeline.PROTOCOL)
        self.assertEqual((summary["K"], summary["passed_criteria"]), (5, 5))
        self.assertEqual(summary["task_score"], 1)
        self.assertTrue(summary["all_pass"])
        self.assertEqual(
            (summary["positive_count"], summary["negative_count"], summary["functional_count"]),
            (2, 2, 1),
        )

    def test_present_error_counts_as_one_unmet_criterion(self):
        outcomes = results()
        outcomes["D1"] = verdict("unmet", negative=True)
        summary = pipeline.summarize(design(), GATE_PASS, outcomes)
        self.assertEqual(summary["passed_criteria"], 4)
        self.assertAlmostEqual(summary["task_score"], 4 / 5)
        self.assertFalse(summary["all_pass"])

    def test_error_absence_cannot_replace_missing_achievements(self):
        outcomes = results()
        for cid in ("P1", "P2", "A1"):
            outcomes[cid] = verdict("unmet")
        self.assertAlmostEqual(
            pipeline.summarize(design(), GATE_PASS, outcomes)["task_score"], 2 / 5
        )

    def test_blocked_criterion_prevents_final_score(self):
        outcomes = results()
        outcomes["D1"] = pipeline.blocked("second page not inspected")
        summary = pipeline.summarize(design(), GATE_PASS, outcomes)
        self.assertIsNone(summary["task_score"])
        self.assertEqual(summary["blocked"], 1)

    def test_pending_criterion_prevents_final_score(self):
        outcomes = results()
        outcomes.pop("D2")
        summary = pipeline.summarize(design(), GATE_PASS, outcomes)
        self.assertIsNone(summary["task_score"])
        self.assertEqual(summary["pending"], 1)

    def test_incomplete_rubric_is_not_final(self):
        rubric = design()
        rubric["rubric_complete"] = False
        self.assertIsNone(pipeline.summarize(rubric, GATE_PASS, results())["task_score"])

    def test_unknown_criterion_result_is_rejected(self):
        outcomes = results()
        outcomes["X9"] = verdict()
        with self.assertRaisesRegex(ValueError, "unknown criterion"):
            pipeline.summarize(design(), GATE_PASS, outcomes)


class Verdicts(unittest.TestCase):
    def test_negative_met_needs_complete_scope_on_scored_artifact(self):
        criterion = design()["criteria"][2]
        scopes = [
            None,
            {"artifact": "a.pdf", "locator": "p1", "complete": False},
            {"artifact": "other.pdf", "locator": "all", "complete": True},
        ]
        for scope in scopes:
            reply = verdict("met")
            if scope is not None:
                reply["checked_scope"] = scope
            with self.assertRaisesRegex(ValueError, "complete, located scope"):
                pipeline.validate_verdict(reply, criterion)

    def test_verdict_must_be_met_or_unmet(self):
        with self.assertRaisesRegex(ValueError, "binary verdict"):
            pipeline.validate_verdict(verdict("Yes"))

    def test_evidence_needs_artifact_and_locator(self):
        reply = verdict()
        reply["evidence"] = ["page 1"]
        with self.assertRaisesRegex(ValueError, "artifact and locator"):
            pipeline.validate_verdict(reply)

    def test_context_artifact_cannot_be_the_only_evidence(self):
        criterion = design()["criteria"][0]
        reply = verdict()
        reply["evidence"][0]["artifact"] = "context.pdf"
        with self.assertRaisesRegex(ValueError, "designated artifact"):
            pipeline.validate_verdict(reply, criterion)
        reply["evidence"].extend(verdict()["evidence"])
        pipeline.validate_verdict(reply, criterion)

    def test_blocked_reply_cannot_carry_verdict(self):
        with self.assertRaisesRegex(ValueError, "no verdict"):
            pipeline.validate_verdict({"status": "blocked", "reason": "x", "verdict": "met"})


class Run(unittest.TestCase):
    def test_invalid_verdict_is_blocked_and_stage3_still_runs(self):
        calls, payloads = [], {}

        def verify(c, observations, _selected):
            calls.append(c["id"])
            payloads[c["id"]] = observations
            return verdict("met")

        run = pipeline.run(design(), lambda _: PASS, ready, verify)
        self.assertEqual(calls[-1], "A1")
        self.assertEqual(payloads["A1"], {})
        self.assertEqual(run["summary"]["blocked"], 2)
        self.assertIsNone(run["summary"]["task_score"])

    def test_only_stage2_nodes_are_observed(self):
        observed = []

        def observe(node):
            observed.append(node["stage"])
            return ready(node)

        pipeline.run(design(), lambda _: PASS, observe, lambda *_: verdict("unmet"))
        self.assertEqual(observed, [2, 2, 2, 2])

    def test_gate_failure_scores_zero_without_judges(self):
        calls = []
        failure = dict(PASS, status="fail", cause="submission")
        run = pipeline.run(design(), lambda _: failure, calls.append, lambda *x: calls.append(x))
        self.assertEqual(calls, [])
        self.assertEqual(run["summary"]["passed_criteria"], 0)
        self.assertEqual(run["summary"]["task_score"], 0)
        self.assertEqual(run["summary"]["skipped"], 5)

    def test_environment_block_is_not_zero(self):
        run = pipeline.run(
            design(),
            lambda _: pipeline.blocked("tool missing"),
            ready,
            lambda *_: verdict(),
        )
        self.assertEqual(run["summary"]["gate"]["status"], "blocked")
        self.assertIsNone(run["summary"]["task_score"])

    def test_adapter_exception_is_blocked_with_message(self):
        def verify(*_):
            raise RuntimeError("judge offline")

        run = pipeline.run(design(), lambda _: PASS, ready, verify)
        self.assertIn("RuntimeError: judge offline", run["results"]["P1"]["reason"])

    def test_audio_route_without_capable_binding_has_no_fallback(self):
        rubric = design()
        rubric["criteria"][0]["routes"] = ["audio_specialist"]
        called = []

        def verify(c, *_):
            called.append(c["id"])
            return verdict("unmet")

        bindings = {"audio_specialist": {"model": "audio", "capabilities": []}}
        run = pipeline.run(rubric, lambda _: PASS, ready, verify, bindings)
        self.assertNotIn("P1", called)
        self.assertEqual(run["results"]["P1"]["status"], "blocked")


class DesignChecks(unittest.TestCase):
    def assert_rejected(self, rubric, message):
        with self.assertRaisesRegex(ValueError, message):
            pipeline.check_design(rubric)

    def test_fixture_is_valid(self):
        self.assertEqual(len(pipeline.check_design(design())), 5)

    def test_shared_error_source_is_rejected(self):
        rubric = design()
        rubric["criteria"][0]["criterion_origin"]["retained_sources"] = ["D1"]
        self.assert_rejected(rubric, "same source requirement")

    def test_paired_schema_is_rejected(self):
        rubric = design()
        rubric["criteria"][0]["negative_failure_modes"] = ["inverse"]
        self.assert_rejected(rubric, "paired")

    def test_duplicate_error_family_is_rejected(self):
        rubric = design()
        rubric["criteria"][3]["error_key"] = "D1"
        self.assert_rejected(rubric, "duplicate error family")

    def test_missing_exists_check_is_rejected(self):
        rubric = design()
        rubric["stage1_checks"] = rubric["stage1_checks"][1:]
        self.assert_rejected(rubric, "existence")

    def test_every_artifact_needs_validation(self):
        rubric = design()
        rubric["artifacts"].append("b.pdf")
        self.assert_rejected(rubric, "open and render")

    def test_stage3_requires_task_quote(self):
        rubric = design()
        rubric["criteria"][4].pop("task_requirement_quote")
        self.assert_rejected(rubric, "authorized by task requirement")

    def test_stage3_rejects_parameter_checks(self):
        rubric = design()
        rubric["criteria"][4]["parameter_checks"] = [{"name": "width"}]
        self.assert_rejected(rubric, "stage1 validation")

    def test_stage2_cannot_be_agentic(self):
        rubric = design()
        rubric["criteria"][0]["routes"] = ["agentic"]
        self.assert_rejected(rubric, "agentic")

    def test_stage2_has_single_artifact_owner(self):
        rubric = design()
        rubric["artifacts"].append("b.mp4")
        rubric["stage1_checks"] += [
            {"id": "b-" + kind, "kind": kind, "artifact": "b.mp4", "required": True}
            for kind in ("exists", "open", "render")
        ]
        rubric["criteria"][0]["target_artifacts"] = ["a.pdf", "b.mp4"]
        self.assert_rejected(rubric, "exactly one")

    def test_excluded_project_zip_cannot_enter_gate(self):
        rubric = design()
        rubric["excluded_artifacts"] = [{"path": "a.pdf"}]
        self.assert_rejected(rubric, "excluded project ZIP")


class JudgeInput(unittest.TestCase):
    def test_job_carries_polarity_and_scope_boundaries(self):
        rubric = design()
        criterion = rubric["criteria"][0]
        criterion.update(
            assessment_scope="separate achievement",
            scope_exclusions=[{"error_id": "D1", "error_trigger": "independent error"}],
        )
        job = evaluate.judge_input("Original task", criterion, rubric, {"actual": "p1"}, Path("."))
        self.assertEqual(job["one_criterion"]["polarity"], "positive")
        self.assertEqual(job["one_criterion"]["scope_exclusions"], criterion["scope_exclusions"])
        self.assertNotIn("criteria", job)

    def test_audio_path_is_not_an_attachment(self):
        self.assertFalse(evaluate.validate_audio_payload({"audio": "/a.wav", "transcript": "x"}))

    def test_audio_attachment_hash_is_checked(self):
        data = b"example audio bytes"
        payload = {
            "type": "submission_audio",
            "data_base64": base64.b64encode(data).decode(),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        self.assertTrue(evaluate.validate_audio_payload(payload))
        payload["sha256"] = "wrong"
        self.assertFalse(evaluate.validate_audio_payload(payload))


if __name__ == "__main__":
    unittest.main()
