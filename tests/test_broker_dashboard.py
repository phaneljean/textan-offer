"""Brokerage dashboard redesign (2026-12-10): light sage team dashboard at
/broker/dashboard/<join_code>. The join code alone still shows only
roster-level numbers; file-level views (needs attention, per-agent
activity, the executed-contract archive) need a signed-in session for
that same brokerage. No SMS drafting UI, honest empty states.

    python3 -m unittest tests.test_broker_dashboard
"""
import os
import tempfile
import unittest

_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test.db")
os.environ["OFFER_OUTPUT_DIR"] = os.path.join(_TMP, "offers")
os.makedirs(os.environ["OFFER_OUTPUT_DIR"], exist_ok=True)
os.environ["ANALYTICS_PASSWORD"] = "test-internal"
for _k in ("APIFY_API_TOKEN", "TWILIO_AUTH_TOKEN", "RESEND_API_KEY", "SENDGRID_API_KEY"):
    os.environ[_k] = ""

import app as app_module  # noqa: E402
import archive  # noqa: E402
import broker_auth  # noqa: E402
import brokerages  # noqa: E402

BLOCKER = {"recognized": True, "property": {"address": "456 Oak Ave", "city": "Austin", "county": "Travis"},
           "issues": [{"severity": "blocker", "key": "closing_date_invalid", "message": "Closing date is not a real date"}]}


def _result(address, blockers):
    return {"recognized": True, "property": {"address": address},
            "issues": [{"severity": "blocker", "key": "header_address_blank", "message": "Page header address blank"}] * blockers}


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = brokerages.create_brokerage("Sage Test Realty", tc_email="tc@sage-test.example")
        bid = cls.b["id"]
        # 123 Main St: must-fix, then a corrected file came in -> cleared.
        cls.old = archive.save_file(bid, b"%PDF-1 a", "main-v1.pdf", "forward", "agent1@sage-test.example", _result("123 Main St", 2))
        cls.fix = archive.save_file(bid, b"%PDF-1 b", "main-v2.pdf", "forward", "agent1@sage-test.example", _result("123 Main St", 0))
        cls.open = archive.save_file(bid, b"%PDF-1 c", "oak.pdf", "forward", "agent2@sage-test.example", BLOCKER)
        archive.save_file(bid, b"%PDF-1 d", "scan.pdf", "upload", "tc@sage-test.example", None)
        cls.empty = brokerages.create_brokerage("Empty Test Realty", tc_email="tc@empty-test.example")
        cls.founding = brokerages.create_brokerage("Founding Test Realty", tc_email="tc@f-test.example", plan_offer="founding")

    def _client(self, brokerage=None, email=None):
        c = app_module.app.test_client()
        if brokerage:
            c.set_cookie(broker_auth.COOKIE, broker_auth.session_value(brokerage["id"], email))
        return c

    def _get(self, c, code, q=""):
        r = c.get(f"/broker/dashboard/{code}" + (f"?q={q}" if q else ""))
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def test_unknown_code_404(self):
        self.assertEqual(self._client().get("/broker/dashboard/NOPE0000").status_code, 404)

    def test_code_alone_shows_no_file_level_data(self):
        html = self._get(self._client(), self.b["join_code"])
        self.assertIn("Sage Test Realty", html)
        self.assertIn(self.b["join_code"], html)
        self.assertIn("Copy invite", html)
        self.assertIn("tc@check.txtanoffer.com", html)
        self.assertIn('href="/broker/login"', html)
        for secret in ("456 Oak Ave", "123 Main St</strong>", "agent2@sage-test.example", "oak.pdf",
                       "/broker/archive/file/", "Contracts archived", "tc@sage-test.example"):
            self.assertNotIn(secret, html)

    def test_other_brokerage_session_gets_code_view_only(self):
        c = self._client(self.empty, "tc@empty-test.example")
        html = self._get(c, self.b["join_code"])
        self.assertNotIn("456 Oak Ave", html)
        self.assertNotIn("/broker/archive/file/", html)

    def test_signed_in_needs_attention_and_stats(self):
        html = self._get(self._client(self.b, "tc@sage-test.example"), self.b["join_code"])
        att = html[html.index('id="attention"'):html.index('id="inv-h"')]
        self.assertIn("456 Oak Ave", att)
        self.assertIn("agent2@sage-test.example", att)
        self.assertIn("Closing date is not a real date", att)
        self.assertIn(f"/broker/archive/file/{self.open['id']}", att)
        self.assertNotIn("123 Main St", att)  # cleared by the newer clean file
        self.assertIn("<div class='stat-num'>1</div><div class='stat-label'>Files with open must-fix items", html)
        self.assertIn("<div class='stat-num'>4</div><div class='stat-label'>Contracts archived", html)
        self.assertIn("<div class='stat-num'>2</div><div class='stat-label'>Agents on roster", html)
        self.assertIn("Files checked this month", html)
        self.assertIn('href="/broker/archive/export.zip"', html)
        self.assertIn("Dashboard</a>", html)  # signed-in tabs

    def test_roster_excludes_office_email_and_counts_open(self):
        html = self._get(self._client(self.b, "tc@sage-test.example"), self.b["join_code"])
        roster = html[html.index('id="roster"'):html.index('id="archive"')]
        self.assertIn("agent1@sage-test.example", roster)
        self.assertIn("agent2@sage-test.example", roster)
        self.assertNotIn("tc@sage-test.example", roster)
        self.assertIn("1 open", roster)
        # Most open issues first.
        self.assertLess(roster.index("agent2@"), roster.index("agent1@"))

    def test_archive_search(self):
        html = self._get(self._client(self.b, "tc@sage-test.example"), self.b["join_code"], q="Oak")
        arch = html[html.index('id="archive"'):]
        self.assertIn("456 Oak Ave", arch)
        self.assertNotIn("main-v1.pdf", arch)

    def test_no_sms_ui(self):
        for c in (self._client(), self._client(self.b, "tc@sage-test.example")):
            html = self._get(c, self.b["join_code"])
            for sms in ("Offers drafted", "texting", "[offer]", "(833)", "Text an offer", "Earlier offer"):
                self.assertNotIn(sms, html)

    def test_empty_state(self):
        html = self._get(self._client(self.empty, "tc@empty-test.example"), self.empty["join_code"])
        self.assertNotIn("class='stats'", html)  # no fake zeros
        self.assertIn("No agents on your roster yet.", html)
        self.assertIn("No files yet.", html)
        self.assertIn(f"/tc-check/bulk?code={self.empty['join_code']}", html)
        self.assertIn("No contracts archived yet.", html)

    def test_plan_label(self):
        self.assertIn("Founding Broker plan", self._get(self._client(), self.founding["join_code"]))
        self.assertIn(">Brokerage plan<", self._get(self._client(), self.empty["join_code"]))

    def test_existing_routes_and_access(self):
        c = self._client()
        self.assertEqual(c.get(f"/broker/dashboard/{self.b['join_code']}/archive.zip").status_code, 200)
        self.assertEqual(c.get("/broker/archive").status_code, 302)
        self.assertEqual(c.get(f"/broker/archive/file/{self.open['id']}").status_code, 302)
        self.assertEqual(c.get("/broker/archive/export.zip").status_code, 302)
        self.assertEqual(self._client(self.empty, "tc@empty-test.example").get(f"/broker/archive/file/{self.open['id']}").status_code, 404)
        html = self._client(self.b, "tc@sage-test.example").get("/broker/archive").get_data(as_text=True)
        self.assertIn("contract archive.", html)
        self.assertNotIn("Drafts created in TxtAnOffer", html)
        login = c.get("/broker/login").get_data(as_text=True)
        self.assertIn('<nav class="nav">', login)
        self.assertIn("Email me a sign-in link", login)

    def test_bulk_prefill(self):
        html = self._client().get("/tc-check/bulk?code=ab12<x>").get_data(as_text=True)
        self.assertIn('value="AB12X"', html)

    def test_open_must_fix_unit(self):
        files = archive.list_files(self.b["id"])
        self.assertEqual([f["id"] for f in archive.open_must_fix(files)], [self.open["id"]])


if __name__ == "__main__":
    unittest.main()
