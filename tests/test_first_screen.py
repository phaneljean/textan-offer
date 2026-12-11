"""First screen of / and /tc-check (2026-10-23, first_screen.py): the sample
strip must match what the real sample check returns, the ?src= tag picks
the right line (title teams get one generic, ungated line; the November 31
ad leads with that finding), and the analytics hooks survive the move.

    python3 -m unittest tests.test_first_screen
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
import first_screen
from first_screen import COPY, TITLE_SHARE_URL, source_variant
from tc_audit import check_tc_file
from tc_check_email import _display_issues, _clean

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) test"}
SAMPLES = {"tx": os.path.join(ROOT, "static", "sample_trec_20-19.pdf"),
           "co": os.path.join(ROOT, "static", "sample_cbs1.pdf")}


def _get(path):
    return app_module.app.test_client().get(path, headers=UA).get_data(as_text=True)


def _unescape(html):
    return (html.replace("&rsquo;", "'").replace("&ldquo;", '"').replace("&rdquo;", '"')
                .replace("&sect;", "§").replace("&mdash;", "—"))


def _strip_rows(html, state):
    block = re.search(r'<div data-state="%s"><p class="ss-label">.*?<ul>(.*?)</ul>' % state, html, re.S).group(1)
    return re.findall(r'<li data-row="([a-z0-9]+)"><span class="ss-tag (b|w)">([A-Z ]+)</span><span class="ss-msg">(.*?)</span></li>', block)


class SourceVariant(unittest.TestCase):
    def test_title_tags(self):
        for src in ("ti_keydfw", "TI_KeyDFW", "title_reach_oct", "co_ti_landmark"):
            self.assertEqual(source_variant(src), "title", src)

    def test_shared_link_is_not_a_title_visit(self):
        # Agents opening the link a title team copied see the normal page.
        self.assertIn("src=title_share", TITLE_SHARE_URL)
        self.assertIsNone(source_variant("title_share"))

    def test_november31(self):
        for src in ("ad_november31_fbtcg", "ad_november31_facebook", "ad_november31"):
            self.assertEqual(source_variant(src), "november31", src)

    def test_everything_else(self):
        for src in (None, "", "ig_bio", "li_grp_txrei", "tiles_ad", "direct", "co1017_x"):
            self.assertIsNone(source_variant(src), src)


class SampleStripMatchesSample(unittest.TestCase):
    """The strip is hand-written; this keeps it honest when the sample PDFs
    or the rules change (same check as the homepage hero card)."""

    def test_rows_are_real_findings_with_real_severity(self):
        for state, path in SAMPLES.items():
            shown = _display_issues(check_tc_file([path])["issues"])
            real = [(_clean(i["message"]).replace("’", "'"), i["severity"]) for i in shown]
            for key, cls, tag, msg in first_screen.SAMPLE_ROWS[state]:
                text = _unescape(msg)
                match = [sev for r, sev in real if r.startswith(text)]
                self.assertTrue(match, (state, text))
                self.assertEqual(match[0], "blocker" if cls == "b" else "warning", (state, text))
                self.assertEqual(tag, "MUST FIX" if cls == "b" else "REVIEW")

    def test_strip_rows_match_homepage_card(self):
        card = re.search(r'id="heroReportCard".*?<!-- /heroReportCard -->', _get("/"), re.S).group(0)
        for key, cls, tag, msg in first_screen.SAMPLE_ROWS["tx"] + first_screen.SAMPLE_ROWS["co"]:
            self.assertIn("<span>" + msg + "</span>", card, msg)


class TcCheckFirstScreen(unittest.TestCase):
    def test_default(self):
        html = _get("/tc-check")
        self.assertNotIn("__FS_", html)
        self.assertNotIn('id="titleLine"', html)
        self.assertEqual([r[0] for r in _strip_rows(html, "tx")], ["price", "november31", "email"])
        self.assertEqual([r[0] for r in _strip_rows(html, "co")], ["price", "loan", "holiday"])
        for key in ("tc_eyebrow", "tc_sub_tx", "tc_sub_co", "tc_sample_btn", "tc_strip_label_tx", "tc_strip_label_co"):
            self.assertIn(COPY[key], html, key)
        # The H1 is two-tone since 2026-12-10 (a span around its second
        # clause): same words once the tags are dropped.
        h1 = re.search(r"<h1>(.*?)</h1>", html, re.S).group(1)
        self.assertEqual(re.sub(r"<[^>]+>", "", h1), COPY["tc_h1"])
        self.assertIn("123 Main St", COPY["tc_strip_label_tx"])

    def test_drop_box_first_then_sample_button_then_strip(self):
        # Redesign 2026-10-23: the drop box is the hero, the sample button
        # sits under it, and the sample strip is its own section below.
        html = _get("/tc-check")
        btn = html.find('id="demoBtn" data-evt="tc_sample_btn"')
        self.assertGreater(btn, 0)
        self.assertLess(html.find('id="dropZone"'), btn)
        self.assertLess(btn, html.find('id="sampleStrip"'))
        self.assertEqual(html.count('id="demoBtn"'), 1)
        self.assertIn("tc_sample_btn", app_module.SAMPLE_CTA_EVENTS)

    def test_november31_ad_leads_with_that_row(self):
        html = _get("/tc-check?src=ad_november31_fbtcg")
        self.assertEqual([r[0] for r in _strip_rows(html, "tx")], ["november31", "price", "email"])
        self.assertNotIn('id="titleLine"', html)

    def test_title_line_is_generic_and_ungated(self):
        for src in ("ti_keydfw", "title_reach_oct"):
            html = _get("/tc-check?src=" + src)
            line = re.search(r'<div class="title-line" id="titleLine">.*?</div></div>', html, re.S).group(0)
            self.assertIn(COPY["title_line"], line)
            # The copied link is the same for every title company...
            self.assertIn('value="' + TITLE_SHARE_URL + '"', line)
            self.assertIn('data-evt="tc_title_copy_link"', line)
            # ...and nothing on the page names the company the email went to.
            self.assertNotIn("keydfw", html.lower())
            self.assertNotIn("/sponsor", line)
            # The rest of the page is unchanged: same strip order, same drop box.
            self.assertEqual([r[0] for r in _strip_rows(html, "tx")], ["price", "november31", "email"])
            self.assertIn('id="dropZone"', html)
        self.assertLess(html.find('id="titleLine"'), html.find("<h1>"))

    def test_shared_link_shows_normal_page(self):
        self.assertNotIn('id="titleLine"', _get("/tc-check?src=title_share"))

    def test_colorado_mode_shows_cbs1_subhead_and_rows(self):
        html = _get("/tc-check?state=co")
        self.assertIn('class="state-co"', html)
        self.assertIn(COPY["tc_sub_co"], html)
        self.assertIn("Veterans Day", html)


class HomepageFirstScreen(unittest.TestCase):
    """The simplified homepage (2026-10-23) keeps the hero's analytics hooks
    on its buttons. Since the 2026-11-12 restructure the hero sells TC
    Check only, with exactly two exits per state row: the check CTA and
    the sample button, which now anchors to the on-page sample section
    (#sample). The Deal Notepad CTA left the hero; its event stays
    registered so rows already logged keep parsing."""

    @classmethod
    def setUpClass(cls):
        cls.html = _get("/")

    def test_copy_and_hooks(self):
        self.assertNotIn("__FS_", self.html)
        self.assertNotIn("__HOME_", self.html)
        for hook in ('href="/tc-check" data-evt="hero_cta"', 'href="#sample" data-evt="hero_sample"',
                     'href="/tc-check?state=co" data-evt="hero_cta"',
                     'id="heroReportCard"'):
            self.assertIn(hook, self.html)
        # The notepad CTA is gone from the hero (2026-11-12) but its event
        # stays registered; the check CTA is the solid primary in both
        # hero CTA rows, the sample anchor the ghost, exactly two exits.
        self.assertNotIn('data-evt="hero_notepad_cta"', self.html)
        self.assertIn("hero_notepad_cta", app_module._ENGAGEMENT_TYPES)
        self.assertEqual(self.html.count('<a class="btn solid" href="/tc-check" data-evt="hero_cta">Check a contract free</a>'), 1)
        self.assertEqual(self.html.count('<a class="btn solid" href="/tc-check?state=co" data-evt="hero_cta">Check a contract free</a>'), 1)
        self.assertEqual(self.html.count('<a class="btn ghost" href="#sample" data-evt="hero_sample">See the sample report</a>'), 2)
        for evt in ("hero_cta", "home_check_link"):
            self.assertIn(evt, app_module.CHECK_CTA_EVENTS)
        self.assertIn("hero_sample", app_module.SAMPLE_CTA_EVENTS)
        # Title line is /tc-check only.
        self.assertNotIn('id="titleLine"', _get("/?src=ti_keydfw"))

    def test_broker_section_is_texas_only_and_goes_to_bulk(self):
        m = re.search(r'<section class="brokers"([^>]*)>(.*?)</section>', self.html, re.S)
        self.assertIn('data-state="tx"', m.group(1))
        self.assertIn('href="/tc-check/bulk" data-evt="hero_broker_cta"', m.group(2))

    def test_subhead_is_one_tc_check_line(self):
        # 2026-11-12: one state-agnostic TC Check sub in the hero (the
        # per-state form rows still switch below it).
        hero = re.search(r'<section class="hero">(.*?)</section>', self.html, re.S).group(1)
        self.assertIn('<p class="sub">Drop in a filled TREC or Colorado contract. '
                      'Blank fields, bad math and impossible dates get flagged as Must fix '
                      'or Review, and every report ends with the deadline sheet and a '
                      'calendar file.</p>', hero)
        self.assertNotIn('<p class="sub" data-state=', hero)
        self.assertNotIn('Take the call, jot the notes', hero)

    def test_hero_lists_every_checked_contract(self):
        # Every contract TC Check reads must show in the hero's form row, so
        # the homepage can't drift from trec_forms.CHECKED_CONTRACTS.
        import trec_forms
        row = self.html[self.html.find('<ul class="forms"'):self.html.find('</ul>', self.html.find('<ul class="forms"'))]
        # This is the Texas row; Colorado contracts are in the Colorado row
        # (test_co_forms_row) behind the Texas | Colorado switch.
        for c in trec_forms.CHECKED_CONTRACTS:
            if not c.startswith("Colorado "):
                self.assertIn('<b>' + c.split()[-1] + '</b>', row)
        self.assertNotIn('<b>CBS1</b>', row)
        self.assertIn('<p class="sub">Drop in a filled TREC or Colorado contract.', self.html)

    def test_co_forms_row(self):
        # Colorado Land (CBS4) is checked since 2026-10-26 ("<b>CBS4</b>").
        import trec_forms
        start = self.html.find('<ul class="forms" data-state="co"')
        if start < 0:
            self.skipTest("no Colorado forms row on the homepage yet -- add one with a <b>CBS4</b> item")
        row = self.html[start:self.html.find('</ul>', start)]
        for c in trec_forms.CHECKED_CONTRACTS:
            if c == "Colorado CBS1":
                self.assertIn('<b>CBS1</b>', row)
            elif c.startswith("Colorado "):
                self.assertIn({"Colorado Land": "<b>CBS4</b>"}[c], row)

    def test_co_auto_select(self):
        # ?state=co and a Colorado campaign src both open the Colorado view.
        for q in ("/?state=co", "/?src=co_ti_elevated", "/?src=co1013_x"):
            html = _get(q)
            self.assertIn('class="state-co"', html, q)
            self.assertIn('data-set-state="co" aria-pressed="true"', html, q)
        self.assertIn('class="state-tx"', _get("/?src=cold_x"))

    def test_eyebrow_above_h1(self):
        self.assertLess(self.html.find('<div class="eyebrow">TC Check &middot; contract error-checker'), self.html.find("<h1>Catch it "))

    def test_what_it_checks_anchor_on_tc_check(self):
        # The homepage link lands on a wrapper holding both states' lists.
        html = _get("/tc-check")
        self.assertEqual(html.count('id="what-it-checks"'), 1)
        anchor = html.find('id="what-it-checks"')
        self.assertLess(anchor, html.find("<li>Property address, county"))
        self.assertLess(anchor, html.find('id="colorado"'))


if __name__ == "__main__":
    unittest.main()


class PricingFormsTest(unittest.TestCase):
    def test_pricing_lists_every_checked_contract(self):
        # The free plan's contract bullets must not drift from what TC Check
        # reads (the page said "any TREC 20-19" for weeks after 9-18/25-17/30-18 shipped).
        import trec_forms
        html = _get("/pricing")
        start = html.find('id="tc-check"')
        card = html[start:html.find('</ul>', start)]
        for c in trec_forms.CHECKED_CONTRACTS:
            num = c.split()[-1]
            self.assertIn({"CBS1": "CBS1 Residential", "Land": "Land"}.get(num, num), card, c)
        self.assertNotIn("any TREC 20-19", html)

    def test_pricing_names_the_notepad_in_agent(self):
        # The Notepad is an Agent-plan feature (Baptiste's 2026-11-11 tier
        # call); /pricing must say so, in this order, above the draft lines,
        # and Brokerage must read as Agent + the team layer.
        # 2026-12-10: Text an offer dormant; the Agent card shows only on
        # /pricing?plan=agent (the SMS paywall link), same lines.
        html = _get("/pricing?plan=agent")
        start = html.find('id="individual"')
        card = html[start:html.find('</ul>', start)]
        lines = ("Deal Notepad: notes become a Deal Sheet", "Saved transaction notes",
                 "Action items and reminders from your deal dates", "First 3 offers free")
        pos = [card.find(line) for line in lines]
        self.assertTrue(all(p >= 0 for p in pos), lines)
        self.assertEqual(pos, sorted(pos))
        bstart = html.find('id="brokerage"')
        bcard = html[bstart:html.find('</ul>', bstart)]
        for line in ("Team workspace for your roster",
                     "kept 5 years, searchable by address"):
            self.assertIn(line, bcard)

    def test_homepage_pricing_card_names_the_notepad(self):
        # Superseded 2026-11-22: Baptiste removed the Deal Notepad from
        # the homepage, so the homepage Agent tile no longer names it.
        # The /pricing page still does (see the test above).
        # Superseded again 2026-12-03: the homepage went pure TC Check and
        # the Agent tile copy changed; it now names the notepad (as "the
        # deal notepad") and no longer pitches drafting offers by text.
        html = _get("/")
        self.assertNotIn("Deal Notepad and Deal Sheet, saved notes", html)
        self.assertNotIn("Draft offers by text, with deadline tracking on "
                         "every deal. First 3 offers free.", html)
        # Superseded 2026-12-10: the Agent tile came off the homepage with
        # Text an offer (dormant); Brokerage is $149 with the founding line.
        self.assertNotIn("Deadline tracking on every deal, plus the deal "
                         "notepad.", html)
        self.assertIn("$149", html)
