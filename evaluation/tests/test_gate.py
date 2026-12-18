import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pipeline
from gates.native import Gate
from tests.fixtures import PASS, design

PPTX_PRESENTATION = (
    '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
    '<p:sldIdLst><p:sldId id="256"/><p:sldId id="257"/></p:sldIdLst></p:presentation>'
)


def spec(artifact, metric, op, value):
    return {
        "id": "spec:" + metric,
        "artifact": artifact,
        "kind": "parameters",
        "required": True,
        "rule": {"metric": metric, "op": op, "value": value},
        "requirement_basis": "fixture declared requirement",
    }


def pdf(path, pages):
    import pymupdf as fitz

    doc = fitz.open()
    for i in range(pages):
        doc.new_page().insert_text((40, 40), f"page {i + 1}")
    doc.save(path)
    doc.close()


class Validation(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def gate(self):
        return Gate(self.root, self.root / "gate")

    def test_exists_does_not_need_renderer(self):
        (self.root / "app.blend").write_bytes(b"fixture")
        self.assertEqual(self.gate()({"artifact": "app.blend", "kind": "exists"})["status"], "pass")

    def test_missing_artifact_is_submission_failure(self):
        report = self.gate()({"artifact": "missing.pdf", "kind": "exists"})
        self.assertEqual((report["status"], report["cause"]), ("fail", "submission"))
        self.assertEqual(report["artifact_sha256"], "MISSING")

    def test_pdf_renders_all_pages(self):
        pdf(self.root / "a.pdf", 2)
        report = self.gate()({"artifact": "a.pdf", "kind": "open"})
        self.assertEqual(report["status"], "pass")
        self.assertEqual(len(report["evidence"]["images"]), 2)

    def test_invalid_pdf_is_submission_failure(self):
        (self.root / "bad.pdf").write_text("not a pdf")
        self.assertEqual(self.gate()({"artifact": "bad.pdf", "kind": "open"})["status"], "fail")

    def test_image_format_must_match_the_declared_extension(self):
        from PIL import Image

        image = Image.new("RGB", (16, 9))
        for name, fmt, expected in [
            ("proof.png", "JPEG", "fail"),
            ("cover.jpg", "PNG", "fail"),
            ("proof.PNG", "PNG", "pass"),
            ("photo.jpg", "JPEG", "pass"),
            ("photo.jpeg", "JPEG", "pass"),
        ]:
            with self.subTest(name=name):
                image.save(self.root / name, fmt)
                report = self.gate()({"artifact": name, "kind": "open"})
                self.assertEqual(report["status"], expected, report["reason"])
                if expected == "fail":
                    self.assertEqual(report["cause"], "submission")

    def test_unsupported_format_blocks(self):
        (self.root / "scene.fbx").write_bytes(b"fixture")
        report = self.gate()({"artifact": "scene.fbx", "kind": "open"})
        self.assertEqual(report["status"], "blocked")

    def test_missing_required_member_is_gate_failure(self):
        with zipfile.ZipFile(self.root / "p.zip", "w") as archive:
            archive.writestr("README.md", "text")
        check = {"artifact": "p.zip", "kind": "open", "required_members": ["scene.blend"]}
        self.assertEqual(self.gate()(check)["status"], "fail")

    def test_media_bundle_is_not_a_project(self):
        from PIL import Image

        Image.new("RGB", (12, 9), "red").save(self.root / "cover.png")
        with zipfile.ZipFile(self.root / "media-kit.zip", "w") as archive:
            archive.write(self.root / "cover.png", "cover.png")
        check = {"artifact": "media-kit.zip", "kind": "open", "archive_kind": "media_bundle"}
        report = self.gate()(check)
        self.assertEqual(report["status"], "pass")
        self.assertIn("cover.png", report["evidence"]["media_members"])

    def test_cached_archive_open_does_not_skip_required_members(self):
        from PIL import Image

        Image.new("RGB", (4, 4)).save(self.root / "cover.png")
        with zipfile.ZipFile(self.root / "media.zip", "w") as archive:
            archive.write(self.root / "cover.png", "cover.png")
        gate = self.gate()
        check = {"artifact": "media.zip", "archive_kind": "media_bundle"}
        self.assertEqual(gate(dict(check, kind="open"))["status"], "pass")
        render = dict(check, kind="render", required_members=["missing.png"])
        self.assertEqual(gate(render)["status"], "fail")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
class MediaFormats(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def encode(self, name, source, *args):
        path = self.root / name
        subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", source, *args, path],
            check=True,
        )
        return path

    def check_format(self, path, expected):
        gate = Gate(self.root, self.root / "out")
        for kind in ("open", "render"):
            report = gate({"artifact": path.name, "kind": kind})
            self.assertEqual(report["status"], expected, report["reason"])
            if expected == "fail":
                self.assertEqual(report["cause"], "submission")

    def test_video_requires_picture_but_not_audio(self):
        silent = self.encode("clip.mp4", "color=s=64x64:r=10:d=0.3", "-c:v", "mpeg4")
        self.check_format(silent, "pass")
        audio = self.encode("audio.mp4", "sine=duration=0.3", "-c:a", "aac")
        self.check_format(audio, "fail")
        self.check_format(audio.rename(self.root / "bulletin.wav"), "fail")

    def test_attached_cover_is_not_a_video(self):
        from PIL import Image

        cover = self.root / "cover.jpg"
        Image.new("RGB", (64, 64)).save(cover)
        path = self.encode(
            "cover.mp4", "sine=duration=0.3", "-i", cover, "-c:a", "aac",
            "-c:v", "copy", "-disposition:v:0", "attached_pic",
        )
        self.check_format(path, "fail")

    def test_video_container_must_match_extension(self):
        for ext in ("mov", "mkv"):
            with self.subTest(ext=ext):
                path = self.encode("clip." + ext, "color=s=64x64:r=10:d=0.3", "-c:v", "mpeg4")
                if ext == "mov":
                    self.check_format(path, "pass")
                self.check_format(path.rename(self.root / (ext + ".mp4")), "fail")

    def test_wav_requires_an_audio_container(self):
        path = self.encode("bulletin.wav", "sine=duration=0.3")
        self.check_format(path, "pass")
        self.check_format(path.rename(self.root / "clip.mp4"), "fail")

    def test_wav_header_without_audio_samples_fails(self):
        path = self.encode("empty.wav", "sine=duration=1", "-t", "0")
        self.assertGreater(path.stat().st_size, 0)
        self.check_format(path, "fail")

    def test_missing_probe_blocks_instead_of_failing_submission(self):
        path = self.root / "clip.mp4"
        path.write_bytes(b"uninspected")
        with patch("gates.native.shutil.which", return_value=None):
            self.check_format(path, "blocked")


class DeliveryParameters(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def test_pptx_slide_count(self):
        with zipfile.ZipFile(self.root / "a.pptx", "w") as archive:
            archive.writestr("ppt/presentation.xml", PPTX_PRESENTATION)
        gate = Gate(self.root, self.root / "out")
        self.assertEqual(gate(spec("a.pptx", "pages", "eq", 2))["status"], "pass")
        self.assertEqual(gate(spec("a.pptx", "pages", "eq", 8))["status"], "fail")

    def test_docx_pages_without_native_render_block(self):
        (self.root / "a.docx").write_bytes(b"fixture")
        report = Gate(self.root, self.root / "out")(spec("a.docx", "pages", "eq", 2))
        self.assertEqual(report["status"], "blocked")

    def test_missing_artifact_is_submission_failure(self):
        report = Gate(self.root, self.root / "out")(spec("missing.mp4", "fps", "eq", 24))
        self.assertEqual((report["status"], report["cause"]), ("fail", "submission"))

    def test_unknown_measurement_blocks(self):
        (self.root / "a.unknown").write_bytes(b"fixture")
        report = Gate(self.root, self.root / "out")(spec("a.unknown", "pages", "eq", 1))
        self.assertEqual(report["status"], "blocked")

    def test_media_rate_and_dimensions(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg unavailable")
        video = self.root / "a.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=160x90:r=24"]
            + ["-t", "1", "-c:v", "mpeg4", str(video)],
            check=True,
        )
        gate = Gate(self.root, self.root / "out")
        self.assertEqual(gate(spec("a.mp4", "fps", "eq", 24))["status"], "pass")
        self.assertEqual(gate(spec("a.mp4", "fps", "eq", 30))["status"], "fail")
        self.assertEqual(gate(spec("a.mp4", "width", "eq", 1920))["status"], "fail")
        self.assertEqual(gate(spec("a.mp4", "audio_streams", "eq", 0))["status"], "pass")

    def test_failed_parameter_scores_zero_without_judges(self):
        pdf(self.root / "a.pdf", 1)
        rubric = design()
        rubric["stage1_checks"].append(spec("a.pdf", "pages", "eq", 8))
        calls = []
        run = pipeline.run(
            rubric,
            Gate(self.root, self.root / "out"),
            lambda *a: calls.append(a),
            lambda *a: calls.append(a),
        )
        self.assertEqual(calls, [])
        self.assertEqual(run["summary"]["task_score"], 0)
        self.assertEqual(run["validation"]["spec:pages"]["evidence"]["actual"], 1)

    def test_parameters_run_after_native_render(self):
        rubric = design()
        rubric["stage1_checks"].insert(
            0, {"id": "pages", "artifact": "a.pdf", "required": True, "kind": "parameters"}
        )
        kinds = []

        def validate(check):
            if check["kind"] == "parameters":
                self.assertIn("render", kinds)
            kinds.append(check["kind"])
            return PASS

        run = pipeline.run(
            rubric,
            validate,
            lambda _: {"status": "ready", "payload": ["fixture"]},
            lambda *_: pipeline.blocked("fixture"),
        )
        self.assertEqual(kinds[-1], "parameters")
        self.assertEqual(run["summary"]["gate"]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
