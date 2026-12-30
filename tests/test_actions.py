"""The shared action layer: allowed actions and the confirmation protocol (CLI and desktop)."""

from kaguya import actions
from kaguya.actions import ActionError
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired, KaguyaError
from kaguya.models import CommitmentState as S, ItemKind, QueueStatus

from .test_commitments import CommitmentCase


class ActionCase(CommitmentCase):
    def perform(self, ref, action, inputs=None, confirm=None, kind="commitment"):
        return actions.perform(self.policy, kind, ref, action, inputs, confirm)

    def data_bytes(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                if p.is_file() and p.name != ".lock"}


class ConfirmationTest(ActionCase):
    def test_no_confirmation_changes_nothing_and_asks(self):
        before = self.data_bytes()
        r = self.perform(self.draft.id, "start")
        self.assertFalse(r.done)
        self.assertEqual(r.needs_confirmation["type"], "yes")
        self.assertIn(self.draft.id[:8], r.needs_confirmation["prompt"])
        self.assertIn("marks it in progress", r.needs_confirmation["prompt"])
        self.assertEqual(self.data_bytes(), before)

    def test_any_answer_but_yes_cancels(self):
        before = self.data_bytes()
        for answer in ("", "no", "y ", "Yes please", self.draft.id[:8]):
            r = self.perform(self.draft.id, "start", confirm=answer)
            self.assertFalse(r.done, answer)
            self.assertEqual(r.message, "Cancelled; nothing changed.")
        self.assertEqual(self.data_bytes(), before)

    def test_yes_applies_through_the_core_and_is_audited(self):
        r = self.perform(self.draft.id[:8], "start", {"reason": "today"}, confirm="yes")
        self.assertTrue(r.done)
        self.assertEqual(self.reload(self.draft).state, S.IN_PROGRESS)
        last = self.events(EventType.COMMITMENT_CHANGED)[-1]
        self.assertEqual(last.details["action"], "start")

    def test_delete_needs_the_typed_id(self):
        r = self.perform(self.draft.id, "delete")
        self.assertEqual(r.needs_confirmation["type"], actions.TYPED_ID)
        self.assertIn(f"Type {self.draft.id[:8]}", r.needs_confirmation["prompt"])
        for wrong in ("yes", "y", self.email.id[:8], ""):
            with self.assertRaises(ConfirmationRequired):
                self.perform(self.draft.id, "delete", confirm=wrong)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        refusals = [e for e in self.events(EventType.COMMITMENT_REFUSED)
                    if e.details["action"] == "delete"]
        self.assertEqual(len(refusals), 4)
        r = self.perform(self.draft.id, "delete", {"reason": "dup"}, confirm=self.draft.id[:8])
        self.assertTrue(r.done)
        self.assertEqual(self.reload(self.draft).state, S.DELETED)


class CoreRulesStillApplyTest(ActionCase):
    def test_reasons_are_enforced_by_the_core(self):
        self.book.complete(self.draft.id, "done")
        with self.assertRaises(KaguyaError):
            self.perform(self.draft.id, "reopen", {"reason": ""}, confirm="yes")
        self.assertEqual(self.reload(self.draft).state, S.COMPLETED)
        with self.assertRaises(KaguyaError):
            self.perform(self.email.id, "defer", {}, confirm="yes")
        self.assertEqual(self.reload(self.email).state, S.OPEN)

    def test_disallowed_action_is_refused_before_confirmation(self):
        before = self.data_bytes()
        for action in ("resume", "reopen", "pause", "launch"):
            with self.assertRaises(ActionError):
                self.perform(self.draft.id, action, confirm="yes")
        self.assertEqual(self.data_bytes(), before)

    def test_allowed_follows_the_lifecycle(self):
        c = self.reload(self.draft)
        self.assertEqual(actions.allowed("commitment", c),
                         ["start", "defer", "complete"] + list(actions.LIVE_ONLY) + ["delete"])
        self.book.complete(c.id, "done")
        self.assertEqual(actions.allowed("commitment", self.reload(c)), ["reopen", "delete"])
        self.book.reopen(c.id, "again")
        self.book.delete(c.id, confirmed=True)
        self.assertEqual(actions.allowed("commitment", self.reload(c)), [])

    def test_actions_work_while_secretary_mode_is_paused(self):
        self.policy.set_secretary_mode(False)
        r = self.perform(self.draft.id, "edit", {"due": "2027-02-01", "reason": "moved"},
                         confirm="yes")
        self.assertTrue(r.done)
        self.assertEqual(self.reload(self.draft).due, "2027-02-01")


class QueueAndSystemTest(ActionCase):
    def bare_deadline(self):
        return next(i for i in self.candidates() if not i.data.get("next_action")
                    and i.status == QueueStatus.PENDING)

    def test_candidate_without_next_action_needs_one(self):
        item = self.bare_deadline()
        approve = next(a for a in actions.describe("queue", item) if a["action"] == "approve")
        self.assertTrue(approve["inputs"][0]["required"])
        with self.assertRaises(KaguyaError):
            self.perform(item.id, "approve", {}, confirm="yes", kind="queue")
        r = self.perform(item.id, "approve", {"next_action": "book a slot"}, confirm="yes",
                         kind="queue")
        self.assertTrue(r.done)
        self.assertIn("saved as commitment", r.message)

    def test_reject_and_defer_need_yes(self):
        items = [i for i in self.store.queue_items() if i.status == QueueStatus.PENDING]
        a, b = items[0], items[1]
        self.assertFalse(self.perform(a.id, "reject", confirm="no", kind="queue").done)
        self.assertTrue(self.perform(a.id, "reject", confirm="yes", kind="queue").done)
        self.assertTrue(self.perform(b.id, "defer", confirm="yes", kind="queue").done)
        status = {i.id: i.status for i in self.store.queue_items()}
        self.assertEqual((status[a.id], status[b.id]),
                         (QueueStatus.REJECTED, QueueStatus.DEFERRED))
        b_now = next(i for i in self.store.queue_items() if i.id == b.id)
        self.assertEqual(actions.allowed("queue", b_now), ["approve", "reject"])

    def test_closed_queue_items_offer_nothing(self):
        item = next(i for i in self.store.queue_items() if i.kind == ItemKind.FILE
                    and i.status == QueueStatus.APPROVED)
        self.assertEqual(actions.allowed("queue", item), [])

    def test_secretary_mode_toggle_is_confirmed(self):
        self.policy.set_secretary_mode(False)
        r = self.perform("", "secretary_on", kind="system")
        self.assertFalse(r.done)
        self.assertFalse(self.policy.secretary_mode)
        with self.assertRaises(ActionError):
            self.perform("", "secretary_off", confirm="yes", kind="system")
        self.assertTrue(self.perform("", "secretary_on", confirm="yes", kind="system").done)
        self.assertTrue(self.policy.secretary_mode)
        kinds = [e.event_type for e in self.events()]
        self.assertEqual(kinds[-1], EventType.ACTION_COMPLETED)  # through the dispatcher
        self.assertEqual(kinds[-2], EventType.SECRETARY_MODE_ON)
