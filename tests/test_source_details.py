"""Source Details: one source summarised from stored records only.

What is approved, whether it can be refreshed, what was indexed and what it contributes come
first; the stored file names come last, closed. Nothing here opens or lists the folder, and the
folder's location, exclusion patterns, withheld names, excerpts and audit details never appear.
"""

import builtins
import json
import os
import re
import shutil
import unittest
from datetime import date
from unittest import mock

from kaguya import views
from kaguya.commitments import CommitmentBook
from kaguya.errors import SourceNotApproved
from kaguya.indexer import run_index
from kaguya.models import ProjectFact
from kaguya.projects import ProjectBook

from . import test_live_core as live
from .helpers import FAKE_AWS_KEY
from .test_desktop_interface import CSS, JS, BrowserCase
from .test_render_study import BROWSER
from .test_views import ViewCase

TODAY = date(2027, 1, 10)


class SourceCase(ViewCase):
    def index(self):
        self.policy.set_secretary_mode(True)
        run_index(self.policy, self.source.id, commit=True)

    def fact(self, text, category="status", path="notes/plan.md", line=1, **kw):
        f = ProjectFact(category=category, excerpt=f"EXCERPT-MARK {text}", text=text,
                        source_id=self.source.id, source_path=path, line=line,
                        rule=f"marker:{category}", confidence=0.85,
                        source_hash=kw.pop("source_hash", self.hash_of(path)),
                        source_root=str(self.fixture_root), **kw)
        f.approve()
        self.store.save_fact(f)
        return f

    def hash_of(self, path):
        entry = ((self.store.snapshot(self.source.id) or {}).get("files") or {}).get(path)
        return (entry.get("sha256") if isinstance(entry, dict) else entry) or "ab" * 32

    def detail(self):
        return views.detail(self.policy, "source", self.source.id, TODAY)

    def counts(self, d):
        return {c["key"]: c["value"] for c in d["counts"]}

    def status(self, d):
        return {s["label"]: s["value"] or s.get("empty") for s in d["status"]}

    def section(self, d, key):
        return next(s for s in d["sections"] if s["key"] == key)


class SummaryTest(SourceCase):
    def test_an_enabled_source_reads_as_a_plain_summary_of_stored_counts(self):
        self.index()
        for i, (category, text) in enumerate((("status", "Pilot running"), ("decision", "Small room"),
                                              ("milestone", "Report in March"))):
            self.fact(text, category, line=i + 1)
        self.add("Call the dean", due="2027-01-12")
        self.add("Book the room")
        d = self.detail()
        self.assertEqual(d["summary"],
                         "fixture_project is approved and enabled. It is eligible for a supervised refresh "
                         "while Secretary Mode is on. Kaguya has indexed 5 files, with 1 withheld. "
                         "It currently contributes 3 approved facts and 2 open commitments.")
        snap = self.store.snapshot(self.source.id)
        self.assertEqual(self.counts(d), {"indexed": len(snap["files"]), "withheld": len(snap["withheld"]),
                                          "facts": 3, "commitments": 2})
        s = self.status(d)
        self.assertEqual((s["State"], s["Refresh"], s["Projects"]),
                         ("Enabled", "Eligible now, when you start one", "Not mapped to a project"))
        self.assertTrue(s["Approval"].startswith("Approved 20"))
        self.assertTrue(s["Secretary Mode"].startswith("On"))
        self.assertEqual(s["Last indexed"], snap["scanned_at"])
        self.assertIn("only in a refresh you start and confirm", d["may"])
        self.assertIn("has not checked whether the folder is still on disk", d["not_checked"])

    def test_sections_keep_each_records_own_reference(self):
        self.index()
        self.fact("Small room", "decision", line=1)
        self.fact("Ethics approval", "blocker", line=2)
        self.fact("Report in March", "milestone", line=3)
        self.fact("Fewer meetings", "goal", line=4)
        waiting = self.add("Ask for the forms", waiting_on="the office")
        d = self.detail()
        self.assertEqual([s["key"] for s in d["sections"]],
                         ["commitments", "blockers", "decisions", "milestones", "facts"])
        self.assertEqual([x["text"] for x in self.section(d, "decisions")["items"]], ["Small room"])
        self.assertEqual([x["text"] for x in self.section(d, "milestones")["items"]], ["Report in March"])
        self.assertEqual([x["text"] for x in self.section(d, "facts")["items"]], ["Fewer meetings"])
        blockers = self.section(d, "blockers")["items"]
        self.assertEqual({x["text"] for x in blockers}, {"Ethics approval", "Ask for the forms"})
        self.assertIn("waiting", next(x for x in blockers if x["id"] == waiting.id)["line"])
        for s in d["sections"]:
            for x in s["items"]:
                self.assertRegex(x["evidence"], r"notes/plan\.md:\d+ · approved \d{4}-\d\d-\d\d.*"
                                                + x["kind"] + " " + x["id"][:8])

    def test_only_approved_active_records_of_this_source_count(self):
        self.index()
        done = self.add("Finished already")
        CommitmentBook(self.policy).complete(done.id, "done")
        d = self.detail()
        self.assertEqual((self.counts(d)["facts"], self.counts(d)["commitments"]), (0, 0))
        self.assertNotIn("Finished already", json.dumps(d))

    def test_a_long_section_is_capped_and_says_how_many_more(self):
        self.index()
        for i in range(24):
            self.add(f"Task {i}")
        s = self.section(self.detail(), "commitments")
        self.assertEqual((len(s["items"]), s["total"], s["more"]), (20, 24, 4))

    def test_project_mappings_are_the_owners_own(self):
        self.assertEqual(self.detail()["projects"], [])
        ProjectBook(self.policy).add("Thesis", [self.source.id])
        d = self.detail()
        self.assertEqual([p["name"] for p in d["projects"]], ["Thesis"])
        self.assertEqual(self.status(d)["Projects"], "Thesis")

    def test_history_is_dates_and_fixed_words(self):
        self.index()
        self.policy.set_enabled(self.source.id, False)
        h = self.detail()["history"]
        self.assertEqual([x["label"] for x in h], ["Disabled", "Indexed in a refresh you confirmed", "Approved"])
        self.assertEqual({tuple(sorted(x)) for x in h}, {("label", "time")})


class StatesTest(SourceCase):
    def test_secretary_mode_paused(self):
        self.index()
        self.policy.set_secretary_mode(False)
        d = self.detail()
        self.assertIn("Secretary Mode is paused, so it is not eligible for a refresh now", d["summary"])
        self.assertEqual(self.status(d)["Refresh"], "Not eligible now")

    def test_disabled(self):
        self.index()
        self.fact("Pilot running")
        self.policy.set_enabled(self.source.id, False)
        d = self.detail()
        self.assertEqual((d["state"], d["enabled"]), ("disabled", False))
        self.assertIn("approved but disabled", d["summary"])
        self.assertIn("keeps 1 approved fact and 0 open commitments from it, but does not use them", d["summary"])
        self.assertIn("can't read the folder", d["may"])
        self.assertEqual(self.status(d)["Refresh"], "Not eligible now")

    def test_revoked_is_described_while_its_approved_records_remain(self):
        self.index()
        self.fact("Pilot running")
        self.policy.revoke_source(self.source.id)
        self.assertEqual([x["id"] for x in views.sources(self.policy)["revoked"]], [self.source.id])
        d = self.detail()
        self.assertEqual((d["state"], d["actions"], d["files"]["items"]), ("revoked", [], []))
        self.assertIn("no longer approved. Kaguya may not read it", d["summary"])
        self.assertIsNone(self.counts(d)["indexed"])         # not stored any more: never shown as 0
        self.assertIn("Kaguya may do nothing with this folder", d["may"])

    def test_revoked_with_nothing_kept_is_not_a_source(self):
        self.policy.revoke_source(self.source.id)
        self.assertEqual(views.sources(self.policy)["revoked"], [])
        with self.assertRaises(SourceNotApproved):
            self.detail()

    def test_never_indexed(self):
        d = self.detail()
        self.assertIsNone(self.counts(d)["indexed"])
        self.assertIsNone(self.counts(d)["withheld"])
        self.assertIn("no stored index", d["summary"])
        self.assertIn("It has not been refreshed yet.", " ".join(d["notices"]))
        self.assertIn("no facts from it have been approved yet", " ".join(d["notices"]))
        self.assertEqual(d["files"]["empty"], "No files are indexed.")

    def test_an_index_that_found_nothing(self):
        self.store.save_snapshot(self.source.id, "run", "2027-01-02T00:00:00+00:00", {}, {})
        d = self.detail()
        self.assertEqual(self.counts(d)["indexed"], 0)
        self.assertIn("The last index found no files.", d["notices"])

    def test_stale_and_missing_records_are_said(self):
        self.index()
        self.fact("Old line", source_hash="cd" * 32)
        self.fact("Gone file", path="notes/gone.md", line=2)
        said = " ".join(self.detail()["notices"])
        self.assertIn("may be out of date: the file changed after approval", said)
        self.assertIn("1 record cites a file that is not in the latest index.", said)

    def test_a_missing_index_with_records_kept(self):
        self.fact("Pilot running")
        self.assertIn("although records approved from it remain", " ".join(self.detail()["notices"]))


class PrivacyTest(SourceCase):
    def test_nothing_private_is_in_the_detail(self):
        self.index()
        self.fact("Pilot running")
        self.add("Call the dean")
        for step in (lambda: None, lambda: self.policy.set_enabled(self.source.id, False),
                     lambda: self.policy.revoke_source(self.source.id)):
            step()
            text = json.dumps(self.detail(), ensure_ascii=False)
            for private in (str(self.fixture_root), str(self.tmp), "EXCERPT-MARK", "TODO: Call the dean",
                            FAKE_AWS_KEY, "leaked.md", "private", "diary", ".env", "fixture content",
                            "sha256", "prev_hash", "run_id"):
                self.assertNotIn(private, text)

    def test_withheld_files_are_counts_with_a_plain_reason(self):
        self.index()
        f = self.detail()["files"]
        self.assertEqual((f["withheld"], f["withheld_reasons"]), (1, [{"reason": "may contain a secret", "count": 1}]))
        self.assertNotIn("notes/leaked.md", f["items"])

    def test_a_later_exclusion_or_a_secret_looking_name_hides_the_stored_name(self):
        self.store.save_snapshot(self.source.id, "run", "2027-01-02T00:00:00+00:00",
                                 {"notes/a.md": {}, "drafts/b.md": {}, f"notes/{FAKE_AWS_KEY}.md": {}}, {})
        self.policy.set_exclusions(self.source.id, ["drafts"])
        f = self.detail()["files"]
        self.assertEqual((f["items"], f["total"], f["hidden"]), (["notes/a.md"], 3, 2))

    def test_the_source_folder_is_never_touched_and_nothing_is_written(self):
        self.index()
        self.fact("Pilot running")
        before = {p.name: p.read_bytes() for p in self.data_dir.iterdir() if p.is_file() and p.name != ".lock"}
        root, touched = str(self.fixture_root), []

        def spy(real):
            def call(path=".", *a, **kw):
                if str(path).startswith(root):
                    touched.append(str(path))
                return real(path, *a, **kw)
            return call
        with mock.patch("builtins.open", spy(builtins.open)), mock.patch("io.open", spy(builtins.open)), \
                mock.patch("os.open", spy(os.open)), mock.patch("os.listdir", spy(os.listdir)), \
                mock.patch("os.scandir", spy(os.scandir)), mock.patch("os.stat", spy(os.stat)), \
                mock.patch("os.lstat", spy(os.lstat)):
            os.stat(root)
            self.assertEqual(touched, [root])           # the spy does see the folder
            touched.clear()
            shown = self.detail()
        self.assertEqual(touched, [])
        self.assertEqual({p.name: p.read_bytes() for p in self.data_dir.iterdir()
                          if p.is_file() and p.name != ".lock"}, before)
        shutil.rmtree(self.fixture_root)                # the same without the folder: it was never asked
        self.assertEqual(self.detail(), shown)


class PageCodeTest(unittest.TestCase):
    def test_the_file_names_are_last_closed_and_text_only(self):
        body = JS[JS.index("function sourceSummary(d)"):JS.index("function renderDetail(d)")]
        self.assertIn('el("details", { class: "indexed" }, el("summary", { text: "Indexed files" })', body)
        self.assertNotIn("open:", body)
        order = [body.index(x) for x in ("d.summary", "d.counts", "d.notices", "d.status", "d.may",
                                         "d.sections", "d.history", "d.files")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("innerHTML", body)
        self.assertRegex(CSS, r"\.files[^{]*\{[^}]*overflow-wrap: anywhere")


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class SourceDetailsBrowserTest(SourceCase, BrowserCase):
    play = live.LiveCoreBrowserTest.play

    SCRIPT = r"""
  if (!(await ready())) return fail("ready");
  await view("sources");
  await until(() => [...document.querySelectorAll("#view button")].some((x) => x.textContent === "Details"), 200);
  const open = [...document.querySelectorAll("#view button")].find((x) => x.textContent === "Details");
  if (!open) return fail("details button");
  open.focus(); open.click();
  if (!(await until(() => document.querySelector(".source-summary")))) return fail("summary");
  await sleep(400);
  const s = document.querySelector(".source-summary"), files = s.querySelector("details.indexed");
  const head = files.querySelector("summary"), list = files.querySelector("ul");
  const scroller = (e) => { while (e && e !== document.body) { const o = getComputedStyle(e).overflowY;
    if ((o === "auto" || o === "scroll") && e.scrollHeight > e.clientHeight + 1) return e; e = e.parentElement; } return null; };
  out.text = s.innerText; out.closed = !files.open; out.listShown = list.checkVisibility(); out.last = s.lastElementChild === files;
  out.first = s.children[1].textContent;
  head.focus(); out.focused = document.activeElement === head;
  out.tab = head.tabIndex; files.open = true; await sleep(150);
  out.names = [...list.children].map((x) => x.textContent); out.note = files.innerText;
  out.wide = [document.documentElement.scrollWidth - innerWidth, s.scrollWidth - s.clientWidth];
  out.inner = [...s.querySelectorAll("*")].filter((e) => ["auto", "scroll"].includes(getComputedStyle(e).overflowY)
    && e.scrollHeight > e.clientHeight + 1).length;       // no scroller inside the details' own
  const last = files.lastElementChild; last.scrollIntoView({ block: "end" }); await sleep(100);
  const r = last.getBoundingClientRect(); out.reached = r.top >= 0 && r.bottom <= innerHeight + 1;
  done();"""

    def test_the_summary_leads_and_the_names_wait_at_every_size(self):
        self.index()
        self.fact("Pilot running")
        self.add("Call the dean", due="2099-01-12")
        for size in ("1440,900", "1280,800", "600,900"):
            with self.subTest(size=size):
                h, _ = self.play(self.SCRIPT, size=size)
                self.assertTrue(h["first"].startswith("fixture_project is approved and enabled."), h["first"])
                self.assertIn("Pilot running", h["text"])
                self.assertIn("Call the dean", h["text"])
                self.assertEqual((h["closed"], h["listShown"], h["last"]), (True, False, True))
                self.assertNotIn("src/app.py", h["text"])
                self.assertEqual((h["focused"], h["tab"]), (True, 0))
                self.assertIn("src/app.py", h["names"])
                self.assertIn("index metadata", h["note"])
                self.assertIn("1 withheld, not named", h["note"])
                self.assertLessEqual(max(h["wide"]), 1, h["wide"])
                self.assertEqual(h["inner"], 0)
                self.assertTrue(h["reached"])
                self.assertEqual([r for r in self.requests if r.startswith("POST")], [])


if __name__ == "__main__":
    unittest.main()
