"""Offline tests: no website, no CRM. Run with  .venv/bin/python -m unittest -v"""
import tempfile
import unittest
from pathlib import Path

from bellhaven import match, store


def acct(**kw):
    base = dict(account_id="A1", name="X", parent_id="", parent_name="", billing_street="1 Main St",
                billing_city="Town", billing_state="OH", billing_zip="44000", care_type="Assisted Living",
                status="Active", phone="", lifetime_revenue=0, outstanding_ar=0,
                chow_current_account="", duplicate_of_account="", note="")
    base.update(kw)
    return base


class Normalizing(unittest.TestCase):
    def test_street_abbreviations_match(self):
        self.assertEqual(match.norm_street("4850 Northwest Sylvania Avenue"), match.norm_street("4850 NW Sylvania Ave"))
        self.assertEqual(match.norm_street("3313 Wilmington Pk"), match.norm_street("3313 Wilmington Pike"))
        self.assertEqual(match.norm_street("199 Barks Road West"), match.norm_street("199 Barks Rd W"))

    def test_different_streets_do_not_match(self):
        self.assertNotEqual(match.norm_street("875 Elm St"), match.norm_street("640 Walnut Bottom Rd"))

    def test_po_box(self):
        self.assertTrue(match.is_po_box("PO Box 517"))
        self.assertTrue(match.is_po_box(""))
        self.assertFalse(match.is_po_box("3156 W Prospect Rd"))


class BillingRule(unittest.TestCase):
    def test_lock_needs_both_revenue_and_ar(self):
        self.assertTrue(match.has_billing_lock(acct(lifetime_revenue=84000, outstanding_ar=12400)))
        self.assertFalse(match.has_billing_lock(acct(lifetime_revenue=47000, outstanding_ar=0)))
        self.assertFalse(match.has_billing_lock(acct(lifetime_revenue=0, outstanding_ar=500)))


class Rerun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._db = store.DB_PATH
        store.DB_PATH = Path(self.tmp.name) / "test.db"

    def tearDown(self):
        store.DB_PATH = self._db
        self.tmp.cleanup()

    def proposal(self, note="first"):
        return {"kind": "rename", "title": "Rename X", "evidence": [], "before": {}, "location": "x",
                "ops": [{"op": "patch", "account_id": "A1", "fields": {"name": "Y", "note": note}}]}

    def test_decided_items_are_not_proposed_again(self):
        self.assertEqual(store.sync([self.proposal()], [])["new"], 1)
        key = store.proposal_key(self.proposal())
        store.decide(key, "rejected")
        # next day: same change, different note date. Must be recognised as already decided.
        counts = store.sync([self.proposal(note="second")], [])
        self.assertEqual(counts["new"], 0)
        self.assertEqual(counts["already_decided"], 1)
        self.assertEqual(store.by_status("pending"), [])

    def test_pending_items_that_disappear_go_stale(self):
        store.sync([self.proposal()], [])
        counts = store.sync([], [])
        self.assertEqual(counts["stale"], 1)


if __name__ == "__main__":
    unittest.main()
