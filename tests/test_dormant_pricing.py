"""Text an offer dormant + new pricing (2026-12-10, Phanel): the public site
shows no Text an offer link, no $349 and no $40/mo; the SMS line and the
/text-an-offer page still work for existing users; a Brokerage checkout
never runs at an amount the page didn't show.

    python3 -m unittest tests.test_dormant_pricing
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

UA = {"User-Agent": "Mozilla/5.0 (Macintosh) test"}
PUBLIC = sorted(set(app_module._SITEMAP_PATHS) | {"/", "/?state=co", "/tc-check?state=co", "/contact", "/login"})


class DormantTextAnOffer(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def get(self, path):
        r = self.client.get(path, headers=UA, follow_redirects=True)
        self.assertEqual(r.status_code, 200, path)
        return r.get_data(as_text=True)

    def test_no_old_prices_or_text_offer_links_on_public_pages(self):
        for path in PUBLIC:
            html = self.get(path)
            for bad in ("$349", "$40/mo", 'href="/text-an-offer"', ">Text an offer</a>"):
                self.assertNotIn(bad, html, f"{bad} on {path}")

    def test_nav_has_no_text_an_offer(self):
        nav = app_module._site_nav()
        self.assertNotIn("Text an offer", nav)
        self.assertNotIn("/text-an-offer", nav)

    def test_text_an_offer_page_kept_but_hidden(self):
        html = self.get("/text-an-offer")
        self.assertIn('<meta name="robots" content="noindex">', html)
        self.assertNotIn("/text-an-offer", app_module._SITEMAP_PATHS)
        self.assertNotIn("text-an-offer", self.get("/sitemap.xml"))

    def test_sms_webhook_still_responds(self):
        r = self.client.post("/sms", data={"From": "+15555550100", "Body": "HELP"}, headers=UA)
        self.assertNotIn(r.status_code, (404, 405), r.status_code)
        self.assertLess(r.status_code, 500)

    def test_agent_card_only_for_sms_paywall_link(self):
        self.assertNotIn('value="starter"', self.get("/pricing"))
        self.assertIn('value="starter"', self.get("/pricing?plan=agent"))


class NewPricing(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def test_brokerage_is_149_with_founding_line(self):
        for path in ("/pricing", "/brokers", "/"):
            html = self.client.get(path, headers=UA).get_data(as_text=True)
            self.assertIn("$149", html, path)
            self.assertIn("Founding broker: $99/mo locked 12 months &middot; first 10 brokerages", html, path)

    def test_no_checkout_button_when_stripe_price_unverified(self):
        # No Stripe key in tests: neither Brokerage checkout may render; the
        # founding slot falls back to email.
        for path in ("/pricing", "/brokers"):
            html = self.client.get(path, headers=UA).get_data(as_text=True)
            self.assertNotIn('value="brokerage"', html, path)
            self.assertNotIn('value="brokerage_founding"', html, path)
            self.assertIn("mailto:support@txtanoffer.com?subject=Founding%20broker%20pricing", html, path)

    def test_founding_checkout_without_price_goes_to_email(self):
        r = self.client.post("/create-checkout-session", data={"plan": "brokerage_founding"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].startswith("mailto:support@txtanoffer.com"))

    def test_price_guard_rejects_without_key_or_price(self):
        self.assertFalse(app_module._stripe_price_matches("", 149))
        self.assertFalse(app_module._stripe_price_matches("price_x", 149))  # no API key in tests

    def test_json_ld_offers(self):
        html = self.client.get("/", headers=UA).get_data(as_text=True)
        self.assertIn('{"@type":"Offer","name":"Brokerage","price":"149","priceCurrency":"USD"}', html)
        self.assertNotIn('"name":"Agent"', html)


if __name__ == "__main__":
    unittest.main()
