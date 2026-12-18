import base64
import hashlib
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import aggregate
import evaluate
import judges
import pipeline
from tests.fixtures import design, results


def judge_bindings():
    bindings = {role: {"model": model} for role, model in judges.MODELS.items()}
    for role, harness in judges.FUNCTIONAL_HARNESSES.items():
        bindings[role]["harness"] = harness
    bindings["audio_specialist"]["capabilities"] = list(pipeline.AUDIO_CAPABILITIES)
    return bindings


def write_task(root, rubric, task):
    rubric["task_sha256"] = hashlib.sha256(task.encode()).hexdigest()
    task_dir = root / "tasks" / rubric["task_id"]
    task_dir.mkdir(parents=True)
    (task_dir / "TASK.md").write_text(task, encoding="utf-8")
    (task_dir / "rubric.json").write_text(json.dumps(rubric), encoding="utf-8")


def write_tone(path, frequency=0):
    samples = (int(10000 * math.sin(2 * math.pi * frequency * i / 8000)) for i in range(800))
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"".join(struct.pack("<h", sample) for sample in samples))


class ScoringProtocol(unittest.TestCase):
    def test_negative_absence_counts_with_equal_weight(self):
        rubric = design()
        outcomes = results()
        outcomes["P1"]["verdict"] = "unmet"
        gate = {"status": "pass"}
        report = pipeline.summarize(rubric, gate, outcomes)
        self.assertEqual(outcomes["D1"]["verdict"], "met")
        self.assertEqual(report["passed_criteria"], 4)
        self.assertEqual(report["task_score"], 4 / 5)
        self.assertFalse(report["all_pass"])
        outcomes["D1"].pop("checked_scope")
        with self.assertRaisesRegex(ValueError, "complete, located scope"):
            pipeline.summarize(rubric, gate, outcomes)

    def test_pooled_metrics_include_all_items_from_failed_gate(self):
        summary = {"protocol": pipeline.PROTOCOL}
        rows = [
            dict(summary, task_id="one", K=2, passed_criteria=2, all_pass=True),
            dict(summary, task_id="two", K=8, passed_criteria=0, all_pass=False),
        ]
        metrics = aggregate.aggregate(rows)
        self.assertEqual(metrics["rpr_percent"], 20)
        self.assertEqual(metrics["tsr_percent"], 50)
        rows[1]["passed_criteria"] = None
        self.assertIsNone(aggregate.aggregate(rows)["rpr_percent"])
        rows[1]["passed_criteria"] = 9
        with self.assertRaisesRegex(ValueError, "invalid count"):
            aggregate.aggregate(rows)

    def test_judge_instructions_are_fixed_prompts(self):
        content = judges.instructions(False)
        functional = judges.instructions(True)
        self.assertTrue(content.startswith("You are the evaluator for one rubric item."))
        self.assertIn("determine whether the specified error is absent", content)
        self.assertTrue(
            functional.startswith(
                "You are checking a function the query asks the submission to perform."
            )
        )
        self.assertIn("produces the wrong state gives evidence for an unmet", functional)
        self.assertIn("observed_end_state", functional)
        self.assertNotIn("observed_end_state", content)

    def test_judge_agreement_ignores_single_and_blocked_routes(self):
        met = {"status": "resolved", "verdict": "met"}
        unmet = {"status": "resolved", "verdict": "unmet"}
        run = {
            "results": {
                "P1": {"judge_votes": {"sol": met, "haiku": met}},
                "P2": {"judge_votes": {"sol": met, "haiku": unmet, "astra": met}},
                "P3": {"judge_votes": {"audio_specialist": met}},
                "P4": {"judge_votes": {"sol": met, "haiku": {"status": "blocked"}}},
                "P5": {"status": "skipped_task_gate"},
            }
        }
        self.assertEqual(
            aggregate.judge_agreement([run]),
            {"decisions": 2, "agreed": 1, "agreement_percent": 50},
        )
        self.assertIsNone(aggregate.judge_agreement([])["agreement_percent"])

    def test_aggregate_rejects_other_protocols(self):
        with self.assertRaisesRegex(ValueError, "task summaries"):
            aggregate.aggregate([{"protocol": "v6", "task_id": "x", "K": 1}])

    def test_missing_submission_is_an_error_unless_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "not found"):
                evaluate.freeze_submission(root / "missing", root / "frozen")
            evaluate.freeze_submission(root / "missing", root / "frozen", True)
            self.assertEqual(list((root / "frozen").iterdir()), [])

    def test_offline_path_validates_and_routes_independent_judges(self):
        rubric = design()
        rubric["protocol_version"] = pipeline.PROTOCOL
        rubric["criteria"] = [dict(c, target_artifacts=["work.txt"]) for c in rubric["criteria"]]
        rubric["criteria"][1]["routes"] = ["audio_specialist"]
        rubric["criteria"][1]["target_artifacts"] = ["tone.wav"]
        rubric["observation_nodes"] = [
            dict(
                n,
                procedure="Reset the prototype.",
                criterion_id=c["id"],
                target_artifacts=c["target_artifacts"],
            )
            for n, c in zip(rubric["observation_nodes"], rubric["criteria"])
        ]
        rubric["artifacts"] = ["work.txt", "tone.wav"]
        rubric["stage1_checks"] = [
            dict(check, id=f"{artifact}-{check['kind']}", artifact=artifact)
            for artifact in rubric["artifacts"]
            for check in rubric["stage1_checks"]
        ]
        task = "Deliver work and check the reset operation."
        bindings = judge_bindings()
        calls, workspaces = [], []
        self_check = self

        class FakeAdapter:
            def observe(self, node, context):
                self_check.assertEqual(node["stage"], 2)
                evidence = {"location": "line 1"}
                if node["criterion_id"] == "P2":
                    evidence["audio"] = evaluate.attachment(
                        Path(context["submission"]) / "tone.wav", "submission_audio"
                    )
                return {"status": "ready", "payload": evidence}

            def verify(self, job, selected, context):
                role, binding = next(iter(selected.items()))
                criterion = job["one_criterion"]
                cid = criterion["id"]
                calls.append((cid, role))
                self_check.assertEqual(job["instructions"], judges.instructions(False))
                self_check.assertEqual(job["request"], judges.CONTENT_REQUEST)
                self_check.assertEqual(set(context), {"task_id", "output"})
                self_check.assertNotIn("judge_votes", job)
                reply = {
                    "status": "resolved",
                    "criterion_id": cid,
                    "judge_model": binding["model"],
                    "verdict": "unmet" if cid == "P1" and role == "haiku" else "met",
                    "reason": "Observed delivered work",
                    "evidence": [
                        {
                            "artifact": criterion["target_artifacts"][0],
                            "locator": "fixture",
                        }
                    ],
                }
                if criterion["polarity"] == "negative":
                    reply["checked_scope"] = {
                        "artifact": "work.txt",
                        "locator": "whole file",
                        "complete": True,
                    }
                return reply

            def verify_function(self, job, selected, context):
                role, binding = next(iter(selected.items()))
                self_check.assertEqual(job["required_submission_observations"], {})
                self_check.assertEqual(job["instructions"], judges.instructions(True))
                self_check.assertEqual(
                    job["functional_checks"][0]["procedure"], "Reset the prototype."
                )
                self_check.assertNotIn("judge_votes", job)
                copy = Path(context["submission"])
                workspaces.append(copy)
                artifact = copy / "work.txt"
                self_check.assertEqual(artifact.read_text(), "original")
                self_check.assertEqual((copy / "data.txt").read_text(), "initial data")
                if role == "sol":
                    (submission / "data.txt").write_text("changed outside evaluation")
                artifact.write_text("reset")
                calls.append(("A1", role))
                return {
                    "status": "resolved",
                    "criterion_id": "A1",
                    "judge_model": binding["model"],
                    "verdict": "unmet" if role == "sol" else "met",
                    "reason": "Observed reset outcome",
                    "observed_initial_state": "original",
                    "operation": "Reset",
                    "observed_end_state": artifact.read_text(),
                    "evidence": [{"artifact": "work.txt", "locator": "line 1"}],
                }

        class StaleValidation(FakeAdapter):
            def native_validate(self, check, context):
                return {
                    "status": "pass",
                    "reason": "stale render",
                    "evidence": {"pages": 1},
                    "artifact_sha256": "earlier-result",
                }

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_task(root, rubric, task)
            submission = root / "submission"
            submission.mkdir()
            artifact = submission / "work.txt"
            artifact.write_text("original")
            (submission / "data.txt").write_text("initial data")
            write_tone(submission / "tone.wav")
            run = evaluate.evaluate(
                rubric["task_id"],
                submission,
                root / "review",
                bindings,
                FakeAdapter(),
                data_root=root,
            )
            self.assertTrue(run["summary"]["all_pass"])
            self.assertEqual(
                aggregate.judge_agreement([run]),
                {"decisions": 4, "agreed": 2, "agreement_percent": 50},
            )
            self.assertIn("data.txt", run["submission_files_sha256"])
            self.assertEqual(artifact.read_text(), "original")
            self.assertEqual(len(set(workspaces)), 3)
            self.assertTrue((root / "review" / "judges" / "P1" / "astra").is_dir())
            self.assertTrue((root / "review" / "jobs" / "P1.json").is_file())
            self.assertEqual([r for c, r in calls if c == "P1"], ["sol", "haiku", "astra"])
            self.assertEqual([r for c, r in calls if c == "P2"], ["audio_specialist"])
            self.assertEqual([r for c, r in calls if c == "D1"], ["sol", "haiku"])
            self.assertEqual([r for c, r in calls if c == "A1"], ["sol", "haiku", "astra"])
            calls.clear()
            stale = evaluate.evaluate(
                rubric["task_id"],
                submission,
                root / "stale",
                bindings,
                StaleValidation(),
                data_root=root,
            )
            self.assertEqual(stale["validation"]["work.txt-open"]["status"], "blocked")
            self.assertIsNone(stale["summary"]["task_score"])
            self.assertEqual(calls, [])
            artifact.unlink()
            failed = evaluate.evaluate(
                rubric["task_id"],
                submission,
                root / "failed",
                bindings,
                FakeAdapter(),
                data_root=root,
            )
            self.assertEqual(calls, [])
            self.assertEqual(failed["summary"]["passed_criteria"], 0)
            self.assertEqual(failed["summary"]["K"], len(rubric["criteria"]))

    def test_audio_evidence_follows_changed_submission(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg unavailable")
        rubric = design()
        rubric.update(task_id="audio-fixture", artifacts=["tone.wav"])
        rubric["criteria"] = [
            dict(rubric["criteria"][0], routes=["audio_specialist"], target_artifacts=["tone.wav"])
        ]
        rubric["observation_nodes"] = [
            dict(rubric["observation_nodes"][0], criterion_id="P1", target_artifacts=["tone.wav"])
        ]
        rubric["stage1_checks"] = [
            dict(check, artifact="tone.wav") for check in rubric["stage1_checks"]
        ]
        hashes = []

        class Recorder:
            def verify(self, job, selected, context):
                observation = job["required_submission_observations"]["evidence:P1"]
                hashes.append(observation["tone.wav"]["audio"]["sha256"])
                return {"status": "blocked", "reason": "transport test; no model scoring"}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_task(root, rubric, "Create an audio artifact.")
            submission, out = root / "submission", root / "result"
            submission.mkdir()
            for frequency in (220, 440):
                write_tone(submission / "tone.wav", frequency)
                evaluate.evaluate(
                    "audio-fixture", submission, out, judge_bindings(), Recorder(), data_root=root
                )
            self.assertEqual(len(hashes), 2)
            self.assertNotEqual(hashes[0], hashes[1])
            self.assertEqual(len(list((out / "stage2-audio").glob("*.wav"))), 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
    def test_visual_video_job_contains_timestamped_submission_frames(self):
        name = "sequence.mp4"
        rubric = design()
        rubric["artifacts"] = [name]
        rubric["criteria"] = [
            dict(rubric["criteria"][0], routes=["visual"], target_artifacts=[name])
        ]
        rubric["observation_nodes"] = [
            dict(rubric["observation_nodes"][0], criterion_id="P1", target_artifacts=[name])
        ]
        rubric["stage1_checks"] = [dict(check, artifact=name) for check in rubric["stage1_checks"]]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_task(root, rubric, "Create a short animated sequence.")
            submission, out = root / "submission", root / "result"
            submission.mkdir()
            media = submission / name
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=s=64x64:r=24:d=1",
                    "-c:v",
                    "mpeg4",
                    str(media),
                ],
                check=True,
            )
            run = evaluate.evaluate("fixture", submission, out, data_root=root)
            self.assertEqual(run["summary"]["gate"]["status"], "pass")
            saved = json.loads((out / "jobs" / "P1.json").read_text(encoding="utf-8"))
            observation = saved["payload"]["required_submission_observations"]["evidence:P1"][name]
            frames = observation["rendered_images"]
            self.assertGreater(len({f["sha256"] for f in frames}), 1)
            self.assertEqual(frames[0]["time_seconds"], 0)
            self.assertGreater(frames[-1]["time_seconds"], 0.8)
            self.assertTrue(all(f["type"] == "submission_image" for f in frames))
            self.assertEqual(
                base64.b64decode(observation["video"]["data_base64"]), media.read_bytes()
            )


if __name__ == "__main__":
    unittest.main()
