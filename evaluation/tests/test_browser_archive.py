import importlib.util
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from gates.browser_archive import extract_browser_application
from gates.native import Blocked, Gate, Invalid


PLAYWRIGHT = importlib.util.find_spec("playwright") is not None


class BrowserArchive(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.submission = self.root / "submission"
        self.submission.mkdir()
        self.artifact = self.submission / "app.zip"

    def write_archive(self, entries):
        with zipfile.ZipFile(self.artifact, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)

    def test_documented_page_can_use_a_nonstandard_name(self):
        self.write_archive([
            ("project/README.md", "Open `review board.html` in a browser."),
            ("project/review board.html", "<h1>Catalogue</h1>"),
            ("project/examples/index.html", "<p>Example</p>"),
        ])
        root = self.root / "unpacked"
        self.assertEqual(
            extract_browser_application(self.artifact, root),
            root / "project" / "review board.html",
        )

    def test_ambiguous_application_entry_is_blocked(self):
        self.write_archive([("one.html", "<p>One</p>"), ("two.html", "<p>Two</p>")])
        with self.assertRaisesRegex(Blocked, "multiple HTML pages"):
            extract_browser_application(self.artifact, self.root / "unpacked")

    def test_missing_browser_entry_is_a_submission_failure(self):
        self.write_archive([("README.md", "Open index.html"), ("data.json", "[]")])
        gate = Gate(self.submission, self.root / "gate")
        report = gate({"artifact": self.artifact.name, "kind": "open", "archive_kind": "browser_app"})
        self.assertEqual((report["status"], report.get("cause")), ("fail", "submission"))
        self.assertIn("HTML entry", report["reason"])

    def test_unsafe_or_conflicting_members_are_rejected_before_writing_files(self):
        link = zipfile.ZipInfo("app/alias.html")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for number, entries in enumerate([
            [("app/../elsewhere.html", "<p>Elsewhere</p>")],
            [("app/INDEX.HTML", "<p>One</p>"), ("app/index.html", "<p>Two</p>")],
            [("app/resource", "file"), ("app/resource/child", "child")],
            [(link, "index.html")],
        ]):
            with self.subTest(number=number):
                self.write_archive(entries)
                root = self.root / f"unpacked-{number}"
                with self.assertRaises(Invalid):
                    extract_browser_application(self.artifact, root)
                self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(PLAYWRIGHT, "Playwright unavailable")
    def test_archive_loads_local_scripts_and_data_in_the_browser(self):
        self.write_archive([
            ("catalogue/index.html", '<h1>Loading</h1><script src="main.js"></script>'),
            ("catalogue/main.js", """
                fetch('records.json').then(response => response.json()).then(records => {
                    document.querySelector('h1').textContent = records[0];
                });
                fetch('https://example.invalid/ignored').catch(() => {});
            """),
            ("catalogue/records.json", '["Approach catalogue"]'),
        ])
        before = self.artifact.read_bytes()
        report = Gate(self.submission, self.root / "gate", {"local_renderers": True})({
            "artifact": self.artifact.name, "kind": "open", "archive_kind": "browser_app",
        })
        self.assertEqual(report["status"], "pass", report.get("reason"))
        evidence = report["evidence"]
        self.assertEqual(evidence["archive_entry"], "catalogue/index.html")
        self.assertEqual(evidence["text"], "Approach catalogue")
        self.assertEqual(evidence["blocked_network_requests"], ["https://example.invalid/ignored"])
        self.assertTrue(Path(evidence["images"][0]).is_file())
        self.assertEqual(self.artifact.read_bytes(), before)
