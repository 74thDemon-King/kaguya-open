"""Pure extraction rules: no files, no store."""

import unittest

from kaguya.extraction import LABEL, extract_candidates, find_date


def one(line):
    found = extract_candidates(line + "\n")
    return found[0] if found else None


class CheckboxTest(unittest.TestCase):
    def test_unchecked_boxes_are_tasks(self):
        for line in ("- [ ] Draft introduction", "* [ ] Draft introduction",
                     "+ [ ] Draft introduction", "1. [ ] Draft introduction",
                     "    - [ ] Draft introduction"):
            with self.subTest(line=line):
                c = one(line)
                self.assertEqual((c.rule, c.candidate_type, c.title),
                                 ("checkbox", "task", "Draft introduction"))
                self.assertEqual(c.next_action, "Draft introduction")

    def test_checked_boxes_are_never_candidates(self):
        for line in ("- [x] Pick topic", "- [X] Pick topic", "* [x] TODO: pick topic",
                     "- [x] I will pick a topic"):
            with self.subTest(line=line):
                self.assertIsNone(one(line))

    def test_malformed_boxes_are_ignored(self):
        for line in ("[ ] no bullet", "- [] empty", "- [ ]", "- [-] cancelled"):
            with self.subTest(line=line):
                self.assertIsNone(one(line))


class MarkerTest(unittest.TestCase):
    def test_all_supported_markers(self):
        cases = {
            "TODO: email tutor": "marker:todo",
            "FIXME: broken link in notes": "marker:fixme",
            "NEXT: outline section 2": "marker:next",
            "Next step: outline section 2": "marker:next step",
            "next step: outline section 2": "marker:next step",
            "Action: send agenda": "marker:action",
            "Follow up: ask about word count": "marker:follow up",
            "Follow-up: ask about word count": "marker:follow up",
            "- TODO: email tutor": "marker:todo",
            "**TODO:** email tutor": "marker:todo",
            "**Next step:** outline section 2": "marker:next step",
        }
        for line, rule in cases.items():
            with self.subTest(line=line):
                c = one(line)
                self.assertIsNotNone(c)
                self.assertEqual((c.rule, c.candidate_type), (rule, "task"))
                self.assertNotIn(":", c.title.split()[0])

    def test_markers_must_start_the_line_and_have_a_colon(self):
        for line in ("Remember the TODO: list", "todo: lowercase", "TODO email tutor",
                     "next: lowercase next", "Actions: plural", "TODO:"):
            with self.subTest(line=line):
                self.assertIsNone(one(line))


class DeadlineTest(unittest.TestCase):
    def test_deadline_markers(self):
        cases = {
            "Deadline: 2027-01-10": ("deadline:deadline", "2027-01-10"),
            "Due: 14/02/2027": ("deadline:due", "2027-02-14"),
            "Submit by: 3 March 2027": ("deadline:submit by", "2027-03-03"),
            "Before: March 3, 2027 renew passport": ("deadline:before", "2027-03-03"),
            "On 12 January 2027 present draft": ("deadline:on", "2027-01-12"),
            "- On 2027-01-12: dentist": ("deadline:on", "2027-01-12"),
        }
        for line, (rule, due) in cases.items():
            with self.subTest(line=line):
                c = one(line)
                self.assertEqual((c.rule, c.candidate_type, c.due), (rule, "deadline", due))
                self.assertEqual(c.next_action, "")  # owner must supply one

    def test_deadline_without_parseable_date_keeps_text(self):
        c = one("Due: Friday")
        self.assertEqual((c.rule, c.due, c.date_text), ("deadline:due", None, None))
        c = one("Deadline: 12 Jan")
        self.assertEqual((c.due, c.date_text, c.date_note), (None, "12 Jan", "no year given; not parsed"))

    def test_before_and_on_need_a_date(self):
        for line in ("Before: the redesign looked cluttered", "On the other hand, prose.",
                     "On Monday we talked", "On 3 occasions it failed"):
            with self.subTest(line=line):
                self.assertIsNone(one(line))


class DateParsingTest(unittest.TestCase):
    def test_valid_dates(self):
        cases = {
            "2027-01-10": "2027-01-10",
            "10/01/2027": "2027-01-10",
            "3.4.2027": "2027-04-03",
            "03-04-2027": "2027-04-03",
            "10 January 2027": "2027-01-10",
            "10th Jan 2027": "2027-01-10",
            "January 10, 2027": "2027-01-10",
            "Sept 3rd 2027": "2027-09-03",
            "29/02/2028": "2028-02-29",
        }
        for text, iso in cases.items():
            with self.subTest(text=text):
                self.assertEqual(find_date(f"due {text} please").iso, iso)

    def test_invalid_and_unsafe_dates_are_not_guessed(self):
        cases = {
            "2027-02-30": "invalid date; not parsed",
            "31/02/2027": "invalid date; not parsed",
            "29/02/2027": "invalid date; not parsed",
            "13/13/2027": "invalid date; not parsed",
            "12 Jan": "no year given; not parsed",
            "March 3": "no year given; not parsed",
        }
        for text, note in cases.items():
            with self.subTest(text=text):
                found = find_date(text)
                self.assertIsNone(found.iso)
                self.assertEqual(found.note, note)
        for text in ("03/04/27", "version 1.2.3", "call 555-1234", "page 10"):
            with self.subTest(text=text):
                self.assertIsNone(find_date(text))

    def test_first_date_in_a_task_becomes_due(self):
        c = one("- [ ] Draft intro by 2027-01-10, review on 2027-01-20")
        self.assertEqual((c.due, c.date_text), ("2027-01-10", "2027-01-10"))


class OwnershipTest(unittest.TestCase):
    def test_first_person_phrases_are_self_owned(self):
        for phrase in ("will", "need to", "must"):
            with self.subTest(phrase=phrase):
                c = one(f"I {phrase} send the slides to Priya")
                self.assertEqual((c.rule, c.candidate_type), (f"ownership:i {phrase}", "commitment"))
                self.assertEqual((c.owner, c.owner_basis), ("self", "first-person phrase"))
                self.assertEqual(c.title, "send the slides to Priya")

    def test_owner_field(self):
        c = one("- [ ] Book venue (Owner: Sam Patel)")
        self.assertEqual((c.title, c.owner, c.owner_basis), ("Book venue", "Sam Patel", "Owner: field"))
        c = one("TODO: book venue — Owner: me")
        self.assertEqual((c.title, c.owner), ("book venue", "self"))

    def test_unassigned_tasks_are_not_given_to_the_owner(self):
        for line in ("- [ ] Book venue", "TODO: book venue", "Deadline: 2027-01-10"):
            with self.subTest(line=line):
                c = one(line)
                self.assertIsNone(c.owner)
                self.assertEqual(c.owner_basis, "unassigned")

    def test_other_people_and_prose_are_not_commitments(self):
        for line in ("We will meet later.", "You must read this.", "Then I will go home.",
                     "The club secretary will decide.", "I'll be there", "i will lowercase",
                     "Owner: Sam", "It was a good day and I need to rest."):
            with self.subTest(line=line):
                self.assertIsNone(one(line))


class DocumentTest(unittest.TestCase):
    TEXT = (
        "---\n"                          # 1  front matter
        "todo: not a task\n"             # 2
        "---\n"                          # 3
        "# Plan\n"                       # 4
        "Some ordinary prose here.\n"    # 5
        "- [ ] Draft intro\n"            # 6
        "```\n"                          # 7
        "TODO: inside a code fence\n"    # 8
        "```\n"                          # 9
        "    TODO: indented code\n"      # 10
        "TODO: email tutor  \n"          # 11
    )

    def test_line_numbers_text_and_skipped_blocks(self):
        found = extract_candidates(self.TEXT)
        self.assertEqual([c.line for c in found], [6, 11])
        self.assertEqual(found[1].source_text, "TODO: email tutor  ")
        for c in found:
            self.assertEqual((c.status, c.label), ("proposed", LABEL))
            self.assertIn("not an approved commitment", c.label)

    def test_one_candidate_per_line_with_precedence(self):
        c = one("- [ ] TODO: I will submit Deadline: 2027-01-10")
        self.assertEqual(c.rule, "checkbox")
        self.assertEqual(c.due, "2027-01-10")
        self.assertEqual(len(extract_candidates("- [ ] TODO: x\n")), 1)

    def test_confidence_is_fixed_per_rule(self):
        self.assertEqual(one("- [ ] a").confidence, 0.9)
        self.assertEqual(one("TODO: a").confidence, 0.8)
        self.assertEqual(one("Due: 2027-01-01").confidence, 0.7)
        self.assertEqual(one("I will a").confidence, 0.6)

    def test_long_titles_are_truncated_but_text_kept(self):
        line = "TODO: " + "word " * 60
        c = one(line)
        self.assertLessEqual(len(c.title), 120)
        self.assertEqual(c.source_text, line)
