import hashlib
import importlib.util
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from gates.native import Gate

LOCAL = {"local_renderers": True}
OFFICE = shutil.which("libreoffice") or shutil.which("soffice")
BLENDER = shutil.which("blender")
PLAYWRIGHT = importlib.util.find_spec("playwright") is not None

DOCX_TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/'
    'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
)
DOCX_RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/></Relationships>'
)
DOCX_BODY = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    "<w:body><w:p><w:r><w:t>Repair priorities</w:t></w:r></w:p></w:body></w:document>"
)


def docx(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", DOCX_TYPES)
        archive.writestr("_rels/.rels", DOCX_RELS)
        archive.writestr("word/document.xml", DOCX_BODY)


def glb(path, mesh=True, buffer_uri=None):
    positions = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    content = {"asset": {"version": "2.0"}, "scenes": [{"nodes": [0]}], "scene": 0}
    content["nodes"] = [{"mesh": 0}] if mesh else [{"name": "empty"}]
    if mesh:
        content["meshes"] = [{"primitives": [{"attributes": {"POSITION": 0}}]}]
        content["accessors"] = [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0, 0, 0],
                "max": [1, 1, 0],
            }
        ]
        content["bufferViews"] = [{"buffer": 0, "byteLength": len(positions)}]
        content["buffers"] = [{"byteLength": len(positions)}]
        if buffer_uri:
            content["buffers"][0]["uri"] = buffer_uri
    data = json.dumps(content).encode()
    data += b" " * (-len(data) % 4)
    chunks = struct.pack("<I", len(data)) + b"JSON" + data
    if mesh and not buffer_uri:
        chunks += struct.pack("<I", len(positions)) + b"BIN\0" + positions
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 12 + len(chunks)) + chunks)


def tree_digest(root):
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class LocalRenderers(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        self.root = base / "submission"
        self.root.mkdir()
        self.out = base / "gate"

    def gate(self, config=LOCAL):
        return Gate(self.root, self.out, config)

    def test_blender_formats_need_local_renderers(self):
        glb(self.root / "model.glb")
        report = self.gate({})({"artifact": "model.glb", "kind": "open"})
        self.assertEqual(report["status"], "blocked")

    def test_glb_resource_outside_submission_fails(self):
        glb(self.root / "model.glb", buffer_uri="../outside.bin")
        report = self.gate()({"artifact": "model.glb", "kind": "open"})
        self.assertEqual((report["status"], report.get("cause")), ("fail", "submission"))

    @unittest.skipUnless(OFFICE, "LibreOffice unavailable")
    def test_office_renders_without_touching_submission(self):
        docx(self.root / "repair-priorities.docx")
        before = tree_digest(self.root)
        report = self.gate()({"artifact": "repair-priorities.docx", "kind": "render"})
        self.assertEqual(report["status"], "pass", report.get("reason"))
        self.assertEqual(report["evidence"]["pages"], 1)
        self.assertIn("Repair priorities", report["evidence"]["texts"][0])
        self.assertEqual(tree_digest(self.root), before)

    @unittest.skipUnless(PLAYWRIGHT, "Playwright unavailable")
    def test_html_renders_with_local_dependencies(self):
        from PIL import Image

        Image.new("RGB", (8, 8), "blue").save(self.root / "logo.png")
        (self.root / "main.js").write_text(
            "document.querySelector('h1').textContent = 'Portfolio'", encoding="utf-8"
        )
        (self.root / "index.html").write_text(
            '<h1>Loading</h1><img src="logo.png"><script src="main.js"></script>', encoding="utf-8"
        )
        report = self.gate()({"artifact": "index.html", "kind": "render"})
        self.assertEqual(report["status"], "pass", report.get("reason"))
        self.assertIn("Portfolio", report["evidence"]["text"])
        self.assertTrue(Path(report["evidence"]["images"][0]).is_file())

    @unittest.skipUnless(PLAYWRIGHT, "Playwright unavailable")
    def test_html_interactions_record_the_visible_result_of_a_click(self):
        browser = Path(__file__).resolve().parents[1] / "gates" / "browser.py"
        plan = {
            "record_selector": "article",
            "cases": [
                {"id": case, "control": {"role": "button", "name": "Show trail"}}
                for case in ("trail", "repeat-trail")
            ],
        }
        markup = """<button>Show trail</button>
                    <article>Road erosion</article><article>Trail access</article>"""
        working_script = """<script>
            const firstRecord = document.querySelector('article');
            if (localStorage.showTrail) firstRecord.hidden = true;
            document.querySelector('button').onclick = () => {
                firstRecord.hidden = true;
                localStorage.showTrail = 'true';
            };
            </script>"""
        screenshots = {}
        for state, script, expected in (
            ("working", working_script, ["Trail access"]),
            ("inert", "", ["Road erosion", "Trail access"]),
        ):
            with self.subTest(state=state):
                artifact = self.root / (state + ".html")
                artifact.write_text(markup + script, encoding="utf-8")
                out = self.out / state
                subprocess.run(
                    [sys.executable, browser, artifact, out, "--interactions", json.dumps(plan)],
                    check=True,
                    timeout=30,
                    capture_output=True,
                )
                report = json.loads((out / "browser.json").read_text(encoding="utf-8"))
                observed = report["interactions"]
                self.assertEqual(observed["status"], "observed", observed)
                for case in observed["cases"]:
                    self.assertTrue(case["action_performed"])
                    self.assertEqual(
                        [row["key"] for row in case["before"]], ["Road erosion", "Trail access"]
                    )
                    self.assertEqual([row["key"] for row in case["after"]], expected)
                screenshots[state] = (out / "initial.png").read_bytes()
        self.assertEqual(screenshots.get("working"), screenshots.get("inert"))

    @unittest.skipUnless(PLAYWRIGHT, "Playwright unavailable")
    def test_html_with_missing_image_fails(self):
        (self.root / "index.html").write_text(
            '<html><body><p>x</p><img src="missing.png"></body></html>', encoding="utf-8"
        )
        report = self.gate()({"artifact": "index.html", "kind": "render"})
        self.assertEqual((report["status"], report.get("cause")), ("fail", "submission"))

    @unittest.skipUnless(PLAYWRIGHT, "Playwright unavailable")
    def test_html_with_missing_startup_script_fails(self):
        (self.root / "index.html").write_text(
            '<p>Loading application</p><script src="start.js"></script>', encoding="utf-8"
        )
        report = self.gate()({"artifact": "index.html", "kind": "render"})
        self.assertEqual((report["status"], report.get("cause")), ("fail", "submission"))

    def test_blender_gate_requires_resources_and_stills(self):
        (self.root / "scene.blend").write_bytes(b"scene")
        for missing, expected in [(["//texture.png"], "fail"), ([], "blocked")]:
            with self.subTest(missing=missing):
                payload = {"has_content": True, "unresolved_resources": missing, "images": []}
                log = ("SEE2WORK_BLENDER=" + json.dumps(payload)).encode()
                with patch("gates.native.command", return_value=log):
                    report = self.gate()({"artifact": "scene.blend", "kind": "render"})
                self.assertEqual(report["status"], expected)

    @unittest.skipUnless(BLENDER, "Blender unavailable")
    def test_glb_mesh_renders_overviews(self):
        glb(self.root / "model.glb")
        report = self.gate()({"artifact": "model.glb", "kind": "render"})
        self.assertEqual(report["status"], "pass", report.get("reason"))
        evidence = report["evidence"]
        self.assertEqual((evidence["mesh_objects"], evidence["vertices"]), (1, 3))
        self.assertEqual(len(evidence["images"]), 3)
        self.assertTrue(all(Path(x).is_file() for x in evidence["images"]))

    @unittest.skipUnless(BLENDER, "Blender unavailable")
    def test_glb_without_mesh_fails(self):
        glb(self.root / "model.glb", mesh=False)
        report = self.gate()({"artifact": "model.glb", "kind": "open"})
        self.assertEqual((report["status"], report.get("cause")), ("fail", "submission"))

    @unittest.skipUnless(BLENDER, "Blender unavailable")
    def test_blend_project_renders_camera_and_overviews(self):
        scene = self.root / "scene.blend"
        save = f"import bpy; bpy.ops.wm.save_as_mainfile(filepath={str(scene)!r})"
        subprocess.run(
            [BLENDER, "--background", "--factory-startup", "--python-expr", save],
            check=True,
            capture_output=True,
        )
        before = tree_digest(self.root)
        report = self.gate()({"artifact": "scene.blend", "kind": "render"})
        self.assertEqual(report["status"], "pass", report.get("reason"))
        names = [Path(x).name for x in report["evidence"]["images"]]
        self.assertEqual(names[0], "scene-camera.png")
        self.assertEqual(len(names), 4)
        self.assertEqual(tree_digest(self.root), before)

    @unittest.skipUnless(BLENDER, "Blender unavailable")
    def test_corrupt_blend_fails(self):
        (self.root / "scene.blend").write_bytes(b"BLENDER-not-a-real-file")
        report = self.gate()({"artifact": "scene.blend", "kind": "open"})
        self.assertEqual((report["status"], report.get("cause")), ("fail", "submission"))


if __name__ == "__main__":
    unittest.main()
