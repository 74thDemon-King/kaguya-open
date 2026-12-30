"""Two synthetic projects for the tests that need more than one: Northstar (from
``test_planning.PlanCase``) and Cedar Archive.

Temporary fixtures only: two synthetic folders in a temporary directory. No real source, no
``~/.kaguya``, no network.
"""

from datetime import date

from kaguya import ask, automation as au
from kaguya.extraction import run_extraction
from kaguya.facts import run_facts
from kaguya.indexer import run_index
from kaguya.models import Commitment, ItemKind, QueueStatus

from .test_facts import STATUS_MD
from .test_planning import PlanCase

TODAY = date.today()
CEDAR_MD = "# Concepts\n\nGoal: a searchable catalogue of old recordings\nStatus: exploring labels\n"
PLAN_LINE = "Plan: run the second pilot in spring\n"  # line 12 of status.md when appended


class TwoProjectCase(PlanCase):
    def setUp(self):
        super().setUp()
        self.cedar_root = self.tmp / "cedar_notes"
        (self.cedar_root / "ideas").mkdir(parents=True)
        (self.cedar_root / "ideas" / "concepts.md").write_text(CEDAR_MD)
        self.cedar = self.policy.approve_source(str(self.cedar_root))
        run_index(self.policy, self.cedar.id, commit=True)
        for i in self.queue.list():
            if i.source_id == self.cedar.id and i.kind == ItemKind.FILE:
                self.queue.approve(i.id)
        self.approve_facts(self.cedar)
        self.cedar_project = self.projects.add("Cedar Archive", [self.cedar.id])
        self.goal = next(f for f in self.store.facts() if f.category == "goal"
                         and f.source_id == self.cedar.id)

    # --- helpers --------------------------------------------------------------------------

    def approve_facts(self, source=None):
        """Queue a source's facts and approve them through the Review Queue."""
        source = source or self.source
        run_facts(self.policy, source.id, commit=True)
        for i in self.queue.list():
            if i.kind == ItemKind.FACT and i.source_id == source.id \
                    and i.status == QueueStatus.PENDING:
                self.queue.approve(i.id)

    def act(self, type_, target, confirm="yes", **inputs):
        inst = au.instance_for(self.policy, type_, target, include_excluded=True)
        self.assertIsNotNone(inst, f"no {type_} for {target}")
        prepared = au.bind(inst.id, inputs)
        return au.run(self.policy, prepared, inputs, confirm)

    def state_of_data(self):
        return {p.name: p.read_bytes() for p in sorted(self.data_dir.iterdir())
                if p.is_file() and p.name != ".lock"}

    def proposed_fact(self, line=PLAN_LINE):
        """Append a line to the approved Northstar note: the fact it yields awaits review."""
        self.change_file(STATUS_MD + line)
        run_facts(self.policy, self.source.id, commit=True)
        return next(i for i in self.queue.list() if i.kind == ItemKind.FACT
                    and i.data["excerpt"] == line.rstrip("\n"))

    def stated_fact(self, line=PLAN_LINE):
        """The same, approved."""
        return self.queue.approve(self.proposed_fact(line).id)

    def ask(self, text, on=TODAY, context_id=None):
        return ask.respond(self.policy, text, context_id, on=on)

    def rules(self, text, context_id=None):
        return ask.respond_deterministic(self.policy, text, context_id, TODAY)

    def text(self, r):
        return " ".join([r["answer"]] + r["context"] + r["details"])
