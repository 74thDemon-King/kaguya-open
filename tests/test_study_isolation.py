"""The visual study stays apart from the live interface and its data.

The live desktop interface is `/` (static/index.html, app.js, app.css, core-mark.svg). The
study under static/ is served as plain files with sample content only.
"""

import unittest
from pathlib import Path

from kaguya_desktop import server as desktop

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(desktop.STATIC)
STUDIES = ("render-study",)
LIVE = ("index.html", "app.js", "app.css", "core-mark.svg")
DATA_CALLS = ("/api/", "X-Kaguya-Token", "fetch(", "XMLHttpRequest", "WebSocket", "EventSource",
              "sendBeacon", "localStorage", "indexedDB", "document.cookie")


def texts(folder: Path):
    return [(f, f.read_text(encoding="utf-8")) for f in folder.rglob("*")
            if f.suffix in (".html", ".js", ".css", ".md", ".svg")]


class LiveInterfaceTest(unittest.TestCase):
    def test_the_live_interface_loads_nothing_from_a_study(self):
        for name in LIVE:
            text = (STATIC / name).read_text(encoding="utf-8")
            for other in STUDIES:
                self.assertNotIn(other, text, f"{name} references {other}")

    def test_the_package_ships_no_picture_file(self):
        # The core and its marks are drawn in code; no photo, render or reference is included.
        self.assertEqual([p.name for p in STATIC.rglob("*") if p.suffix.lower() in (
            ".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic")], [])

    def test_no_python_module_uses_a_study(self):
        for path in list((ROOT / "kaguya").glob("*.py")) + list((ROOT / "kaguya_desktop")
                                                                 .glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for other in STUDIES:
                self.assertNotIn(other, text, path.name)


class StudyIsolationTest(unittest.TestCase):
    def test_studies_read_no_data_and_call_no_api(self):
        for study in STUDIES:
            for f, text in texts(STATIC / study):
                if f.suffix == ".md":
                    continue
                for call in DATA_CALLS:
                    self.assertNotIn(call, text, f"{study}/{f.name}: {call}")

    def test_studies_say_they_are_samples(self):
        for study in STUDIES:
            page = (STATIC / study / "index.html").read_text(encoding="utf-8").lower()
            self.assertIn("study", page)
            self.assertIn("sample", page)
