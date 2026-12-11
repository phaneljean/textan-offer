"""
brokerages.py — Minimal multi-tenant layer for the managing-broker product.

A brokerage is the account a managing broker pays for. It doesn't gate
anything on its own -- it's a grouping key: an agent's phone number gets
linked to a brokerage_id either at /signup or, on first use, by leading an
SMS offer with the brokerage's join_code as a prefix (see extract_brokerage_prefix
and app.py's /sms webhook). Once linked, every offer that phone texts in
auto-CCs the brokerage's tc_email with the finished PDF -- no dashboard
login required for that part; /broker/dashboard/<join_code> is the roster
view for a broker who does want to log in and look.

No self-serve signup yet -- brokerages are created by hand (see
create_brokerage), matching the current high-touch B2B sales motion: you
close the broker, then hand them a join code for their roster. join_code
doubles as the dashboard's access secret, so treat it like a password,
not a public slug -- there is no separate login.
"""
import sqlite3
import os
import secrets
import string
from datetime import datetime

DB_PATH = os.environ.get("DATABASE_PATH", "subscriptions.db")

# Visually ambiguous characters (0/O, 1/I) excluded from generated codes --
# a broker will be reading this off a screen and typing it into a phone.
_CODE_ALPHABET = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0I1")


def init_brokerages_table():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS brokerages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            tc_email TEXT,
            join_code TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    # tc_phone/source added after the table's initial release -- ALTER TABLE
    # has no IF NOT EXISTS guard in SQLite, so on an already-migrated DB
    # this just fails with "duplicate column" and is ignored (same pattern
    # as tc_gate.py's migrations).
    for ddl in (
        "ALTER TABLE brokerages ADD COLUMN tc_phone TEXT",
        # First-touch ?src= attribution (ta_src cookie, see /pricing and
        # /create-checkout-session) at the moment this brokerage was
        # created -- stored on the row itself, not just in the
        # brokerage_created event, so "which campaign brought this
        # brokerage" survives regardless of events-table retention and
        # doesn't need a JSON-metadata join to answer later.
        "ALTER TABLE brokerages ADD COLUMN source TEXT",
        # "founding" when bought at the Founding Broker price (2026-12-10),
        # so the dashboard can say which plan this is without a Stripe call.
        "ALTER TABLE brokerages ADD COLUMN plan_offer TEXT DEFAULT ''",
    ):
        try:
            cursor.execute(ddl)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()


def _generate_join_code(length: int = 8) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))


def create_brokerage(name: str, tc_email: str = "", tc_phone: str = "", source: str = "",
                     plan_offer: str = "") -> dict:
    """Provision a new brokerage account with a fresh join code. Called by
    hand from /admin/brokerages after a broker signs, or self-provisioned
    from the Stripe webhook on a self-serve Brokerage checkout.

    tc_phone is optional -- when set, _notify_brokerage_tc() in app.py texts
    this number (in addition to emailing tc_email) the moment an agent on
    the roster drafts an offer with blocker-level issues. Leave blank to
    keep the alert email-only, same as before this field existed.

    source is the ta_src first-touch attribution (e.g. "zillow_broker_reach")
    carried through from /pricing's checkout link -- blank for anything hand-
    provisioned at /admin/brokerages, which has no such link to attribute."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()
    for _ in range(5):
        code = _generate_join_code()
        try:
            cursor.execute(
                "INSERT INTO brokerages (name, tc_email, tc_phone, source, join_code, created_at, plan_offer) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, tc_email, tc_phone, source, code, now, plan_offer or ""),
            )
            conn.commit()
            brokerage_id = cursor.lastrowid
            conn.close()
            return {"id": brokerage_id, "name": name, "tc_email": tc_email, "tc_phone": tc_phone, "source": source,
                    "join_code": code, "created_at": now, "plan_offer": plan_offer or ""}
        except sqlite3.IntegrityError:
            continue  # extremely unlikely code collision -- retry with a new one
    conn.close()
    raise RuntimeError("Could not generate a unique join code after 5 attempts")


def get_brokerage_by_code(join_code: str):
    if not join_code:
        return None
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    row = cursor.execute(
        "SELECT * FROM brokerages WHERE join_code = ?", (join_code.strip().upper(),)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_brokerage(brokerage_id: int):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    row = cursor.execute("SELECT * FROM brokerages WHERE id = ?", (brokerage_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def list_brokerages() -> list:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    rows = cursor.execute("SELECT * FROM brokerages ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def link_user_to_brokerage(phone: str, brokerage_id: int) -> bool:
    """Returns False if no user row exists yet for this phone (caller should
    create_user() first -- this never creates one itself)."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET brokerage_id = ? WHERE phone = ?", (brokerage_id, phone))
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return updated


def extract_brokerage_prefix(body: str):
    """Look for a brokerage join_code leading an SMS offer, e.g. 'KW123 725k
    3% 21day 104 Main St'. Returns (brokerage_dict, remaining_body) if the
    first whitespace-separated token matches a real join_code, else
    (None, body) unchanged -- so a normal offer with no prefix, or a false
    lead token that isn't anyone's actual code, parses exactly as it did
    before this existed. Only ever strips the prefix when it's a real
    match; never guesses."""
    if not body:
        return None, body
    parts = body.strip().split(None, 1)
    if not parts:
        return None, body
    candidate = parts[0].strip(".,:;-").upper()
    brokerage = get_brokerage_by_code(candidate)
    if not brokerage:
        return None, body
    remainder = parts[1] if len(parts) > 1 else ""
    return brokerage, remainder


def list_brokerage_agents(brokerage_id: int) -> list:
    """Roster + lifetime SMS-drafted-offer count per agent, most active
    first -- the concrete "your agents' offers, in one place" view a
    managing broker is actually paying to see."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    rows = cursor.execute("""
        SELECT u.phone, u.plan, u.created_at,
               (SELECT COUNT(*) FROM offers o WHERE o.phone = u.phone) AS offer_count,
               (SELECT MAX(o.created_at) FROM offers o WHERE o.phone = u.phone) AS last_offer_at
        FROM users u
        WHERE u.brokerage_id = ?
        ORDER BY offer_count DESC, u.created_at ASC
    """, (brokerage_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def list_brokerage_records(brokerage_id: int, query: str = "", limit: int = 500) -> list:
    """The brokerage's records archive: every offer and 39-11 amendment an
    agent on the roster drafted, newest first, optionally filtered by
    address. These are the PDFs cleanup.py keeps for BROKERAGE_RETENTION_DAYS
    instead of the default 30 -- see get_retained_brokerage_filenames.
    Amendments carry their parent offer's address, since that's what a
    broker will search by."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    like = f"%{query.strip()}%"
    rows = cursor.execute("""
        SELECT * FROM (
            SELECT 'offer' AS kind, o.created_at, o.address, o.phone, o.filename
            FROM offers o JOIN users u ON u.phone = o.phone
            WHERE u.brokerage_id = ? AND o.filename IS NOT NULL AND o.filename != ''
            UNION ALL
            SELECT 'amendment' AS kind, a.created_at, o.address, a.phone, a.filename
            FROM amendments a
            JOIN users u ON u.phone = a.phone
            LEFT JOIN offers o ON o.id = a.offer_id
            WHERE u.brokerage_id = ? AND a.filename IS NOT NULL AND a.filename != ''
        )
        WHERE address LIKE ? OR ? = ''
        ORDER BY created_at DESC
        LIMIT ?
    """, (brokerage_id, brokerage_id, like, query.strip(), limit)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_retained_brokerage_filenames() -> set:
    """Filenames of offer/amendment PDFs that must survive the 30-day PDF
    sweep (kept BROKERAGE_RETENTION_DAYS, 5 years): drafted by an agent
    linked to a brokerage, by a paying agent (is_subscribed), or by an admin
    number (ADMIN_PHONES). Extended 2026-10-07 from brokerage-only so offers
    on a paying agent's DASHBOARD stop disappearing after 30 days. Free-trial
    offers keep the 30-day rule. Deliberately lets DB errors raise: an empty
    set here would mean "no exemptions" and the sweep would delete them."""
    admin = sorted({p.strip() for p in os.environ.get("ADMIN_PHONES", "").split(",") if p.strip()}) or [""]
    marks = ",".join("?" * len(admin))
    keep = f"(u.brokerage_id IS NOT NULL OR u.is_subscribed = 1 OR o.phone IN ({marks}))"
    keep_a = f"(u.brokerage_id IS NOT NULL OR u.is_subscribed = 1 OR a.phone IN ({marks}))"
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    rows = cursor.execute(f"""
        SELECT o.filename FROM offers o LEFT JOIN users u ON u.phone = o.phone
        WHERE {keep} AND o.filename IS NOT NULL AND o.filename != ''
        UNION
        SELECT a.filename FROM amendments a LEFT JOIN users u ON u.phone = a.phone
        WHERE {keep_a} AND a.filename IS NOT NULL AND a.filename != ''
    """, admin + admin).fetchall()
    conn.close()
    return {r[0] for r in rows}

init_brokerages_table()
