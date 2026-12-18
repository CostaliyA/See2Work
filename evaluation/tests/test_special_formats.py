import base64
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import ezdxf
import nbformat
from PIL import Image

from gates.native import Gate, digest


class SpecialFormats(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.submission = Path(work.name) / "submission"
        self.submission.mkdir()
        self.out = Path(work.name) / "evidence"

    def check(self, name, status, **config):
        gate = Gate(self.submission, self.out, config)
        for kind in ("open", "render"):
            report = gate({"artifact": name, "kind": kind})
            self.assertEqual(report["status"], status, report["reason"])
            if status == "fail":
                self.assertEqual(report["cause"], "submission")
        if status == "pass":
            evidence = report["evidence"]
            json.dumps(evidence, allow_nan=False)
            self.assertTrue(evidence["images"])
            for path in evidence["images"]:
                with Image.open(path) as image:
                    image.verify()
            return evidence

    def test_notebook_shows_saved_outputs_without_running_code(self):
        marker = self.submission / "executed"
        code = f"open({str(marker)!r}, 'w').close()"
        image = io.BytesIO()
        Image.new("RGB", (40, 20), "orange").save(image, format="PNG")
        outputs = [
            nbformat.v4.new_output("stream", name="stdout", text="saved result"),
            nbformat.v4.new_output(
                "display_data", data={"image/png": base64.b64encode(image.getvalue()).decode()}
            ),
        ]
        book = nbformat.v4.new_notebook(
            cells=[
                nbformat.v4.new_markdown_cell("Assumptions"),
                nbformat.v4.new_code_cell(code, outputs=outputs),
            ]
        )
        path = self.submission / "analysis.ipynb"
        nbformat.write(book, path)
        original = digest(path)
        evidence = self.check(path.name, "pass")
        self.assertFalse(marker.exists())
        self.assertEqual(digest(path), original)
        for text in ("Assumptions", code, "saved result"):
            self.assertIn(text, evidence["text"])
        self.assertEqual(len(evidence["images"]), evidence["pages"] + 1)
        with Image.open(evidence["images"][-1]) as figure:
            self.assertEqual(figure.size, (40, 20))

    def test_invalid_notebook_structure(self):
        path = self.submission / "analysis.ipynb"
        path.write_text('{"nbformat": 4, "nbformat_minor": 4, "metadata": {}, "cells": [{}]}')
        self.check(path.name, "fail")

    def test_dxf_keeps_layer_and_entity_evidence(self):
        drawing = ezdxf.new()
        drawing.layers.add("Boundary")
        model = drawing.modelspace()
        model.add_line((0, 0), (5, 3), dxfattribs={"layer": "Boundary"})
        model.add_text("Exit")
        model.add_lwpolyline([(0, 0), (1, 1), (2, 0)])
        drawing.saveas(self.submission / "plan.dxf")
        layout = self.check("plan.dxf", "pass")["layouts"][0]
        self.assertEqual(layout["layers"]["Boundary"], 1)
        self.assertEqual(layout["entity_sample"][0]["end"], [5, 3, 0])
        self.assertEqual(layout["entity_sample"][1]["text"], "Exit")
        self.assertEqual(layout["entity_sample"][2]["vertex_sample"][1], [1, 1])

    def test_mislabeled_files_fail_even_without_qgis(self):
        for name in ("data.gpkg", "project.qgz", "analysis.ipynb", "plan.dxf"):
            with self.subTest(name=name):
                (self.submission / name).write_bytes(b"unrelated data")
                self.check(name, "fail")

    def test_project_requires_packaged_sources(self):
        for reference in ("./missing.gpkg", "../outside.gpkg", "/external.gpkg"):
            with self.subTest(source=reference):
                with zipfile.ZipFile(self.submission / "map.qgz", "w") as archive:
                    archive.writestr(
                        "map.qgs",
                        f"""<qgis><projectlayers><maplayer>
                        <provider>ogr</provider><datasource>{reference}|layername=counties</datasource>
                        </maplayer></projectlayers></qgis>""",
                    )
                self.check("map.qgz", "fail")

    def test_unavailable_qgis_does_not_fail_a_submission(self):
        with zipfile.ZipFile(self.submission / "map.qgz", "w") as archive:
            archive.writestr(
                "map.qgs",
                """<qgis><projectlayers><maplayer>
                <provider>ogr</provider><datasource>./data.gpkg|layername=counties</datasource>
                </maplayer></projectlayers></qgis>""",
            )
        (self.submission / "data.gpkg").touch()
        self.check("map.qgz", "blocked", qgis_python=str(self.out / "missing-python"))

    @unittest.skipUnless(os.environ.get("QGIS_PYTHON"), "set QGIS_PYTHON for native GIS tests")
    def test_qgis_renders_project_and_data_without_changing_the_submission(self):
        python = os.environ["QGIS_PYTHON"]
        subprocess.run(
            [python, Path(__file__).with_name("qgis_fixture.py"), self.submission], check=True
        )
        files = {path.name: digest(path) for path in self.submission.iterdir()}
        layer = self.check("data.gpkg", "pass", qgis_python=python)["layers"][0]
        self.assertEqual(layer["feature_count"], 1)
        self.assertIn("county", layer["fields"])
        self.assertIn("Wake", layer["attribute_sample"][0])
        project = self.check("map.qgz", "pass", qgis_python=python)
        self.assertEqual(project["layers"][0]["name"], "Counties")
        self.assertEqual(project["layouts"][0]["image_numbers"], [2])
        self.assertEqual({path.name: digest(path) for path in self.submission.iterdir()}, files)
        (self.submission / "data.gpkg").rename(self.submission / "moved.gpkg")
        self.check("map.qgz", "fail", qgis_python=python)
