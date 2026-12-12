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


class HeroScrollStory(unittest.TestCase):
    """Homepage hero story (2026-12-12): five steps on one --p (0..1). The
    final state must be the default (--p:1 in CSS), so no-JS and
    reduced-motion visitors see the finished report."""

    @classmethod
    def setUpClass(cls):
        cls.html = app_module.app.test_client().get("/", headers=UA).get_data(as_text=True)

    def test_markup_present(self):
        h = self.html
        self.assertIn('<div class="hs-track" id="heroTrack">', h)
        self.assertEqual(h.count('<i class="hs-scan"></i>'), 2)          # TX + CO paper
        self.assertIn('<span class="hs-math">85,000 + 340,000 = 425,000</span>', h)
        self.assertEqual(h.count('pathLength="1"'), 2)                    # circle draws itself
        for g in ("g1", "g2", "g3"):
            self.assertIn('class="hs-ghost %s" data-state="tx"' % g, h)
        self.assertIn('data-pages="12" data-mf="12" data-rv="4"', h)
        self.assertIn('<span class="hs-pill">16 findings: 12 must fix, 4 review &middot; Deadline sheet + calendar file</span>', h)

    def test_pill_and_counts_repeat_what_the_page_says(self):
        # the pill and the counters may only restate the proof bar's numbers
        self.assertIn("16 findings: 12 must fix, 4 review", self.html)
        self.assertIn("Deadline sheet + calendar file in every report", self.html)
        self.assertIn("Sample CBS1 report: 3 findings, 1 must fix, 2 review", self.html)

    def test_final_state_is_the_default(self):
        h = self.html
        self.assertIn(".stage{--p:1}", h)
        for cls in (".desk-stamp{--t:", ".desk-art .card{z-index:4;--t:", ".hs-status .hs-pill{",
                    ".hs-track.hs-desk .desk-art{position:sticky", ".hero.hs-clip{overflow:clip}"):
            self.assertIn(cls, h)
        js = h[h.find("var stage = document.getElementById('heroStage')"):]
        self.assertIn("prefers-reduced-motion: reduce", js[:400])        # bails before touching --p
        self.assertIn("requestAnimationFrame", js)
        self.assertIn("CSS.supports('position', 'sticky')", js)
        self.assertIn("play(.5, 3000)", js)      # desktop autoplays steps 1-3 on load
        self.assertIn("Math.max(auto, scrollP())", js)  # never runs backwards

    def test_hero_copy_and_hooks_untouched(self):
        hero = re.search(r'<section class="hero">(.*?)</section>', self.html, re.S).group(1)
        self.assertIn('<h1>Catch it <span class="h1-serif">before title does.</span></h1>', hero)
        for hook in ('data-evt="hero_cta"', 'data-evt="hero_sample"', 'data-evt="state_toggle_tx"',
                     'data-evt="state_toggle_co"', 'data-evt="hero_forward"'):
            self.assertIn(hook, hero)


class PhoneFold(unittest.TestCase):
    def test_phone_fold_rules_present(self):
        # 2026-12-12: hero CTA on screen at 375x667; spacing/sizes only
        html = app_module.app.test_client().get("/", headers=UA).get_data(as_text=True)
        block = html[html.find("@media (max-width:600px){\n    .hero{padding-top:22px}"):]
        self.assertTrue(block)
        self.assertIn(".hero h1{font-size:34px}", block[:800])   # still >= 2rem
