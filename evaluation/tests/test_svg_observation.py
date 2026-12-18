import base64
import tempfile
import unittest
from pathlib import Path

from gates.native import Blocked, inspect


class SVGObservation(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def inspect_svg(self, content, name="test"):
        path = self.root / f"{name}.svg"
        path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="100">' + content + '</svg>',
            encoding="utf-8",
        )
        try:
            return inspect(path, self.root / name, {})
        except (Blocked, OSError) as exc:
            if "SVG renderer unavailable" not in str(exc) and "cairo" not in str(exc).lower():
                raise
            self.skipTest(str(exc))

    def test_excludes_hidden_and_non_drawing_content(self):
        report = self.inspect_svg('''
          <style>.hidden { display: none; }</style>
          <defs>
            <text x="2" y="14">definition only</text>
            <linearGradient id="abcdef"><stop stop-color="red"/></linearGradient>
          </defs>
          <metadata><text x="2" y="14">metadata only</text></metadata>
          <g class="hidden"><text x="2" y="14">hidden group</text></g>
          <g opacity="0"><text x="2" y="14">transparent group</text></g>
          <text x="2" y="14" fill="none">no paint</text>
          <text x="2" y="14" fill="rgba(1,2,3,0)">transparent paint</text>
          <text x="2" y="14">Shown<tspan visibility="hidden">not shown</tspan></text>
          <g id="editable" visibility="hidden">
            <text x="2" y="34" visibility="visible">Restored</text>
            <path d="M10 20H90V35H10Z" visibility="visible" fill="url(#abcdef)"/>
          </g>
        ''')
        evidence = report["svg_structure"]
        self.assertEqual(evidence["style_visible_counts"]["native_text_elements"], 2)
        self.assertEqual(evidence["style_visible_counts"]["groups_with_native_content"], 1)
        self.assertEqual(evidence["style_visible_counts"]["vector_types"], {"path": 1})
        self.assertEqual([x["text"] for x in evidence["native_text_samples"]], ["Shown", "Restored"])
        self.assertEqual(evidence["native_text_samples"][-1]["groups"], ["editable"])

    def test_render_identical_raster_and_native_sources_are_distinguishable(self):
        source = self.inspect_svg('<g><text x="20" y="35">Editable label</text></g>', "native")
        image_bytes = Path(source["images"][0]).read_bytes()
        pixels = base64.b64encode(image_bytes).decode("ascii")
        flattened = self.inspect_svg(
            f'<image width="140" height="100" href="data:image/png;base64,{pixels}"/>'
            '<metadata/>',
            "flattened",
        )
        self.assertEqual(source["elements"], flattened["elements"])
        self.assertEqual(image_bytes, Path(flattened["images"][0]).read_bytes())
        native = source["svg_structure"]["style_visible_counts"]
        raster = flattened["svg_structure"]["style_visible_counts"]
        self.assertEqual((native["native_text_elements"], native["groups_with_native_content"]), (1, 1))
        self.assertEqual((raster["native_text_elements"], raster["groups_with_native_content"]), (0, 0))
        self.assertEqual(raster["embedded_raster_images"], 1)

    def test_caps_text_samples_without_losing_count(self):
        report = self.inspect_svg(('<text x="2" y="14">' + 'a' * 300 + '</text>') * 60)
        evidence = report["svg_structure"]
        self.assertEqual(evidence["style_visible_counts"]["native_text_elements"], 60)
        self.assertTrue(evidence["native_text_samples_truncated"])
        self.assertEqual(len(evidence["native_text_samples"]), 48)
        self.assertEqual(len(evidence["native_text_samples"][0]["text"]), 160)

    def raster_href(self):
        render = self.inspect_svg('<rect width="140" height="100" fill="navy"/>', "raster")
        pixels = base64.b64encode(Path(render["images"][0]).read_bytes()).decode("ascii")
        return f"data:image/png;base64,{pixels}"

    def test_links_referenced_native_crop_without_counting_unused_definitions(self):
        image = f'<image id="photo" width="140" height="100" href="{self.raster_href()}"/>'
        defs = '<defs><clipPath id="crop"><rect width="140" height="100"/></clipPath></defs>'
        cropped = self.inspect_svg(defs + f'<g clip-path="url(#crop)">{image}</g>', "cropped")
        unclipped = self.inspect_svg(defs + f'<g>{image}</g>', "uncropped")
        self.assertEqual(Path(cropped["images"][0]).read_bytes(), Path(unclipped["images"][0]).read_bytes())
        crops = cropped["svg_structure"]["image_editing_samples"][0]["nearest_crop_context"]
        self.assertEqual(len(crops), 1)
        self.assertEqual(crops[0]["reference"], "crop")
        self.assertTrue(crops[0]["resolved"])
        self.assertEqual(crops[0]["applied_at"], "svg/2")
        self.assertEqual(crops[0]["geometry"]["native_vector_shapes"], 1)
        self.assertEqual(crops[0]["geometry"]["shape_samples"], [
            {"type": "rect", "attributes": {"width": "140", "height": "100"}},
        ])
        self.assertEqual(unclipped["svg_structure"]["image_editing_samples"][0]["nearest_crop_context"], [])

    def test_records_nested_viewport_and_image_fit_without_requiring_clip_path(self):
        image = (
            '<image id="photo" width="80" height="50" preserveAspectRatio="xMidYMid slice" '
            f'href="{self.raster_href()}"/>'
        )
        report = self.inspect_svg(
            '<svg x="10" y="20" width="60" height="40" viewBox="0 0 80 50">'
            f'{image}</svg>'
        )
        observed = report["svg_structure"]["image_editing_samples"][0]
        self.assertEqual(observed["placement"]["preserveAspectRatio"], "xMidYMid slice")
        self.assertEqual(observed["nearest_crop_context"], [{
            "kind": "nested_viewport", "applied_at": "svg/1", "overflow": "hidden",
            "attributes": {"x": "10", "y": "20", "width": "60", "height": "40", "viewBox": "0 0 80 50"},
        }])

    def test_caps_image_samples_and_does_not_resolve_ambiguous_clip_ids(self):
        image = f'<image width="140" height="100" href="{self.raster_href()}" clip-path="url(#crop)"/>'
        defs = '<defs>' + '<clipPath id="crop"><rect width="140" height="100"/></clipPath>' * 2 + '</defs>'
        report = self.inspect_svg(defs + image * 17)
        evidence = report["svg_structure"]
        self.assertEqual(evidence["style_visible_counts"]["embedded_raster_images"], 17)
        self.assertEqual(len(evidence["image_editing_samples"]), 16)
        self.assertTrue(evidence["image_editing_samples_truncated"])
        first = evidence["image_editing_samples"][0]["nearest_crop_context"][0]
        self.assertFalse(first["resolved"])
        self.assertIsNone(first["geometry"])
