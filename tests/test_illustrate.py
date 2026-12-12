"""Illustrated pages (2026-12-11): the guides and /, /tc-check, /brokers,
/pricing get mockups, a blob, serif headings and one dark band, as a
post-process (_illustrate) that may only ADD markup. These tests fail when a
template edit moves an anchor _illustrate relies on (it then silently skips
that edit in production), and when the post-process changes copy, forms or
tracking.

    python3 -m unittest tests.test_illustrate
"""
import os
import re
import tempfile
import unittest

_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test.db")
os.environ["OFFER_OUTPUT_DIR"] = os.path.join(_TMP, "offers")
os.makedirs(os.environ["OFFER_OUTPUT_DIR"], exist_ok=True)
for _k in ("APIFY_API_TOKEN", "TWILIO_AUTH_TOKEN", "RESEND_API_KEY", "SENDGRID_API_KEY"):
    os.environ[_k] = ""

import app as app_module

UA = {"User-Agent": "Mozilla/5.0 (Macintosh) test"}
PAGES = {"home": "/", "tc_check": "/tc-check", "brokers": "/brokers", "pricing": "/pricing"}


class MarketingPages(unittest.TestCase):
    def setUp(self):
        self.c = app_module.app.test_client()

    def test_every_anchor_still_matches(self):
        # _illustrate skips an edit whose anchor isn't there exactly once;
        # here that's a failure, so a moved anchor is caught before deploy.
        orig = app_module._illustrate
        seen = {}
        def spy(html, page):
            seen[page] = html
            return orig(html, page)
        app_module._illustrate = spy
        try:
            for page, path in PAGES.items():
                self.c.get(path, headers=UA)
        finally:
            app_module._illustrate = orig
        for page, cfg in app_module._IL_PAGES.items():
            for anchor, _ in cfg["edits"]:
                self.assertEqual(seen[page].count(anchor), 1, (page, anchor[:60]))

    def test_pages_carry_the_pieces(self):
        for page, path in PAGES.items():
            html = self.c.get(path, headers=UA).get_data(as_text=True)
            # one dark band per page (the homepage's is section.how, by selector)
            self.assertTrue(re.search(r'class="[^"]*\bil-band\b|section\.how\{position:relative', html), page)
            self.assertIn('class="il-blob"', html, page)
            self.assertIn("il-js", html, page)          # reveal script
            self.assertIn("prefers-reduced-motion:reduce", html, page)
            self.assertIn("Fraunces:opsz,wght@9..144,300..500", html, page)

    def test_post_process_only_adds(self):
        for page, path in PAGES.items():
            new = self.c.get(path, headers=UA).get_data(as_text=True)
            orig = app_module._illustrate
            app_module._illustrate = lambda h, p: h
            try:
                old = self.c.get(path, headers=UA).get_data(as_text=True)
            finally:
                app_module._illustrate = orig
            for pat in (r'data-evt="[^"]*"', r'<form\b.*?</form>', r'<h1\b.*?</h1>', r'action="[^"]*"',
                        r'href="/[^"]*"', r'src=[a-z_]+'):
                for m in set(re.findall(pat, old, re.S)):
                    self.assertIn(m, new, (page, m[:80]))

    def test_mockups_use_only_123_main_st(self):
        for path in list(PAGES.values()) + ["/guides/txtanoffer-vs-skyslope", "/guides/trec-20-19-errors"]:
            html = self.c.get(path, headers=UA).get_data(as_text=True)
            for stage in re.findall(r'<div class="il-stage.*?</div></div></div>', html, re.S):
                for addr in re.findall(r"\d+ [A-Z][a-z]+ (?:St|Ave|Rd|Dr|Ln)\b", stage):
                    self.assertEqual(addr, "123 Main St", path)


class Guides(unittest.TestCase):
    def test_body_h1_faq_unchanged_and_hero_present(self):
        c = app_module.app.test_client()
        for slug, g in app_module._GUIDES.items():
            html = c.get("/guides/" + slug, headers=UA).get_data(as_text=True)
            self.assertIn(g["body"], html, slug)
            self.assertIn("<h1>" + g["h1"] + "</h1>", html, slug)
            self.assertIn('class="il-stage"', html, slug)
            self.assertIn('role="img" aria-label="', html, slug)

    def test_flyer_on_comparisons_keeps_sample_cta(self):
        c = app_module.app.test_client()
        for slug in ("txtanoffer-vs-skyslope", "txtanoffer-vs-dotloop"):
            html = c.get("/guides/" + slug, headers=UA).get_data(as_text=True)
            self.assertIn('class="flyer il-card il-rv"', html)
            self.assertEqual(html.count('href="/tc-check?demo=1&amp;src=seo_' + slug + '" data-evt="guide_sample_cta"'), 2)


if __name__ == "__main__":
    unittest.main()
