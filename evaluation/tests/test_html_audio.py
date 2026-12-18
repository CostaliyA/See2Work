import base64
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import evaluate
from gates.html_audio import MediaLinks, observe_html_audio
from gates.native import Blocked, digest
from tests.fixtures import design
from tests.test_protocol import judge_bindings, write_task, write_tone


HAS_MEDIA_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class HTMLAudioEvidence(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.submission = self.root / "submission"
        self.page = self.submission / "feature" / "index.html"
        self.page.parent.mkdir(parents=True)
        self.clips = self.page.parent / "clips"
        self.clips.mkdir()
        self.output = self.root / "output"
        self.output.mkdir()

    def inventory(self):
        return {p.relative_to(self.submission).as_posix(): digest(p)
                for p in self.submission.rglob("*") if p.is_file()}

    def observe(self, inventory=None):
        return observe_html_audio(
            self.submission, self.page, digest(self.page),
            self.inventory() if inventory is None else inventory, self.output, evaluate.attachment,
        )

    def test_visible_audio_after_hidden_content_with_omitted_end_tags(self):
        parser = MediaLinks()
        parser.feed(
            '<div hidden><div><p>Note</div><audio src="hidden.wav"></audio></div>'
            '<template><ul><li>Draft</ul></template>'
            '<audio controls src="visible.wav"></audio>'
        )
        parser.close()
        self.assertEqual([item["sources"] for item in parser.media], [["visible.wav"]])

    @unittest.skipUnless(HAS_MEDIA_TOOLS, "FFmpeg unavailable")
    def test_binds_real_local_media_and_captions_to_html(self):
        tone = self.clips / "first.wav"
        write_tone(tone, 220)
        second = self.clips / "Second clip.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=16x16:d=0.25", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=0.25", "-c:v", "mpeg4", "-c:a", "aac", str(second)],
            check=True,
        )
        (self.clips / "english.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:00.200\nSource label\n", encoding="utf-8")
        self.page.write_text(
            '<base href="./clips/"><audio controls id="clip-a" src="first.wav"></audio>'
            '<video controls><source src="Second%20clip.mp4#t=0,0.2" type="video/mp4">'
            '<track kind="captions" src="english.vtt" srclang="en"></video>'
            '<template><audio src="https://example.invalid/unknown.mp3"></audio></template>', encoding="utf-8",
        )
        inventory = self.inventory()
        observed = self.observe(inventory)
        self.assertEqual(observed["page_sha256"], inventory["feature/index.html"])
        self.assertEqual([x["media_sha256"] for x in observed["media"]], [digest(tone), digest(second)])
        self.assertEqual(observed["media"][0]["page_references"][0]["id"], "clip-a")
        self.assertAlmostEqual(observed["media"][1]["decoded_duration_seconds"], 0.2, delta=0.03)
        self.assertEqual(observed["media"][1]["caption_tracks"][0]["language"], "en")
        self.assertNotEqual(observed["media"][0]["audio"]["sha256"], observed["media"][1]["audio"]["sha256"])
        self.assertEqual(inventory, self.inventory())
        self.assertTrue(evaluate.validate_audio_payload(observed, digest(self.page)))
        self.assertFalse(evaluate.validate_audio_payload(observed, digest(tone)))
        for entry in observed["media"]:
            with wave.open(io.BytesIO(base64.b64decode(entry["audio"]["data_base64"])), "rb") as sound:
                self.assertGreater(sound.getnframes(), 0)
                self.assertTrue(any(sound.readframes(sound.getnframes())))

    def test_missing_external_ambiguous_and_escaped_sources_remain_blocked(self):
        for markup, reason in (
            ('<p>The speaker says this.</p>', "no declared local page media"),
            ('<audio src="https://example.invalid/clip.mp3"></audio>', "relative local path"),
            ('<audio src="%2e%2e/%2e%2e/outside.wav"></audio>', "escapes the frozen submission"),
            ('<audio src="data:audio/wav;base64,AAAA"></audio>', "relative local path"),
            ('<audio><source src="a.wav"><source src="b.wav"></audio>', "unambiguous local source"),
            ('<a href="missing.wav">Play clip</a>', "frozen submission inventory"),
        ):
            with self.subTest(markup=markup):
                self.page.write_text(markup, encoding="utf-8")
                with self.assertRaisesRegex(Blocked, reason):
                    self.observe()
        clip = self.clips / "speech.wav"
        write_tone(clip, 220)
        self.page.write_text('<audio src="clips/speech.wav"></audio>', encoding="utf-8")
        inventory = self.inventory()
        write_tone(clip, 440)
        with self.assertRaisesRegex(Blocked, "frozen submission inventory"):
            self.observe(inventory)

    @unittest.skipUnless(HAS_MEDIA_TOOLS and importlib.util.find_spec("playwright"),
                         "FFmpeg or Playwright unavailable")
    def test_standard_evaluator_sends_audio_only_to_specialist(self):
        artifact = "feature/index.html"
        rubric = design()
        rubric.update(task_id="html-audio-fixture", artifacts=[artifact])
        rubric["criteria"] = [
            dict(rubric["criteria"][0], routes=["audio_specialist"], target_artifacts=[artifact])
        ]
        rubric["observation_nodes"] = [
            dict(rubric["observation_nodes"][0], criterion_id="P1", target_artifacts=[artifact])
        ]
        rubric["stage1_checks"] = [dict(check, artifact=artifact) for check in rubric["stage1_checks"]]
        write_task(self.root, rubric, "Create a local web feature with an audible excerpt.")
        clip = self.clips / "speech.wav"
        write_tone(clip, 220)
        calls = []

        class Recorder:
            def verify(self, job, selected, context):
                evidence = job["required_submission_observations"]["evidence:P1"][artifact]
                calls.append((list(selected), evidence["linked_audio"]))
                return {"status": "blocked", "reason": "offline receipt test"}

        for label, markup in (
            ("linked", '<p>Audible clip</p><audio controls src="clips/speech.wav"></audio>'),
            ("transcript-only", '<p>Only a transcript. The unlinked WAV is still present.</p>'),
        ):
            self.page.write_text(markup, encoding="utf-8")
            destination = self.output / label
            result = evaluate.evaluate(
                rubric["task_id"], self.submission, destination, judge_bindings(), Recorder(),
                config={"local_renderers": True}, data_root=self.root,
            )
            self.assertEqual(result["summary"]["gate"]["status"], "pass", result)
            self.assertIsNone(result["summary"]["task_score"])
            saved = json.loads((destination / "jobs" / "P1.json").read_text(encoding="utf-8"))
            evidence = saved["payload"]["required_submission_observations"]["evidence:P1"][artifact]["linked_audio"]
            self.assertEqual(evidence["status"], "ready" if label == "linked" else "blocked")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["audio_specialist"])
        self.assertEqual(calls[0][1]["media"][0]["media_sha256"], digest(clip))
