"""2026-12-10 follow-ups (Phanel: "fix all"): MRR sums what each
subscription really pays, the Brokerage welcome email no longer teaches
texting offers (Text an offer is dormant), and /pricing uses the site nav.

    python3 -m unittest tests.test_mrr_welcome_nav
"""
import os
import sqlite3
import tempfile
import unittest

_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test.db")
os.environ["OFFER_OUTPUT_DIR"] = os.path.join(_TMP, "offers")
os.makedirs(os.environ["OFFER_OUTPUT_DIR"], exist_ok=True)
os.environ["ANALYTICS_PASSWORD"] = "test-internal"
for _k in ("APIFY_API_TOKEN", "TWILIO_AUTH_TOKEN", "RESEND_API_KEY", "SENDGRID_API_KEY", "STRIPE_SECRET_KEY"):
    os.environ[_k] = ""

import app as app_module  # noqa: E402
import analytics  # noqa: E402
import subscriptions  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Macintosh) test"}


class RealMRR(unittest.TestCase):
    def setUp(self):
        subscriptions.init_db()
        # Module-level DB paths are fixed at first import (another test
        # module may have imported first), so use the module's own path.
        self.assertEqual(subscriptions.DB_PATH, analytics.DB_PATH)
        conn = sqlite3.connect(subscriptions.DB_PATH)
        conn.execute("DELETE FROM users")
        conn.commit()
        conn.close()

    def _sub(self, phone, plan, cents=None, offer=""):
        subscriptions.create_user(phone)
        subscriptions.activate_subscription(phone, "cus_x", "sub_" + phone[-4:], plan=plan,
                                            amount_cents=cents, offer=offer)

    def test_sums_recorded_amounts_and_falls_back_by_plan(self):
        self._sub("+15555550101", "brokerage", 34900)              # legacy $349, recorded
        self._sub("+15555550102", "brokerage", None, "founding")   # no Stripe key -> $99 list
        self._sub("+15555550103", "brokerage", None)               # -> $149 list
        self._sub("+15555550104", "starter", None)                 # -> $40 list
        self._sub("+15555550105", "professional", None)            # no known price
        r = analytics.get_revenue_metrics()
        self.assertEqual(r["active_subscribers"], 5)
        self.assertEqual(r["mrr"], 349 + 99 + 149 + 40)
        self.assertEqual(r["arr"], r["mrr"] * 12)
        self.assertEqual(r["estimated_subscribers"], 3)
        self.assertEqual(r["unpriced_subscribers"], 1)

    def test_no_subscribers(self):
        r = analytics.get_revenue_metrics()
        self.assertEqual((r["active_subscribers"], r["mrr"]), (0, 0))

    def test_amount_lookup_without_key_is_none(self):
        self.assertIsNone(analytics.subscription_amount_cents("sub_123"))
        self.assertIsNone(analytics.subscription_amount_cents(""))


class BrokerageWelcomeEmail(unittest.TestCase):
    def setUp(self):
        self.subject, self.body = app_module.brokerage_welcome_email(
            "Example Realty", "EXR42", "https://txtanoffer.com")

    def test_keeps_join_code_and_dashboard_link(self):
        self.assertEqual(self.subject, "Example Realty is set up on TxtAnOffer")
        self.assertIn("Your brokerage join code: EXR42", self.body)
        self.assertIn("https://txtanoffer.com/broker/dashboard/EXR42", self.body)
        self.assertIn("join code is also your dashboard link's access key", self.body)

    def test_says_what_the_plan_is_now(self):
        for line in ("https://txtanoffer.com/tc-check", "https://txtanoffer.com/tc-check/bulk",
                     "up to 200 closed files per batch", "tc@check.txtanoffer.com",
                     "kept 5 years", "Transaction Workspace"):
            self.assertIn(line, self.body)

    def test_no_text_an_offer_instructions(self):
        for gone in ("725k", "text it as a prefix", "/signup", "every offer they draft",
                     "We'll also text", "reply STOP"):
            self.assertNotIn(gone, self.body)


class PricingNav(unittest.TestCase):
    def test_pricing_uses_site_nav(self):
        html = app_module.app.test_client().get("/pricing", headers=UA).get_data(as_text=True)
        self.assertIn('<ul id="navLinks">', html)
        self.assertIn('id="navToggle"', html)
        self.assertIn('data-evt="nav_check_cta"', html)
        self.assertNotIn(">How it works</a>", html)
        self.assertNotIn("Text an offer", html.split("</nav>")[0])


if __name__ == "__main__":
    unittest.main()
