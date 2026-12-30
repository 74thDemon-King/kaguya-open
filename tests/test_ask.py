"""Text requests answered in layers (the future voice entry point)."""

from datetime import date

from kaguya import ask
from kaguya.projects import ProjectBook

from .test_views import TODAY, ViewCase

# "assistance" (docs/MODEL.md) says how the answer was produced: deterministic by default.
LAYERS = {"kind", "answer", "context", "details", "actions", "question", "options",
          "evidence", "assistance", "response", "speech"}


class AskCase(ViewCase):
    def setUp(self):
        super().setUp()
        self.agenda = self.add("Revised agenda", next_action="send it to the team",
                               due="2027-01-08")
        self.room = self.add("Book room", waiting_on="facilities", due="2027-01-20")
        self.projects = ProjectBook(self.policy)
        self.projects.add("Northstar", [self.source.id], "Pilot design")

    def ask(self, text, context_id=None):
        r = ask.respond(self.policy, text, context_id, on=TODAY)
        self.assertEqual(set(r), LAYERS)
        return r


class FocusTest(AskCase):
    def test_focus_answer_is_layered(self):
        for text in ("What should I focus on today?", "Kaguya, what should I work on?"):
            r = self.ask(text)
            self.assertEqual(r["kind"], "answer")
            self.assertTrue(r["answer"].startswith(
                "Focus on Revised agenda. Next: send it to the team. [notes/plan.md:"), r["answer"])
            self.assertRegex(r["answer"], r"· approved \d{4}-\d{2}-\d{2} · commitment "
                             + self.agenda.id[:8] + r"\]$")
            self.assertEqual([e["id"] for e in r["evidence"]], [self.agenda.id])
            self.assertTrue(r["context"])
            self.assertIn({"label": "Open this commitment",
                           "target": f"commitment:{self.agenda.id}"}, r["actions"])

    def test_focus_with_nothing_to_do_says_so(self):
        self.book_complete_all()
        r = self.ask("what should I focus on?")
        self.assertEqual(r["kind"], "answer")
        self.assertTrue(r["answer"].startswith("No focus suggestion"))

    def book_complete_all(self):
        from kaguya.commitments import CommitmentBook
        book = CommitmentBook(self.policy)
        book.complete(self.agenda.id, "done")
        book.complete(self.room.id, "done")


class ProjectQuestionTest(AskCase):
    def test_where_are_we_with_a_project(self):
        r = self.ask("Where are we with Northstar?")
        self.assertEqual(r["kind"], "answer")
        self.assertTrue(r["answer"].startswith(
            "Northstar (stage \u201cPilot design\u201d, set by you): 2 open \u00b7 1 overdue "
            "\u00b7 1 waiting in approved commitments. Next: send it to the team "
            "[notes/plan.md:"), r["answer"])
        self.assertIn(f"commitment {self.agenda.id[:8]}]", r["answer"])
        self.assertEqual(r["context"][0], "No approved status fact.")
        # the counts are backed by one reference per counted commitment, in details
        self.assertEqual(sorted(d.split(" [")[0] for d in r["details"]),
                         ["Counted: Book room", "Counted: Revised agenda"])
        self.assertTrue(all("· approved " in d for d in r["details"]))
        self.assertEqual(r["actions"][0]["target"],
                         f"project:{self.projects.get('Northstar').id}")
        for text in ("how is Northstar going?", "update on northstar"):
            self.assertEqual(self.ask(text)["answer"], r["answer"])

    def test_ambiguous_name_asks_one_question(self):
        self.projects.add("North notes", [self.source.id])
        r = self.ask("where are we with north?")
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual(r["question"], "Did you mean North notes or Northstar?")
        self.assertEqual([o["label"] for o in r["options"]], ["North notes", "Northstar"])

    def test_unknown_project_is_not_guessed(self):
        r = self.ask("where are we with Lantern?")
        self.assertEqual(r["answer"], "I don't know a project called \"lantern\".")
        self.assertIn("Northstar", r["context"][0])

    def test_open_project_context_gives_details(self):
        r = self.ask("open the project context for Northstar")
        self.assertTrue(any(d.startswith("Blocked: Book room") for d in r["details"]))
        self.assertTrue(any(d.startswith("Source ") for d in r["details"]))

    def test_open_relevant_project_uses_the_open_commitment(self):
        r = self.ask("open the relevant project context", context_id=self.agenda.id)
        self.assertEqual(r["kind"], "answer")
        self.assertTrue(r["answer"].startswith("Northstar"))
        r = self.ask("open the relevant project context")
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual(r["question"], "Which project?")


class ExplainTest(AskCase):
    def test_explain_this_uses_the_open_item(self):
        r = self.ask("explain this commitment", context_id=self.agenda.id)
        self.assertEqual(r["kind"], "answer")
        self.assertTrue(r["answer"].startswith("Revised agenda is "))
        self.assertIn("Next: send it to the team.", r["answer"])
        self.assertTrue(r["details"][0].startswith("From notes/plan.md:"))
        self.assertTrue(all(a["target"].startswith(f"action:{self.agenda.id}:")
                            for a in r["actions"]))

    def test_explain_without_context_asks(self):
        r = self.ask("explain this commitment")
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual(r["options"], [])

    def test_explain_by_id_or_title(self):
        self.assertTrue(self.ask(f"explain {self.room.id[:8]}")["answer"]
                        .startswith("Book room is waiting priority"))
        self.add("Book flights")
        r = self.ask("explain book")
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual(len(r["options"]), 2)


class UnknownTest(AskCase):
    def test_unmatched_requests_say_what_can_be_answered(self):
        for text in ("", "   ", "play some music", "turn on the microphone"):
            r = self.ask(text)
            self.assertEqual(r["kind"], "unknown", text)
            self.assertEqual(r["answer"], "I can't answer that yet, and I won't guess.")
            # one line, never the whole list of request types (Milestone 22)
            self.assertEqual(r["context"], [ask.UNKNOWN_HINT])
            self.assertEqual(r["response"], "refusal")
            self.assertEqual(r["actions"], [])

    def test_dates_are_injected_not_read_from_the_clock(self):
        r = ask.respond(self.policy, "what should I focus on today?", on=date(2026, 1, 1))
        self.assertEqual(r["kind"], "answer")
