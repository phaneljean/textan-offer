"""
analytics.py — Track key conversion metrics
"""
import re
import sqlite3
import os
import hmac
from datetime import datetime, timedelta
from flask import request, has_request_context

DB_PATH = os.environ.get("DATABASE_PATH", "subscriptions.db")

# Lets the site owner exclude their own testing from every metric on
# /analytics -- deliberately NOT an IP allowlist: home wifi, phone LTE, a
# coffee shop, a VPN all give a different IP, so a fixed IP list needs
# constant upkeep and silently stops working the moment it's stale. A
# cookie survives all of that; it just needs setting once per browser/
# device via app.py's /internal-mode route. Reuses ANALYTICS_PASSWORD --
# the same secret already needed to view /analytics at all -- rather than
# adding a second one to manage.
_INTERNAL_COOKIE = "ta_internal"

# Every "check a file" button or link on the site, one data-evt name per
# placement so /analytics can say which one got the click. Until 2026-10-13
# the funnel's "Clicked 'Check a file'" column counted hero_cta alone (the
# homepage hero button), so the nav button on every page, the second homepage
# button and anyone landing straight on /tc-check never showed up and the
# column read ~0. The older names stay in this list so earlier days still
# count the same clicks they always did.
CHECK_CTA_EVENTS = (
    "hero_cta", "path_self_cta", "guide_check_cta", "states_tx_check", "states_co_check", "tc_own_file_cta",
    # Added 2026-10-13
    "nav_check_cta", "home_check_cta", "home_tryit_cta", "home_check_link", "footer_check_link",
    "pricing_check_cta", "hub_check_cta", "trust_check_link", "brokers_single_check_cta", "archive_check_link", "nav_check_link",
    "tool_check_cta",  # /tools/colorado-deadlines, 2026-10-13
    # Added 2026-11-30: the forward-by-email path promoted on the homepage
    # hero (hero_forward) and on /tc-check above the fold (tc_forward).
    # Analytics showed visitors reaching the drop box on phones and not
    # completing; a mailto forward is a check start the same way an
    # upload is, so it counts in the same column.
    "hero_forward", "tc_forward",
)
# Opening a sample report rather than running your own file. hero_sample is
# the original; the rest were added 2026-10-13. The server-side
# tc_check_demo_used event still counts actual sample runs.
SAMPLE_CTA_EVENTS = ("hero_sample", "hero_card", "home_sample_btn", "tc_sample_btn", "hub_sample_cta", "guide_sample_cta")
# "Book a free 15-min file check" (Calendly, 2026-10-14), one name per page.
# The placement within a page is in the link's utm_content, which Calendly
# shows on the booking; report emails carry no data-evt (no JS in email), so
# their bookings only show up there (utm_content=report_email).
BOOK_CALL_EVENTS = ("book_call_home", "book_call_tccheck", "book_call_brokers", "book_call_hub")
# "Saw drop box" fires on load on /tc-check (the box is above the fold), so
# it can't separate interest from arrival. This one needs a hand on it:
# clicking/tapping the box, dragging a file over the page, or focusing the
# email field under it.
DROPZONE_INTERACT_EVENT = "dropzone_interact"


def _is_internal_traffic() -> bool:
    if not has_request_context():
        return False
    secret = os.environ.get("ANALYTICS_PASSWORD", "")
    if not secret:
        return False
    return hmac.compare_digest(request.cookies.get(_INTERNAL_COOKIE, ""), secret)


def init_analytics_tables():
    """Create analytics tables"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS internal_visitors (
            visitor TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            phone TEXT,
            metadata TEXT,
            created_at TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()

def set_internal_visitor(visitor: str, internal: bool):
    """Remembers (or forgets) a browser's ta_vid as the owner's own. The
    ta_internal cookie already stops NEW events from that browser; this
    also lets get_daily_funnel()/get_top_referrers() drop page views it
    logged BEFORE /internal-mode was opened there."""
    conn = sqlite3.connect(DB_PATH)
    if internal:
        conn.execute("INSERT OR IGNORE INTO internal_visitors (visitor, created_at) VALUES (?, ?)",
                     (visitor, datetime.utcnow().isoformat()))
    else:
        conn.execute("DELETE FROM internal_visitors WHERE visitor = ?", (visitor,))
    conn.commit()
    conn.close()


def _internal_visitor_ids() -> set:
    conn = sqlite3.connect(DB_PATH)
    try:
        return {r[0] for r in conn.execute("SELECT visitor FROM internal_visitors")}
    finally:
        conn.close()


def is_self_sender(email: str) -> bool:
    """Phanel's own address, or any @txtanoffer.com sender (support@ via
    Gmail "send as", the intake itself). The ta_internal cookie can't see
    an email forward, so this is the self-filter for that path. Reuses
    real_upload_alert's hashed list rather than a raw ADMIN_SENDER_EMAILS:
    the repo is public, and it already covers pejeanbaptiste@ and jovebull396@."""
    from real_upload_alert import is_internal_email
    e = (email or "").strip().lower()
    domain = e.rpartition("@")[2]
    return is_internal_email(e) or domain == "txtanoffer.com" or domain.endswith(".txtanoffer.com")


def _is_outside_email_check(metadata: dict) -> bool:
    """A forwarded file from someone other than Phanel. Junk senders never
    get here (they're 'tc_check_email_rejected'); a forward with no PDF
    attached isn't a file tried."""
    return (metadata.get("source") == "email" and metadata.get("reason") != "no_pdf"
            and not is_self_sender(metadata.get("sender")))


def _self_visitor_ids(rows) -> set:
    """internal_visitors plus any browser that ran a web check under one of
    Phanel's own emails (opted in before /internal-mode was set on it).
    rows: (event_type, metadata dict) pairs already loaded by the caller."""
    ids = _internal_visitor_ids()
    for event_type, m in rows:
        if event_type == "tc_check" and m.get("visitor") and is_self_sender(m.get("sender")):
            ids.add(m["visitor"])
    return ids


# --- Email security scanners (2026-10-19) -----------------------------------
# Mail gateways (Microsoft Defender, Proofpoint, Mimecast, VirusTotal...)
# open every link in a message the moment it's delivered, often in a real
# headless Chrome that runs the page's JS. On 10-19, 15 title cold emails went
# out 4:52-4:58 PM CT and ti_*/co_ti_* visits hit /tc-check 4:54-4:59 across
# nearly every recipient at once, "Real browser" and "saw drop box" (it's above
# the fold, so it fires on load) -- "Cold email: 22 real visitors", most of
# them scanners. These rules only ever reclassify a browser that did nothing
# past loading the page and seeing the drop box (_did_more_than_look): one
# click, upload, sample, booking, 10s stay or second page and it counts as a
# person no matter what its user agent or referrer says.

# Current stable major versions. NEEDS BUMPING as browsers release (Chrome
# and Edge every ~4 weeks, Firefox every ~4 weeks): if these go stale, real
# visitors on the newest release start reading as scanners. Checked
# 2026-10-19 at chromiumdash.appspot.com (Chrome 155), edgeupdates.microsoft.com
# (Edge 152) and product-details.mozilla.org (Firefox 158). Note: Chrome 147,
# 148 and 154 seen on 10-19 are real, recent versions -- not fakes.
CURRENT_STABLE_MAJOR = {"chrome": 155, "edge": 152, "firefox": 158}
# How far past stable a version may be before it's treated as made up. Beta /
# Dev / Canary run 1-2 ahead; 3 leaves room for a few weeks of stale constants.
FUTURE_VERSION_SLACK = 3
# Fetchers that identify themselves. Not added to app.py's _BOT_UA_RE on
# purpose: their page_view is still logged, so a cold email's "it was
# delivered" signal survives. They never run JS, so they were never counted
# as real; this just labels them.
_SCANNER_UA_RE = re.compile(r"appengine-google|virustotal|barracuda|mimecast|proofpoint|safelinks|scanner", re.I)
# Referrer hosts (as stored by track_page_view: hostname, "www." stripped) of
# link-rewriting/link-protection services. Matched on the host or any parent
# domain, so *.safelinks.protection.outlook.com and protect-us.mimecast.com count.
SCANNER_REFERRER_DOMAINS = (
    "edgepilot.com",                       # link.edgepilot.com, seen 10-19
    "safelinks.protection.outlook.com",    # Microsoft Defender Safe Links
    "urldefense.com", "urldefense.proofpoint.com", "proofpoint.com",
    "mimecast.com",
    "cudasvc.com", "barracuda.com",        # Barracuda (linkprotect.cudasvc.com)
    "secure-web.cisco.com", "iphmx.com",   # Cisco Secure Email
    "clicktime.symantec.com", "messagelabs.com",
    "protection.sophos.com", "trendmicro.com", "fortinet.net", "fortiguard.com",
    "emailprotection.link", "linkscan.io", "virustotal.com",
)
# Burst rule: this many distinct browsers on one cold-email campaign inside
# this window, none doing more than look, is a gateway opening the message.
BURST_MIN_BROWSERS = 3
BURST_WINDOW = timedelta(minutes=5)
# Beacons that only prove the page loaded in something that runs JS.
_LOOK_ONLY_EVENTS = {"", "js_ok", "dropzone_seen"}


def _did_more_than_look(p: dict) -> bool:
    """Any sign of a hand on the page. These browsers are never scanners."""
    return bool(p["acted"] or (p["events"] - _LOOK_ONLY_EVENTS) or len(p["pages"]) > 1)


def scanner_ua_reason(ua: str) -> str:
    """Why this user agent can't be a person's browser, or "".
    - a self-identified fetcher (AppEngine-Google / virustotalcloud...)
    - a Chrome/Edge/Firefox major more than FUTURE_VERSION_SLACK past stable
    - legacy "Edge/12-18" (EdgeHTML, retired 2021, always shipped with
      Chrome/39-70) next to a modern Chrome -- a known scanner fingerprint,
      e.g. "Chrome/125.0 ... Edge/12.246"."""
    ua = ua or ""
    if _SCANNER_UA_RE.search(ua):
        return "scanner user agent"
    chrome = re.search(r"Chrome/(\d+)", ua)
    legacy_edge = re.search(r"\bEdge/(\d+)", ua)
    if legacy_edge and chrome and int(legacy_edge.group(1)) < 79 and int(chrome.group(1)) >= 80:
        return "fake Edge/" + legacy_edge.group(1) + " + Chrome/" + chrome.group(1)
    for name, pattern in (("chrome", r"Chrome/(\d+)"), ("edge", r"\bEdg/(\d+)"), ("firefox", r"Firefox/(\d+)")):
        m = re.search(pattern, ua)
        if m and int(m.group(1)) > CURRENT_STABLE_MAJOR[name] + FUTURE_VERSION_SLACK:
            return f"{name.capitalize()} {m.group(1)} doesn't exist yet"
    return ""


def scanner_referrer_reason(host: str) -> str:
    """The referrer host if it's a link-protection service, else ""."""
    host = (host or "").lower().strip(".")
    for d in SCANNER_REFERRER_DOMAINS:
        if host == d or host.endswith("." + d):
            return "via " + host
    return ""


def _campaign_of(src: str) -> str:
    """ti_keydfw -> ti, co_ti_elevated -> co_ti, d1013_spyglass -> d1013:
    the tag minus its recipient part, so one send to many firms groups."""
    return src.rsplit("_", 1)[0] if "_" in src else src


def find_scanners(rows, exclude: set = frozenset()) -> dict:
    """{visitor: reason} for browsers that look like email security scanners.
    rows: (event_type, metadata dict, created_at) for the window, any event
    types; page_view rows are required to classify a browser at all (a
    beacon-only browser has no UA/referrer/source to judge). exclude:
    Phanel's own browsers, which mustn't help form a burst either."""
    prof = {}
    for event_type, m, created_at in rows:
        v = m.get("visitor") or ""
        if not v or v in exclude:
            continue
        p = prof.setdefault(v, {"first": None, "src": None, "ua": "", "referrers": set(), "pages": set(),
                                "events": set(), "acted": False})
        if event_type == "page_view":
            if p["first"] is None or created_at < p["first"]:
                p["first"], p["src"] = created_at, m.get("source") or "direct"
            p["ua"] = p["ua"] or m.get("ua") or ""
            p["referrers"].add(m.get("referrer") or "")
            p["pages"].add(m.get("page") or "?")
        elif event_type == "page_engagement":
            p["events"].add(m.get("type") or "")
        elif event_type in ("tc_check_attempted", "tc_check_demo_used", "tc_check"):
            p["acted"] = True
    looked = {v: p for v, p in prof.items() if p["first"] and not _did_more_than_look(p)}

    out = {}
    for v, p in looked.items():
        reason = scanner_ua_reason(p["ua"]) or next(filter(None, map(scanner_referrer_reason, sorted(p["referrers"]))), "")
        if reason:
            out[v] = reason
    # Burst: cold-email tags only. A LinkedIn/Facebook post can genuinely send
    # three people in five minutes; a cold email goes to one person per tag.
    groups = {}
    for v, p in looked.items():
        if _channel_for_source(p["src"]) == "Cold email":
            groups.setdefault(_campaign_of(p["src"].lower()), []).append((datetime.fromisoformat(p["first"]), v))
    for campaign, hits in groups.items():
        hits.sort()
        for i, (start, _) in enumerate(hits):
            window = [v for t, v in hits[i:] if t - start <= BURST_WINDOW]
            if len(window) >= BURST_MIN_BROWSERS:
                for v in window:
                    out.setdefault(v, f"burst: {len(window)} browsers on {campaign}_* within {BURST_WINDOW.seconds // 60} min")
    return out


def get_headline(days: int = 7) -> dict:
    """The numbers at the top of /analytics (2026-10-14): did a real
    outside person try TC Check, and did anyone get that far at all.
    Unique browsers that ran the page's JS; unique browsers that clicked
    any check CTA; unique browsers that clicked a "book a call" link
    (BOOK_CALL_EVENTS); files from outside people (web attempts from a
    non-internal browser + forwards from a non-self sender)."""
    import json
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(DB_PATH)
    try:
        raw = conn.execute("""SELECT event_type, metadata, created_at FROM events WHERE created_at > ? AND event_type IN
                              ('page_view', 'page_engagement', 'tc_check_attempted', 'tc_check_demo_used', 'tc_check')
                              ORDER BY created_at""", (cutoff,)).fetchall()
    finally:
        conn.close()
    timed = [(t, json.loads(m) if m else {}, c) for t, m, c in raw]
    rows = [(t, m) for t, m, _ in timed]
    own = _self_visitor_ids(rows)
    # Email security scanners aren't visitors (2026-10-19, see find_scanners).
    scanners = find_scanners(timed, exclude=own)
    real, clicked, booked = set(), set(), set()
    web = email = 0
    for event_type, m in rows:
        v = m.get("visitor") or ""
        if event_type == "page_engagement":
            if v and v not in own and v not in scanners:
                real.add(v)
                if m.get("type") in CHECK_CTA_EVENTS:
                    clicked.add(v)
                elif m.get("type") in BOOK_CALL_EVENTS:
                    booked.add(v)
        elif event_type == "tc_check_attempted":
            if v not in own:
                web += 1
        elif event_type == "tc_check" and _is_outside_email_check(m):
            email += 1
    return {"days": days, "real_visitors": len(real), "clicked_check": len(clicked), "clicked_book_call": len(booked),
            "outside_files": web + email, "outside_web": web, "outside_email": email}


def track_event(event_type: str, phone: str = None, metadata: dict = None):
    """Track an analytics event. Silently a no-op for the site owner's own
    browser once flagged via /internal-mode -- see _is_internal_traffic().
    Every metric on /analytics is built from this one table, so this single
    chokepoint is enough to keep owner testing out of all of them."""
    if _is_internal_traffic():
        return
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()

    import json
    metadata_json = json.dumps(metadata) if metadata else None

    cursor.execute("""
        INSERT INTO events (event_type, phone, metadata, created_at)
        VALUES (?, ?, ?, ?)
    """, (event_type, phone, metadata_json, now))

    conn.commit()
    conn.close()

def get_conversion_metrics(days: int = 30) -> dict:
    """Get conversion funnel metrics for last N days"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()

    # Total signups
    cursor.execute("""
        SELECT COUNT(DISTINCT phone)
        FROM events
        WHERE event_type = 'offer_generated'
        AND created_at > ?
    """, (cutoff,))
    signups = cursor.fetchone()[0]

    # Trial completions
    cursor.execute("""
        SELECT COUNT(DISTINCT phone)
        FROM events
        WHERE event_type = 'trial_completed'
        AND created_at > ?
    """, (cutoff,))
    trial_completions = cursor.fetchone()[0]

    # Conversions
    cursor.execute("""
        SELECT COUNT(DISTINCT phone)
        FROM events
        WHERE event_type = 'subscription_created'
        AND created_at > ?
    """, (cutoff,))
    conversions = cursor.fetchone()[0]

    # Total offers
    cursor.execute("""
        SELECT COUNT(*)
        FROM events
        WHERE event_type = 'offer_generated'
        AND created_at > ?
    """, (cutoff,))
    total_offers = cursor.fetchone()[0]

    # Hit paywall
    cursor.execute("""
        SELECT COUNT(DISTINCT phone)
        FROM events
        WHERE event_type = 'limit_reached'
        AND created_at > ?
    """, (cutoff,))
    hit_paywall = cursor.fetchone()[0]

    conn.close()

    # Calculate rates
    trial_activation_rate = (trial_completions / signups * 100) if signups > 0 else 0
    paywall_to_paid = (conversions / hit_paywall * 100) if hit_paywall > 0 else 0
    overall_conversion = (conversions / signups * 100) if signups > 0 else 0

    return {
        "period_days": days,
        "signups": signups,
        "trial_completions": trial_completions,
        "hit_paywall": hit_paywall,
        "conversions": conversions,
        "total_offers": total_offers,
        "trial_activation_rate": round(trial_activation_rate, 1),
        "paywall_to_paid_rate": round(paywall_to_paid, 1),
        "overall_conversion_rate": round(overall_conversion, 1),
        "avg_offers_per_user": round(total_offers / signups, 1) if signups > 0 else 0,
    }

# Public list prices, cents/month, used only when a subscription's real
# Stripe amount is unknown (no Stripe key, or Stripe unreachable). The
# Professional plan's price isn't recorded anywhere in code, so it has no
# fallback: such a sub counts as "unpriced", never as a guessed number.
_FALLBACK_PLAN_CENTS = {"starter": 4000, "brokerage": 14900}
_FOUNDING_CENTS = 9900


def subscription_amount_cents(subscription_id: str):
    """What Stripe charges this subscription per month, in cents: the sum
    of its items' unit_amount x quantity, monthly Prices only. None when it
    can't be read (no key, no id, API error, non-monthly price)."""
    if not subscription_id:
        return None
    try:
        import stripe
        if not stripe.api_key:
            return None
        sub = stripe.Subscription.retrieve(subscription_id)
        total = 0
        for item in sub["items"]["data"]:
            price = item["price"]
            if (price.get("recurring") or {}).get("interval") != "month" or price.get("unit_amount") is None:
                return None
            total += int(price["unit_amount"]) * int(item.get("quantity") or 1)
        return total
    except Exception as e:
        print(f"[MRR] subscription amount lookup failed for {subscription_id}: {e}")
        return None


def get_revenue_metrics() -> dict:
    """MRR from what each active subscription really pays (2026-12-10; it
    was active_subs x $49 for every plan). Per sub: the amount recorded at
    checkout; else Stripe's live amount (then saved, so old subs -- e.g.
    legacy $349 Brokerage -- backfill once); else the plan's list price,
    counted in "estimated_subscribers"; Professional with no known amount
    is left out of MRR and counted in "unpriced_subscribers"."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT phone, plan, stripe_subscription_id, plan_amount_cents, plan_offer
            FROM users WHERE is_subscribed = 1
        """)
        rows = cursor.fetchall()
    except sqlite3.OperationalError:
        # Pre-migration DB (no amount columns yet): every sub is unknown.
        cursor.execute("SELECT phone, plan, stripe_subscription_id, NULL, NULL FROM users WHERE is_subscribed = 1")
        rows = cursor.fetchall()

    total_cents = 0
    estimated = unpriced = 0
    for phone, plan, sub_id, cents, offer in rows:
        if cents is None:
            cents = subscription_amount_cents(sub_id)
            if cents is not None:
                try:
                    cursor.execute("UPDATE users SET plan_amount_cents = ? WHERE phone = ?", (cents, phone))
                except sqlite3.OperationalError:
                    pass
        if cents is None:
            if plan == "brokerage" and offer == "founding":
                cents = _FOUNDING_CENTS
            else:
                cents = _FALLBACK_PLAN_CENTS.get(plan or "starter")
            if cents is None:
                unpriced += 1
                continue
            estimated += 1
        total_cents += cents
    conn.commit()
    conn.close()

    mrr = round(total_cents / 100)
    return {
        "active_subscribers": len(rows),
        "mrr": mrr,
        "arr": mrr * 12,
        "estimated_subscribers": estimated,
        "unpriced_subscribers": unpriced,
    }

PWA_EVENT_TYPES = ("pwa_install_accepted", "pwa_installed", "pwa_standalone_launch")


def get_recent_pwa_events(limit: int = 50) -> list:
    """Recent PWA install events (2026-11-11) for the /analytics "App
    installs" list: who installed the app, which signal fired, and when.
    The events ride the page_engagement rows (metadata.type carries the
    signal); phone is the events-table phone, set only when the beacon
    came from a signature-verified dashboard/notepad link -- public-page
    standalone launches have phone=None."""
    import json
    conn = sqlite3.connect(DB_PATH)
    try:
        raw = conn.execute("""
            SELECT phone, metadata, created_at FROM events
            WHERE event_type = 'page_engagement'
            ORDER BY created_at DESC LIMIT 1000
        """).fetchall()
    finally:
        conn.close()
    out = []
    for phone, metadata, created_at in raw:
        try:
            m = json.loads(metadata) if metadata else {}
        except ValueError:
            m = {}
        if m.get("type") in PWA_EVENT_TYPES:
            out.append({"phone": phone, "type": m.get("type"),
                        "page": m.get("page") or "", "device": m.get("device") or "",
                        "created_at": created_at})
            if len(out) >= limit:
                break
    return out


def get_recent_sms(limit: int = 50) -> list:
    """Get recent SMS activity"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT phone, metadata, created_at
        FROM events
        WHERE event_type = 'sms_received'
        ORDER BY created_at DESC
        LIMIT ?
    """, (limit,))

    rows = cursor.fetchall()
    conn.close()

    import json
    results = []
    for row in rows:
        metadata = json.loads(row[1]) if row[1] else {}
        results.append({
            "phone": row[0],
            "body": metadata.get("body", ""),
            "created_at": row[2]
        })

    return results

def get_recent_sms_failures(limit: int = 20) -> list:
    """Get recent outbound SMS send failures (e.g. Twilio A2P 10DLC blocks)."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT phone, metadata, created_at
        FROM events
        WHERE event_type = 'sms_send_failed'
        ORDER BY created_at DESC
        LIMIT ?
    """, (limit,))

    rows = cursor.fetchall()
    conn.close()

    import json
    results = []
    for row in rows:
        metadata = json.loads(row[1]) if row[1] else {}
        results.append({
            "phone": row[0],
            "error": metadata.get("error", ""),
            "body": metadata.get("body", ""),
            "created_at": row[2]
        })

    return results

def get_last_blocked_state(phone: str, hours: int = 72):
    """Most recent state a phone's offer was blocked for (see
    other_state_block_message in app.py), so a WAITLIST reply can be
    attributed to a specific state instead of just a bare signup. Only
    looks back `hours` so a reply days later after trying a real Texas
    address isn't mis-attributed to a stale block."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'blocked_other_state' AND phone = ? AND created_at > ?
        ORDER BY created_at DESC LIMIT 1
    """, (phone, cutoff))
    row = cursor.fetchone()
    conn.close()
    if not row or not row[0]:
        return None
    import json
    return json.loads(row[0]).get("state")

def get_landing_visits_by_source(days: int = 30) -> list:
    """Raw homepage-visit counts grouped by ?src= attribution, regardless of
    whether the visitor ever signed up. Signups-by-source alone can't tell
    "nobody opened the link" apart from "people opened it and left" -- both
    look like silence. This answers that: a nonzero count here with zero
    matching signups means the link IS being clicked, just not converting;
    a zero count means the messages aren't being opened/clicked at all."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'landing_visit' AND created_at > ?
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    counts = {}
    for row in rows:
        metadata = json.loads(row[0]) if row[0] else {}
        source = metadata.get("source") or "direct"
        counts[source] = counts.get(source, 0) + 1

    return sorted(
        [{"source": source, "count": count} for source, count in counts.items()],
        key=lambda r: -r["count"]
    )

def get_daily_funnel(days: int = 14) -> list:
    """One row per UTC day, newest first: visitors -> widget attempts ->
    recognized files, plus email intake. Added 2026-10-02: every other
    metric on /analytics is a 30-day or 24h total, so "when did traffic
    stop?" had no answer. Visitors come from 'page_view' (every non-bot
    load of / and /tc-check, tagged or not -- unlike 'landing_visit',
    which only fires on ?src= links); days before page_view existed show
    0 visitors, not missing data. Every day in the window gets a row, so a
    dead day reads as an explicit row of zeros instead of a gap.
    2026-10-14: attempts, email checks and emails captured drop Phanel's
    own browsers/addresses (see is_self_sender); tried_sample = clicked a
    sample link or ran the sample, unique browsers."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT event_type, metadata, created_at, phone FROM events
        WHERE created_at > ? AND event_type IN
            ('page_view', 'page_engagement', 'tc_check_attempted', 'tc_check_demo_used', 'tc_check', 'tc_check_email_captured', 'tc_check_email_rejected')
    """, (cutoff,))
    import json
    rows = [(t, json.loads(m) if m else {}, c, ph) for t, m, c, ph in cursor.fetchall()]
    conn.close()

    today = datetime.utcnow().date()
    by_day = {}
    for i in range(days):
        d = (today - timedelta(days=i)).isoformat()
        by_day[d] = {"date": d, "visitors": set(), "mobile": set(), "js_ok": set(), "hero_cta": set(), "hero_sample": set(),
                     "dropzone_seen": set(), "stay_10s": set(), "check_cta": set(), "sample_cta": set(),
                     "dropzone_interact": set(), "tried_sample": set(), "views": 0, "attempts": 0, "demos": 0,
                     "recognized": 0, "emails_captured": 0, "email_checks": 0, "email_junk": 0}
    # Phanel's browsers, including one that ran a web check under his own
    # email before /internal-mode was set on it (2026-10-14).
    internal = _self_visitor_ids([(t, m) for t, m, _, _ in rows])
    # "Real visitors" (js_ok) leaves out email scanners (2026-10-19).
    scanners = find_scanners([(t, m, c) for t, m, c, _ in rows], exclude=internal)
    for event_type, metadata, created_at, phone in rows:
        day = by_day.get(created_at[:10])
        if day is None:
            continue
        if event_type in ("page_view", "page_engagement", "tc_check_attempted", "tc_check_demo_used") \
                and metadata.get("visitor") in internal:
            continue
        if event_type == "page_view":
            day["views"] += 1
            day["visitors"].add(metadata.get("visitor") or "")
            if metadata.get("device") == "mobile":
                day["mobile"].add(metadata.get("visitor") or "")
        elif event_type == "page_engagement":
            key = metadata.get("type")
            vid = metadata.get("visitor") or ""
            if key in ("js_ok", "dropzone_seen") and vid in scanners:
                pass
            elif key in ("js_ok", "hero_cta", "hero_sample", "dropzone_seen", "stay_10s", "dropzone_interact"):
                day[key].add(vid)
            # Unique browsers that clicked ANY check / sample CTA that day.
            if key in CHECK_CTA_EVENTS:
                day["check_cta"].add(vid)
            if key in SAMPLE_CTA_EVENTS:
                day["sample_cta"].add(vid)
                day["tried_sample"].add(vid)
        elif event_type == "tc_check_attempted":
            day["attempts"] += 1
        elif event_type == "tc_check_demo_used":
            day["demos"] += 1
            # Clicked a sample link OR ran the sample, same as the channel table.
            day["tried_sample"].add(metadata.get("visitor") or "demo-" + created_at)
        elif event_type == "tc_check_email_rejected":
            day["email_junk"] += 1
        elif event_type == "tc_check_email_captured":
            if not is_self_sender(phone):
                day["emails_captured"] += 1
        elif event_type == "tc_check":
            if metadata.get("source") == "email":
                # Real senders only (2026-10-14): Phanel's own forwards and
                # no-PDF emails were padding this column.
                if _is_outside_email_check(metadata):
                    day["email_checks"] += 1
            elif metadata.get("recognized"):
                day["recognized"] += 1

    result = []
    for d in sorted(by_day, reverse=True):
        day = by_day[d]
        for key in ("visitors", "mobile", "js_ok", "hero_cta", "hero_sample", "dropzone_seen", "stay_10s",
                    "check_cta", "sample_cta", "dropzone_interact", "tried_sample"):
            day[key] = len(day[key])
        result.append(day)
    return result


def get_recent_visitors(hours: int = 48, limit: int = 150, source_prefix: str = "") -> list:
    """One row per visitor (ta_vid) seen in the last `hours`, newest first:
    pages loaded, referrer, ?src=, device, user agent (logged from
    2026-10-07), and which engagement beacons fired. Added 2026-10-07 so
    "who were today's visitors?" can be answered row by row instead of
    guessed from daily totals. Bots and link scanners don't keep cookies,
    so each of their hits shows up as a separate one-page visitor with no
    "real browser" -- that pattern is the tell. source_prefix (added
    2026-10-13) keeps only visitors whose ?src= starts with it, so "were the
    ti_* title-outreach hits people or mail scanners?" can be answered from
    their user agents over a longer window than 48h."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
    cursor.execute("""
        SELECT event_type, metadata, created_at FROM events
        WHERE created_at > ? AND event_type IN ('page_view', 'page_engagement', 'tc_check_attempted', 'tc_check_demo_used')
        ORDER BY created_at
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    internal = _internal_visitor_ids()
    timed = [(t, json.loads(m) if m else {}, c) for t, m, c in rows]
    # Labeled, not hidden (2026-10-19): a scanner hit on a cold-email tag
    # still shows the email was delivered.
    scanners = find_scanners(timed, exclude=internal)
    visitors = {}
    for event_type, metadata, created_at in timed:
        vid = metadata.get("visitor") or ""
        if not vid or vid in internal:
            continue
        # A file that reached /v1/tc/check (or the sample run) shows in the
        # visitor's row, added 2026-10-26: without it a row reading "used drop
        # box" couldn't say whether an upload followed.
        if event_type in ("tc_check_attempted", "tc_check_demo_used"):
            if vid in visitors:
                visitors[vid]["events"].add("upload_reached_server" if event_type == "tc_check_attempted" else "sample_ran")
            continue
        v = visitors.setdefault(vid, {"visitor": vid, "first": created_at, "last": created_at, "pages": {},
                                      "referrers": set(), "sources": set(), "devices": set(), "ua": "", "events": set(),
                                      "scanner": scanners.get(vid, "")})
        v["last"] = created_at
        if event_type == "page_view":
            page = metadata.get("page") or "?"
            v["pages"][page] = v["pages"].get(page, 0) + 1
            v["referrers"].add(metadata.get("referrer") or "(none)")
            v["sources"].add(metadata.get("source") or "direct")
            v["devices"].add(metadata.get("device") or "?")
            if metadata.get("ua") and not v["ua"]:
                v["ua"] = metadata["ua"]
        else:
            v["events"].add(metadata.get("type") or "")
    if source_prefix:
        visitors = {k: v for k, v in visitors.items() if any(s.startswith(source_prefix) for s in v["sources"])}
    result = sorted(visitors.values(), key=lambda v: v["first"], reverse=True)[:limit]
    for v in result:
        for key in ("referrers", "sources", "devices"):
            v[key] = sorted(v[key])
    return result


def _channel_for_source(src: str) -> str:
    """Rolls ?src= tags up to the channel they were posted on, so LinkedIn
    vs Facebook vs Instagram vs cold email can be compared in one table.
    Tag conventions from ~/txtanoffer-team (RULES.md rule 10); anything that
    doesn't match lands in "other" rather than being guessed."""
    s = (src or "direct").lower()
    if s == "direct":
        return "direct (no tag)"
    if s.startswith(("li_", "linkedin")) or "linkedin" in s:
        return "LinkedIn"
    if s.startswith("fb_") or re.search(r"(^|_)fb", s) or "facebook" in s:
        return "Facebook"
    if s.startswith("ig_") or "instagram" in s:
        return "Instagram"
    if s.startswith("seo_"):
        return "Search (guides)"
    # Footer link on offers emailed to the listing agent (integrations.py
    # OFFER_EMAIL_FOOTER, 2026-10-25) -- product-driven, not outreach.
    if s.startswith("offer_email"):
        return "Offer emails"
    # co_ti_* = the Colorado title batch (title_reach_tx_co_2026-10-19.md).
    if (s.startswith(("ti_", "co_ti_", "title_reach", "tc_check_reach", "zillow_broker_reach", "direct_reach", "apollo"))
            or re.match(r"(d|co)\d{4}_", s)):
        return "Cold email"
    return "other"


def get_engagement_by_source(days: int = 30) -> dict:
    """Per ?src= tag (and rolled up per channel): real humans, not landings.
    Added 2026-10-13 because the landing-visit table counts every link
    scanner and preview fetch, so "83 LinkedIn landings, 0 files" couldn't
    say whether any of those 83 were people. Each browser (ta_vid) is
    credited to the src on its FIRST page view in the window. Columns are
    unique browsers: ran the page's JS, stayed 10s+, clicked any check CTA,
    tried the sample (clicked a sample link or ran it), uploaded a file."""
    import json
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(DB_PATH)
    try:
        raw = conn.execute("""SELECT event_type, metadata, created_at FROM events WHERE created_at > ? AND event_type IN
                               ('page_view', 'page_engagement', 'tc_check_attempted', 'tc_check_demo_used')
                               ORDER BY created_at""", (cutoff,)).fetchall()
    finally:
        conn.close()
    internal = _internal_visitor_ids()
    timed = [(t, json.loads(m) if m else {}, c) for t, m, c in raw]
    # Scanners are left out of "real" and counted on their own (2026-10-19):
    # on a cold-email tag a scanner hit still says the email was delivered.
    scanners = find_scanners(timed, exclude=internal)
    src_of, loads = {}, {}
    real, stayed, checked, sampled, uploaded = set(), set(), set(), set(), set()
    for event_type, m, _ in timed:
        v = m.get("visitor") or ""
        if v in internal:
            continue
        if event_type == "page_view":
            src = m.get("source") or "direct"
            loads[src] = loads.get(src, 0) + 1
            if v:
                src_of.setdefault(v, src)
            continue
        if not v:
            continue
        if event_type == "tc_check_attempted":
            uploaded.add(v)
        elif event_type == "tc_check_demo_used":
            sampled.add(v)
        else:
            t = m.get("type") or ""
            # Any beacon proves the page's JS ran (js_ok only exists from 10-06).
            if v not in scanners:
                real.add(v)
            if t == "stay_10s":
                stayed.add(v)
            if t in CHECK_CTA_EVENTS:
                checked.add(v)
            if t in SAMPLE_CTA_EVENTS:
                sampled.add(v)

    def _row(key, who, page_loads):
        return {"key": key, "loads": page_loads, "real": len(who & real), "stayed": len(who & stayed),
                "checked": len(who & checked), "sampled": len(who & sampled), "uploaded": len(who & uploaded),
                "scanners": len(who & scanned)}

    scanned = set(scanners)
    by_src, by_channel, channel_loads = {}, {}, {}
    for v, src in src_of.items():
        by_src.setdefault(src, set()).add(v)
        by_channel.setdefault(_channel_for_source(src), set()).add(v)
    for src, n in loads.items():
        ch = _channel_for_source(src)
        channel_loads[ch] = channel_loads.get(ch, 0) + n
        by_src.setdefault(src, set())
        by_channel.setdefault(ch, set())
    order = lambda r: (-r["real"], -r["loads"], r["key"])
    return {
        "sources": sorted((_row(s, who, loads.get(s, 0)) for s, who in by_src.items()), key=order),
        "channels": sorted((_row(c, who, channel_loads.get(c, 0)) for c, who in by_channel.items()), key=order),
    }


def get_top_referrers(days: int = 30, limit: int = 15) -> list:
    """Referring site for 'page_view' events, by host ("" -> "(none)": typed
    URL, bookmark, or an app that strips the Referer such as LinkedIn's
    mobile app). Complements the ?src= tables, which only see tagged links."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'page_view' AND created_at > ?
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    internal = _internal_visitor_ids()
    counts = {}
    for row in rows:
        metadata = json.loads(row[0]) if row[0] else {}
        if metadata.get("visitor") in internal:
            continue
        ref = metadata.get("referrer") or "(none)"
        counts[ref] = counts.get(ref, 0) + 1

    return sorted(
        [{"referrer": ref, "count": count} for ref, count in counts.items()],
        key=lambda r: -r["count"]
    )[:limit]

def get_co_tool_usage(days: int = 30) -> list:
    """CBS1 deadline calculator (2026-10-13): runs and .ics downloads by
    surface (page / embed) and embedding host. The events carry no visitor
    id -- the widget sets no cookie -- so these are counts, not people;
    Phanel's own runs are dropped by track_event's internal-traffic check."""
    conn = sqlite3.connect(DB_PATH)
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    rows = conn.execute("SELECT event_type, metadata FROM events WHERE event_type IN ('tool_calc_run', 'tool_ics') "
                        "AND created_at > ?", (cutoff,)).fetchall()
    conn.close()
    import json
    out = {}
    for etype, meta in rows:
        m = json.loads(meta) if meta else {}
        key = (m.get("surface") or "page", m.get("host") or "")
        r = out.setdefault(key, {"surface": key[0], "host": key[1] or "(unknown)", "runs": 0, "ics": 0})
        r["runs" if etype == "tool_calc_run" else "ics"] += 1
    return sorted(out.values(), key=lambda r: -(r["runs"] + r["ics"]))


TC_ISSUE_LABELS = {
    "unrecognized": "Not a recognized TREC 20-19 template",
    "address": "Property address blank",
    "city": "City blank",
    "county": "County blank",
    "buyer_name": "Buyer legal name blank",
    "seller_name": "Seller legal name blank",
    "escrow_agent_name": "Escrow Agent name blank",
    "earnest_money_amount": "Earnest money amount blank",
    "option_fee_amount": "Option fee amount blank",
    "title_company": "Title Company blank",
    "effective_date": "Effective Date blank",
    "initials_buyer": "Buyer initials missing (some page)",
    "initials_seller": "Seller initials missing (some page)",
    "loan_amount_mismatch": "40-11 loan amount doesn't match contract",
    "addendum_checkbox_mismatch": "Third Party Financing checkbox disagrees with addendum",
    "initials_mismatch": "Initials don't match the named party",
    "sales_price_math": "3A + 3B doesn't equal Sales Price",
    "closing_date_invalid": "Closing date is not a real date",
    "option_days_blank": "Option fee set but option days blank",
    "check_one_conflict": "Two boxes checked in a check-one section",
    "disclosure_days_blank": "7B(2) disclosure days blank",
    "broker_contribution_incomplete": "12B broker contribution incomplete",
    "poa_addendum_missing": "POA disclosed, addendum not checked",
    "receipt_mismatch": "Page 12 receipt disagrees with 5A",
    "header_address": "Page header address blank or wrong",
    "email_invalid": "Malformed notice email",
    "header_address_blank": "Page header address blank",
    "financing_addendum_missing": "Financing checked, 40-11 not attached",
    "closing_before_effective": "Closing date before Effective Date",
    "cash_portion_blank": "3A cash portion blank with financing",
    "disclosure_box_missing": "No 7B Seller's Disclosure box checked",
    "special_provisions_business_term": "Business term in Paragraph 11",
    "amendment_price_change": "39-11 changes the Sales Price (review)",
}

def get_tc_check_summary(days: int = 30, sender_emails: set = None, since: str = None) -> dict:
    """Usage + funnel summary for the TC file-check tool (/v1/tc/check).
    Separate from the rest of this module's metrics -- that endpoint
    tracks 'tc_check' / 'tc_check_email_captured' events (see app.py's
    tc_check()) that nothing else here surfaces, so this was invisible on
    the dashboard until now.

    email_capture_rate is emails_captured / web_count -- the site-wide web
    channel, not a "gated uploads" subset. There's no more gate (removed
    2026-09-06): every web upload shows the full report regardless of
    email, so the only honest capture rate now is against every web check,
    not some filtered slice of them.

    issue_frequency answers "what checks fire most" directly from
    production traffic -- each issue in tc_audit.py's CHECKED_FIELDS (plus
    the derived checks: Effective Date, initials, addendum consistency)
    carries a stable 'key' precisely so it can be tallied here instead of
    parsed back out of free-text messages. Percentages are of *recognized*
    uploads, since an unrecognized file can't fire any real check.

    sender_emails: when given (a lowercase-normalized set), restricts the
    whole summary to tc_check events whose 'sender' matches one of those
    addresses -- this is what lets /broker/dashboard show a roster-specific
    read instead of the sitewide one. Both channels can carry a sender now:
    the email-forward path always has one (it's the From address), and the
    web path only does once that browser's gate email has been captured
    (see app.py's tc_check()) -- an anonymous web check with no email on
    file for it yet can never match a roster and is correctly excluded.
    Passing this drops the gate/email-capture funnel numbers entirely,
    since those happen on the anonymous web tool and have no roster
    meaning."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    # since (an ISO timestamp) overrides days -- /broker/dashboard asks for
    # "this calendar month", which a day count can't express exactly.
    cutoff = since or (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'tc_check' AND created_at > ?
    """, (cutoff,))
    rows = cursor.fetchall()

    if sender_emails is not None:
        emails_captured = 0
    else:
        cursor.execute("""
            SELECT COUNT(*) FROM events
            WHERE event_type = 'tc_check_email_captured' AND created_at > ?
        """, (cutoff,))
        emails_captured = cursor.fetchone()[0]
    conn.close()

    import json
    recognized = complete = 0
    web_count = email_count = email_known_sender = 0
    issue_counts = {}
    total = 0
    for row in rows:
        metadata = json.loads(row[0]) if row[0] else {}
        if sender_emails is not None:
            if (metadata.get("sender") or "").strip().lower() not in sender_emails:
                continue
        total += 1
        if metadata.get("recognized"):
            recognized += 1
        if metadata.get("complete"):
            complete += 1
        for key in metadata.get("issue_keys") or []:
            issue_counts[key] = issue_counts.get(key, 0) + 1

        # Channel split -- app.py's tc_check() (web upload) never sets
        # 'source' in its tracked metadata, only tc_check_email_inbound()
        # does (source: "email"), so an absent key means web. known_sender
        # is only meaningful on the email path (see tc_check_email_inbound's
        # find_by_email() lookup) -- it's the number that actually answers
        # whether this channel reaches people the web tool never would.
        if metadata.get("source") == "email":
            email_count += 1
            if metadata.get("known_sender"):
                email_known_sender += 1
        else:
            web_count += 1

    issue_frequency = sorted(
        [
            {
                "key": key,
                "label": TC_ISSUE_LABELS.get(key, key),
                "count": count,
                "pct_of_recognized": round(count / recognized * 100, 1) if recognized else 0,
            }
            for key, count in issue_counts.items()
        ],
        key=lambda r: -r["count"],
    )

    return {
        "total": total,
        "recognized": recognized,
        "complete": complete,
        "completion_rate": round(complete / recognized * 100, 1) if recognized else 0,
        "emails_captured": emails_captured,
        "email_capture_rate": round(emails_captured / web_count * 100, 1) if web_count else 0,
        "issue_frequency": issue_frequency,
        "web_count": web_count,
        "email_count": email_count,
        "email_known_sender": email_known_sender,
        "email_new_sender_pct": round((email_count - email_known_sender) / email_count * 100, 1) if email_count else 0,
    }

def get_tc_check_count_for_sender(email: str) -> int:
    """Lifetime count of tc_check events carrying this sender, across both
    channels (email-forward always has one; web only once that browser's
    gate email has been captured -- see app.py's tc_check()). Used to put
    a genuine "this is your Nth file" line in the email-forward reply --
    the cheapest version of the habit-forming usage messaging idea in
    [[project_txtanoffer_gtm_roadmap]], since the sender is already
    tracked on every event. No time cutoff, unlike get_tc_check_summary --
    this is meant to read as a running lifetime tally, not a 30-day stat."""
    email = (email or "").strip().lower()
    if not email:
        return 0
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT metadata FROM events WHERE event_type = 'tc_check'")
    rows = cursor.fetchall()
    conn.close()

    import json
    count = 0
    for (metadata_json,) in rows:
        metadata = json.loads(metadata_json) if metadata_json else {}
        if "reason" in metadata:
            continue  # no_pdf / unreadable -- not an actual file checked
        if (metadata.get("sender") or "").strip().lower() == email:
            count += 1
    return count


def get_tc_check_repeat_senders(within_days: int = 14) -> dict:
    """How many distinct people have come back for a 2nd TC Check within
    `within_days` of their first one, lifetime (not a rolling 30-day
    window like get_tc_check_summary) -- this is the literal number the
    free-vs-paid decision was deliberately parked on: "after we see 10+
    emails come back for a 2nd check in 14 days, pricing solves a real
    problem." Before the email-gate removal this was mostly unmeasurable
    (a web check only ever carried a sender if that browser's email was
    already captured); now every opted-in web check carries one too, same
    as the email-forward channel, so this is the first point this number
    can be trusted."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT metadata, created_at FROM events WHERE event_type = 'tc_check'")
    rows = cursor.fetchall()
    conn.close()

    import json
    from collections import defaultdict
    by_sender = defaultdict(list)
    for metadata_json, created_at in rows:
        metadata = json.loads(metadata_json) if metadata_json else {}
        if "reason" in metadata:
            continue  # no_pdf / unreadable -- not an actual file checked
        sender = (metadata.get("sender") or "").strip().lower()
        if sender:
            by_sender[sender].append(created_at)

    returned = []
    for sender, timestamps in by_sender.items():
        timestamps.sort()
        first = datetime.fromisoformat(timestamps[0])
        for ts in timestamps[1:]:
            if (datetime.fromisoformat(ts) - first).days <= within_days:
                returned.append(sender)
                break

    return {
        "window_days": within_days,
        "distinct_senders": len(by_sender),
        "returned_within_window": len(returned),
        "senders": sorted(returned),
    }


def get_recent_tc_check_email_senders(limit: int = 20) -> list:
    """Most recent TC File Check email-forward events with the sender's
    actual address -- the raw log get_tc_check_summary()'s aggregates
    can't answer (e.g. "did any of these 9 specific people forward a
    file?"). Only the email channel carries a sender; web uploads never
    set 'source', so this filters to source == 'email' in Python rather
    than SQL since metadata is a JSON blob column."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT metadata, created_at, event_type FROM events
        WHERE event_type IN ('tc_check', 'tc_check_email_rejected')
        ORDER BY created_at DESC
        LIMIT 200
    """)
    rows = cursor.fetchall()
    conn.close()

    import json
    out = []
    for metadata_json, created_at, event_type in rows:
        metadata = json.loads(metadata_json) if metadata_json else {}
        dropped = event_type == "tc_check_email_rejected"
        if not dropped and metadata.get("source") != "email":
            continue
        is_self = is_self_sender(metadata.get("sender"))
        out.append({
            "sender": metadata.get("sender", "(not recorded)"),
            "known_sender": metadata.get("known_sender", False),
            "recognized": metadata.get("recognized"),
            "reason": metadata.get("reason") or "",
            "dropped": dropped,
            "self": is_self,
            # Hidden behind "show filtered" on /analytics (2026-10-14): junk/
            # automated/own-intake drops, Phanel's own forwards, no-PDF emails.
            "filtered": dropped or is_self or metadata.get("reason") == "no_pdf",
            "created_at": created_at,
        })
        if len(out) >= limit:
            break
    return out

def get_tc_check_bulk_summary(days: int = 30) -> dict:
    """Usage summary for Bulk TC File Check batches (/tc-check/bulk, see
    tc_bulk.py) -- deliberately separate from get_tc_check_summary()'s
    per-file numbers above. One 'tc_check_bulk' event already represents
    an entire batch (tc_bulk.process_batch fires exactly one per batch,
    not one per file inside it), so folding this into the single-check
    funnel would badly skew it: one 20-file free sample would look like
    20x the single-check traffic it actually represents.

    free_batches/brokerage_batches split by tier (tc_bulk.FREE_BULK_LIMIT
    vs MAX_BULK_FILES) -- answers the real question this metric exists
    for: is the free sample cap actually driving anyone to use a join
    code, or is every batch still on the free tier."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'tc_check_bulk' AND created_at > ?
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    batches = total_files = recognized = with_issues = 0
    free_batches = brokerage_batches = 0
    for row in rows:
        metadata = json.loads(row[0]) if row[0] else {}
        batches += 1
        total_files += metadata.get("total_files", 0)
        recognized += metadata.get("recognized_count", 0)
        with_issues += metadata.get("with_issues_count", 0)
        if metadata.get("tier") == "brokerage":
            brokerage_batches += 1
        else:
            free_batches += 1

    return {
        "batches": batches,
        "total_files": total_files,
        "recognized": recognized,
        "with_issues": with_issues,
        "with_issues_pct": round(with_issues / recognized * 100, 1) if recognized else 0,
        "free_batches": free_batches,
        "brokerage_batches": brokerage_batches,
    }


def get_signups_by_source(days: int = 30) -> list:
    """Signup counts grouped by ?src= attribution (Direct Reach, BiggerPockets,
    LinkedIn, etc.), most recent-heavy channels first. 'direct' covers anyone
    who signed up without an src param (e.g. typed the URL directly)."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'signup' AND created_at > ?
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    counts = {}
    for row in rows:
        metadata = json.loads(row[0]) if row[0] else {}
        source = metadata.get("source") or "direct"
        counts[source] = counts.get(source, 0) + 1

    return sorted(
        [{"source": source, "count": count} for source, count in counts.items()],
        key=lambda r: -r["count"]
    )

def get_signup_details(days: int = 30) -> list:
    """Raw signup events (phone/name/email/source/timestamp), most recent
    first -- the per-record view behind the aggregate counts in
    get_signups_by_source(). Diagnostic use only, not shown on /analytics."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT phone, metadata, created_at FROM events
        WHERE event_type = 'signup' AND created_at > ?
        ORDER BY created_at DESC
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    results = []
    for phone, metadata, created_at in rows:
        m = json.loads(metadata) if metadata else {}
        results.append({
            "phone": phone,
            "name": m.get("name"),
            "email": m.get("email"),
            "source": m.get("source") or "direct",
            "created_at": created_at,
        })
    return results

def get_waitlist_signups(limit: int = 200) -> list:
    """All waitlist signups, most recent first -- grouped by state on
    /analytics so demand for a specific state is visible at a glance."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT phone, metadata, created_at FROM events
        WHERE event_type = 'waitlist_joined'
        ORDER BY created_at DESC LIMIT ?
    """, (limit,))
    rows = cursor.fetchall()
    conn.close()
    import json
    results = []
    for row in rows:
        metadata = json.loads(row[1]) if row[1] else {}
        results.append({
            "phone": row[0],
            "state": metadata.get("state") or "Unknown",
            "created_at": row[2],
        })
    return results


def get_brokerage_alert_delivery(days: int = 30) -> dict:
    """Brokerage Alert delivery (email always, SMS on a blocker + tc_phone
    set) grouped by ?src= attribution -- added 2026-09-11, same day the SMS
    channel shipped, specifically to answer "are the cold-outreach leads
    (e.g. zillow_broker_reach) that became brokerages actually getting
    texted, or just the pre-existing email alert". Every 'brokerage_alert_sent'
    event already carries its own source/has_tc_phone/sms_sent fields (see
    _notify_brokerage_tc() in app.py) so this only needs to aggregate, not
    join against the brokerages table.

    Returns {"by_source": [...], "brokerages_with_sms": int,
    "brokerages_missing_phone": int} -- the latter two are brokerage counts
    (not event counts), since "how many distinct brokerages could add a
    phone and start getting texted" is the more actionable number than a
    raw event tally."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    cursor.execute("""
        SELECT metadata FROM events
        WHERE event_type = 'brokerage_alert_sent' AND created_at > ?
    """, (cutoff,))
    rows = cursor.fetchall()
    conn.close()

    import json
    by_source = {}
    brokerages_seen = {}  # brokerage_id -> (source, has_tc_phone) -- last value wins, fine either way
    for row in rows:
        m = json.loads(row[0]) if row[0] else {}
        source = m.get("source") or "direct"
        bucket = by_source.setdefault(source, {
            "source": source, "alerts": 0, "sms_sent": 0, "sms_eligible_no_phone": 0, "email_sent": 0,
        })
        bucket["alerts"] += 1
        if m.get("email_sent"):
            bucket["email_sent"] += 1
        if m.get("sms_sent"):
            bucket["sms_sent"] += 1
        elif m.get("sms_eligible") and not m.get("has_tc_phone"):
            bucket["sms_eligible_no_phone"] += 1
        brokerage_id = m.get("brokerage_id")
        if brokerage_id is not None:
            brokerages_seen[brokerage_id] = bool(m.get("has_tc_phone"))

    return {
        "by_source": sorted(by_source.values(), key=lambda r: -r["alerts"]),
        "brokerages_with_sms": sum(1 for has_phone in brokerages_seen.values() if has_phone),
        "brokerages_missing_phone": sum(1 for has_phone in brokerages_seen.values() if not has_phone),
    }

init_analytics_tables()


def get_engagement_by_device(days: int = 7) -> list:
    """Sanity check that the engagement beacon fires on phones too (added
    2026-10-06): if mobile shows page views but ~0 of every JS event while
    desktop doesn't, it's a tracking bug, not visitor behavior."""
    import json
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(DB_PATH)
    try:
        raw = conn.execute("""SELECT event_type, metadata, created_at FROM events WHERE created_at > ?
                               AND event_type IN ('page_view', 'page_engagement', 'tc_check_attempted', 'tc_check_demo_used')""",
                           (cutoff,)).fetchall()
    finally:
        conn.close()
    internal = _internal_visitor_ids()
    timed = [(t, json.loads(m) if m else {}, c) for t, m, c in raw]
    scanners = find_scanners(timed, exclude=internal)
    rows = [(t, m) for t, m, _ in timed if t in ('page_view', 'page_engagement')]
    keys = ("js_ok", "stay_10s", "dropzone_seen", "hero_cta", "dropzone_interact")
    out = {d: {"device": d, "visitors": set(), "check_cta": set(), **{k: set() for k in keys}} for d in ("desktop", "mobile")}
    for event_type, m in rows:
        v, d = m.get("visitor") or "", out.get(m.get("device"))
        if not v or v in internal or v in scanners or d is None:
            continue
        if event_type == "page_view":
            d["visitors"].add(v)
        else:
            if m.get("type") in keys:
                d[m["type"]].add(v)
            if m.get("type") in CHECK_CTA_EVENTS:
                d["check_cta"].add(v)
    return [{k: (len(x) if isinstance(x, set) else x) for k, x in row.items()} for row in out.values()]


def get_recent_email_send_failures(limit: int = 10, days: int = 7) -> list:
    """Outbound emails the provider (Resend, or SendGrid before 2026-10-07)
    refused -- see integrations._record_send_failure. Last `days` only, so
    the stale SendGrid failures from before the Resend move stop showing."""
    import json
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute("""SELECT metadata, created_at FROM events WHERE event_type = 'email_send_failed'
                               AND created_at > ? ORDER BY created_at DESC LIMIT ?""", (cutoff, limit)).fetchall()
    finally:
        conn.close()
    out = []
    for metadata_json, created_at in rows:
        m = json.loads(metadata_json) if metadata_json else {}
        out.append({"time": created_at, "to": m.get("to", ""), "subject": m.get("subject", ""), "error": m.get("error", "")})
    return out
