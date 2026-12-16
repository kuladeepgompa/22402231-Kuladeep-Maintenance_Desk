"""Database layer for the Maintenance Work-Order & Critical Spares Desk.

Single SQLite file ``plant.db`` in WAL mode. Every mutation runs inside a
``BEGIN IMMEDIATE`` transaction so concurrent requests serialize on the write
lock up front instead of deadlocking on a read->write lock upgrade.

The demo world is pinned to 2026-11-10 IST: ``now()`` returns a simulated
clock that starts at that instant and ticks in real time.
"""
import hashlib
import hmac
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "plant.db")

IST = timezone(timedelta(hours=5, minutes=30))
SIM_EPOCH = datetime(2026, 11, 10, 9, 30, tzinfo=IST)  # "Today" in the demo world
_REAL_EPOCH = datetime.now(timezone.utc)
SECRET = b"maintenance-desk-dev-secret"

# Allowed WO state machine. WAITING_FOR_PARTS -> RESOLVED is the documented
# chain; IN_PROGRESS -> RESOLVED is also allowed so a fix that needed no parts
# does not have to fake a parts wait.
ALLOWED_TRANSITIONS = {
    "OPEN": {"IN_PROGRESS"},
    "IN_PROGRESS": {"WAITING_FOR_PARTS", "RESOLVED"},
    "WAITING_FOR_PARTS": {"IN_PROGRESS", "RESOLVED"},
    "RESOLVED": {"CLOSED"},
    "CLOSED": set(),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    pin_hash  TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    role      TEXT NOT NULL CHECK (role IN ('technician','reliability_eng','storekeeper','approver'))
);
CREATE TABLE IF NOT EXISTS spares (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    on_hand       INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved      INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    reorder_point INTEGER NOT NULL,
    reorder_qty   INTEGER NOT NULL,
    unit_cost     REAL NOT NULL,
    CHECK (reserved <= on_hand)              -- available = on_hand - reserved >= 0
);
CREATE TABLE IF NOT EXISTS machines (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    cell         TEXT NOT NULL,
    tier         TEXT NOT NULL,
    next_pm_at   TEXT NOT NULL,
    spare_id     TEXT REFERENCES spares(id),
    spare_qty    INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL,
    pm_at_risk   INTEGER NOT NULL DEFAULT 0,
    pm_risk_note TEXT
);
CREATE TABLE IF NOT EXISTS reservations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    spare_id   TEXT NOT NULL REFERENCES spares(id),
    machine_id TEXT NOT NULL REFERENCES machines(id),
    qty        INTEGER NOT NULL CHECK (qty > 0),
    UNIQUE (spare_id, machine_id)
);
CREATE TABLE IF NOT EXISTS work_orders (
    id               TEXT PRIMARY KEY,
    machine_id       TEXT NOT NULL REFERENCES machines(id),
    type             TEXT NOT NULL CHECK (type IN ('BREAKDOWN','PM','CORRECTIVE')),
    description      TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL,
    reported_at      TEXT NOT NULL,
    started_at       TEXT,
    waiting_parts_at TEXT,
    resumed_at       TEXT,
    resolved_at      TEXT,
    closed_at        TEXT
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    spare_id TEXT NOT NULL REFERENCES spares(id),
    wo_id    TEXT,
    qty      INTEGER NOT NULL,
    kind     TEXT NOT NULL,
    note     TEXT NOT NULL DEFAULT '',
    at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchase_requisitions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    spare_id   TEXT NOT NULL REFERENCES spares(id),
    qty        INTEGER NOT NULL,
    status     TEXT NOT NULL DEFAULT 'OPEN'
               CHECK (status IN ('OPEN','APPROVED','RECEIVED','CANCELLED')),
    created_at TEXT NOT NULL,
    approved_at TEXT,
    received_at TEXT
);
-- At most ONE open PR per spare, even under concurrent consumption.
CREATE UNIQUE INDEX IF NOT EXISTS ux_pr_open
    ON purchase_requisitions (spare_id) WHERE status = 'OPEN';
CREATE TABLE IF NOT EXISTS notifications (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    target  TEXT NOT NULL,
    message TEXT NOT NULL,
    at      TEXT NOT NULL
);

# --------------------------------------------------------------------------
# Clock + session helpers
# --------------------------------------------------------------------------

def now():
    """Simulated wall clock: 2026-11-10 09:30 IST, advancing in real time."""
    return SIM_EPOCH + (datetime.now(timezone.utc) - _REAL_EPOCH)


def iso(dt):
    return dt.isoformat() if dt else None


def parse(text):
    return datetime.fromisoformat(text) if text else None


def hours(td):
    return round(td.total_seconds() / 3600.0, 2)


def hash_pin(pin):
    return hashlib.sha256(("plant-desk:" + pin).encode("utf-8")).hexdigest()


def make_token(pin):
    sig = hmac.new(SECRET, pin.encode("utf-8"), hashlib.sha256).hexdigest()
    return "%s.%s" % (pin, sig)


def verify_token(token):
    if not token or "." not in token:
        return None
    pin, _, sig = token.rpartition(".")
    want = hmac.new(SECRET, pin.encode("utf-8"), hashlib.sha256).hexdigest()
    return pin if hmac.compare_digest(sig, want) else None


# --------------------------------------------------------------------------
# Connections / transactions
# --------------------------------------------------------------------------

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def read():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def tx():
    """Atomic write transaction. BEGIN IMMEDIATE takes the write lock at once."""
    conn = connect()
    started = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        started = True
        yield conn
        conn.execute("COMMIT")
        started = False
    except BaseException:
        if started:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()


def notify(conn, target, message, at=None):
    conn.execute(
        "INSERT INTO notifications (target, message, at) VALUES (?, ?, ?)",
        (target, message, at or iso(now())),
    )


# --------------------------------------------------------------------------
# Init + seed
# --------------------------------------------------------------------------

def init_db():
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        empty = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0
        if empty:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _seed(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.close()


def _seed(conn):
    at = iso(SIM_EPOCH)

    users = [("1111", "Arun", "technician"),
             ("2222", "Priya", "reliability_eng"),
             ("3333", "Mohan", "storekeeper"),
             ("4444", "Plant Manager", "approver")]
    conn.executemany(
        "INSERT INTO users (pin_hash, name, role) VALUES (?, ?, ?)",
        [(hash_pin(pin), name, role) for pin, name, role in users])

    spares = [
        # id, name, on_hand, reserved, reorder_point, reorder_qty, unit_cost
        ("SP-BRG-6205", "Spindle Angular Bearing", 3, 3, 4, 5, 8500),
        ("SP-BELT-HTD", "Timing Drive Belt", 2, 1, 2, 4, 3200),
        ("SP-FILT-10U", "Hydraulic Filter 10-Micron", 6, 1, 3, 10, 1450),
        ("SP-COOL-20L", "Synthetic Coolant Drum", 1, 0, 3, 6, 4800),
    ]
    conn.executemany(
        "INSERT INTO spares (id, name, on_hand, reserved, reorder_point, reorder_qty, unit_cost)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)", spares)

    machines = [
        # id, name, cell, tier, next_pm_at, spare_id, spare_qty, status
        ("M01", "VMC-850", "Cell 1", "Tier-1", "2026-11-11T08:00:00+05:30", "SP-BRG-6205", 2, "RUNNING"),
        ("M05", "5-Axis Mill", "Cell 2", "Tier-1", "2026-11-15T08:00:00+05:30", "SP-BELT-HTD", 1, "BREAKDOWN"),
        ("M07", "Surface Grinder", "Cell 2", "Tier-2", "2026-11-09T08:00:00+05:30", "SP-FILT-10U", 1, "RUNNING"),
        ("M09", "Boring Mill", "Cell 3", "Tier-1", "2026-11-12T06:00:00+05:30", "SP-BRG-6205", 1, "RUNNING"),
    ]
    conn.executemany(
        "INSERT INTO machines (id, name, cell, tier, next_pm_at, spare_id, spare_qty, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", machines)

    # PM reservations: SP-BRG-6205 -> 2 for M01 (Nov 11) + 1 for M09 (Nov 12),
    # SP-BELT-HTD -> 1 for M05, SP-FILT-10U -> 1 for M07.
    conn.executemany(
        "INSERT INTO reservations (spare_id, machine_id, qty) VALUES (?, ?, ?)",
        [("SP-BRG-6205", "M01", 2), ("SP-BRG-6205", "M09", 1),
         ("SP-BELT-HTD", "M05", 1), ("SP-FILT-10U", "M07", 1)])

    wos = [
        ("WO-398", "M01", "BREAKDOWN", "Spindle vibration alarm", "CLOSED",
         "2026-11-02T03:10:00+05:30", "2026-11-02T03:40:00+05:30",
         None, None, "2026-11-02T06:10:00+05:30", "2026-11-02T06:10:00+05:30"),
        ("WO-399", "M01", "PM", "Scheduled 500-hour preventive maintenance", "CLOSED",
         "2026-11-05T08:00:00+05:30", "2026-11-05T08:15:00+05:30",
         None, None, "2026-11-05T09:45:00+05:30", "2026-11-05T09:45:00+05:30"),
        ("WO-400", "M05", "BREAKDOWN", "X-axis servo fault", "CLOSED",
         "2026-11-06T11:00:00+05:30", "2026-11-06T11:15:00+05:30",
         None, None, "2026-11-06T14:15:00+05:30", "2026-11-06T14:15:00+05:30"),
        ("WO-401", "M05", "BREAKDOWN", "Drive belt failure - replacement belt required", "WAITING_FOR_PARTS",
         "2026-11-10T02:15:00+05:30", "2026-11-10T02:30:00+05:30",
         "2026-11-10T02:30:00+05:30", None, None, None),
    ]
    conn.executemany(
        "INSERT INTO work_orders (id, machine_id, type, description, status, reported_at, started_at, waiting_parts_at, resumed_at, resolved_at, closed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", wos)

    # One OPEN PR for every spare already at/below its reorder point.
    for sid, _name, on_hand, reserved, rp, rq, _cost in spares:
        available = on_hand - reserved
        if available <= rp:
            conn.execute(
                "INSERT INTO purchase_requisitions (spare_id, qty, status, created_at)"
                " VALUES (?, ?, 'OPEN', ?)", (sid, rq, at))
            notify(conn, "storekeeper",
                   "OPEN PR: %d x %s (%s) - available %d <= reorder point %d."
                   % (rq, sid, spare_name_if(sid), available, rp), at)

    notify(conn, "reliability_eng",
           "M07 Surface Grinder PM OVERDUE since 2026-11-09T08:00+05:30 (Tier-2).", at)
    notify(conn, "reliability_eng",
           "WO-401 (M05) in WAITING_FOR_PARTS since 2026-11-10T02:30+05:30"
           " - 1 x SP-BELT-HTD required.", at)


def spare_name_if(sid):
    """Return spare name from in-memory seed data; fallback to the id."""
    names = {"SP-BRG-6205":"Spindle Angular Bearing","SP-BELT-HTD":"Timing Drive Belt",
             "SP-FILT-10U":"Hydraulic Filter 10-Micron","SP-COOL-20L":"Synthetic Coolant Drum"}
    return names.get(sid, sid)


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

def get_user(pin_hash):
    with read() as conn:
        row = conn.execute("SELECT * FROM users WHERE pin_hash = ?", (pin_hash,)).fetchone()
    if not row:
        return None
    user = dict(row)
    user.pop("pin_hash", None)  # never expose the credential hash to clients
    return user


# --------------------------------------------------------------------------
# Dashboard reads
# --------------------------------------------------------------------------

def _pm_status(machine, now_dt):
    if machine["pm_at_risk"]:
        return "AT_RISK"
    if parse(machine["next_pm_at"]) < now_dt:
        return "OVERDUE"
    return "SCHEDULED"


def _wrench_wait(wo):
    """Split a closed WO's lifetime into wrench time vs waiting-for-parts time."""
    start = parse(wo["started_at"]) or parse(wo["reported_at"])
    end = parse(wo["resolved_at"])
    if not start or not end:
        return 0.0, 0.0
    wrench = timedelta(0)
    wait = timedelta(0)
    cursor = start
    waiting = parse(wo["waiting_parts_at"])
    resumed = parse(wo["resumed_at"])
    if waiting and start <= waiting <= end:
        wrench += waiting - cursor
        if resumed and waiting <= resumed <= end:
            wait += resumed - waiting
            cursor = resumed
        else:
            wait += end - waiting
            cursor = end
    wrench += end - cursor
    return hours(wrench), hours(wait)


def _metrics(conn, now_dt):
    rows = [dict(r) for r in conn.execute(
        """SELECT w.id, w.machine_id, w.reported_at, w.started_at, w.waiting_parts_at,
                  w.resumed_at, w.resolved_at, m.name AS machine_name
           FROM work_orders w
           JOIN machines m ON m.id = w.machine_id
           WHERE w.type = 'BREAKDOWN' AND w.status = 'CLOSED' AND w.resolved_at IS NOT NULL
           ORDER BY w.machine_id, w.reported_at""")]
    groups = {}
    for row in rows:
        groups.setdefault(row["machine_id"], []).append(row)

    per_machine = []
    all_mttrs = []
    all_pairs = []
    total_wrench = 0.0
    total_wait = 0.0
    for m in conn.execute("SELECT id, name FROM machines ORDER BY id"):
        group = groups.get(m["id"], [])
        mttrs = [hours(parse(r["resolved_at"]) - parse(r["reported_at"])) for r in group]
        pairs = [hours(parse(group[i]["reported_at"]) - parse(group[i - 1]["resolved_at"]))
                 for i in range(1, len(group))]
        wrench = 0.0
        wait = 0.0
        for r in group:
            w, q = _wrench_wait(r)
            wrench += w
            wait += q
        all_mttrs.extend(mttrs)
        all_pairs.extend(pairs)
        total_wrench += wrench
        total_wait += wait
        per_machine.append({
            "machine_id": m["id"],
            "machine_name": m["name"],
            "closed_breakdowns": len(group),
            "mttr_hours": round(sum(mttrs) / len(mttrs), 2) if mttrs else None,
            "mtbf_hours": round(sum(pairs) / len(pairs), 2) if pairs else None,
            "wrench_hours": round(wrench, 2),
            "wait_hours": round(wait, 2),
        })

    overall = {
        "closed_breakdowns": len(rows),
        "mttr_hours": round(sum(all_mttrs) / len(all_mttrs), 2) if all_mttrs else None,
        "mtbf_hours": round(sum(all_pairs) / len(all_pairs), 2) if all_pairs else None,
        "wrench_hours": round(total_wrench, 2),
        "wait_hours": round(total_wait, 2),
    }
    return {"generated_at": iso(now_dt), "per_machine": per_machine, "overall": overall}


def dashboard():
    now_dt = now()
    with read() as conn:
        machines = []
        for r in conn.execute("SELECT * FROM machines ORDER BY id"):
            m = dict(r)
            m["pm_status"] = _pm_status(m, now_dt)
            machines.append(m)

        spares = []
        for r in conn.execute("SELECT * FROM spares ORDER BY id"):
            s = dict(r)
            s["available"] = s["on_hand"] - s["reserved"]
            spares.append(s)

        prs = [dict(r) for r in conn.execute(
            "SELECT * FROM purchase_requisitions ORDER BY id DESC")]
        for pr in prs:
            spare = next((s for s in spares if s["id"] == pr["spare_id"]), None)
            pr["spare_name"] = spare["name"] if spare else ""

        notifications = [dict(r) for r in conn.execute(
            "SELECT * FROM notifications ORDER BY id DESC LIMIT 100")]

        work_orders = []
        for r in conn.execute(
                """SELECT w.*, m.name AS machine_name, m.tier AS machine_tier
                   FROM work_orders w
                   JOIN machines m ON m.id = w.machine_id
                   ORDER BY w.id DESC"""):
            w = dict(r)
            w["allowed_next"] = sorted(ALLOWED_TRANSITIONS.get(w["status"], set()))
            if w["status"] == "WAITING_FOR_PARTS" and w["waiting_parts_at"]:
                w["open_wait_hours"] = hours(now_dt - parse(w["waiting_parts_at"]))
            else:
                w["open_wait_hours"] = None
            work_orders.append(w)

        metrics = _metrics(conn, now_dt)

    return {
        "now": iso(now_dt),
        "machines": machines,
        "spares": spares,
        "prs": prs,
        "notifications": notifications,
        "work_orders": work_orders,
        "metrics": metrics,
    }


# --------------------------------------------------------------------------
# Mutations (all inside BEGIN IMMEDIATE)
# --------------------------------------------------------------------------

def _next_wo_id(conn):
    max_n = 0
    for (wo_id,) in conn.execute("SELECT id FROM work_orders"):
        m = re.fullmatch(r"WO-(\d+)", wo_id or "")
        if m:
            max_n = max(max_n, int(m.group(1)))
    return "WO-%d" % (max_n + 1)


def create_wo(machine_id, wo_type, description):
    wo_type = (wo_type or "").strip().upper()
    if wo_type not in ("BREAKDOWN", "PM", "CORRECTIVE"):
        raise ValueError("type must be BREAKDOWN, PM or CORRECTIVE")
    at = iso(now())
    with tx() as conn:
        machine = conn.execute("SELECT * FROM machines WHERE id = ?", (machine_id,)).fetchone()
        if machine is None:
            raise LookupError("unknown machine '%s'" % machine_id)
        wo_id = _next_wo_id(conn)
        conn.execute(
            """INSERT INTO work_orders (id, machine_id, type, description, status, reported_at)
               VALUES (?, ?, ?, ?, 'OPEN', ?)""",
            (wo_id, machine_id, wo_type, (description or "").strip() or wo_type, at))
        if wo_type == "BREAKDOWN":
            conn.execute("UPDATE machines SET status = 'BREAKDOWN' WHERE id = ?", (machine_id,))
        row = conn.execute("SELECT * FROM work_orders WHERE id = ?", (wo_id,)).fetchone()
    wo = dict(row)
    wo["allowed_next"] = sorted(ALLOWED_TRANSITIONS[wo["status"]])
    return wo


def transition_wo(wo_id, target):
    target = (target or "").strip().upper()
    at = iso(now())
    with tx() as conn:
        wo = conn.execute("SELECT * FROM work_orders WHERE id = ?", (wo_id,)).fetchone()
        if wo is None:
            raise LookupError("unknown work order '%s'" % wo_id)
        allowed = ALLOWED_TRANSITIONS.get(wo["status"], set())
        if target not in allowed:
            raise ValueError(
                "illegal transition %s -> %s (allowed: %s)"
                % (wo["status"], target or "?", ", ".join(sorted(allowed)) or "none"))

        sets = ["status = ?"]
        params = [target]
        if target == "IN_PROGRESS":
            if wo["status"] == "WAITING_FOR_PARTS":
                sets.append("resumed_at = ?")
                params.append(at)
            elif not wo["started_at"]:
                sets.append("started_at = ?")
                params.append(at)
        elif target == "WAITING_FOR_PARTS":
            sets.append("waiting_parts_at = ?")
            params.append(at)
        elif target == "RESOLVED":
            sets.append("resolved_at = ?")
            params.append(at)
        elif target == "CLOSED":
            sets.append("closed_at = ?")
            params.append(at)
            if wo["type"] == "BREAKDOWN":
                conn.execute(
                    "UPDATE machines SET status = 'RUNNING' WHERE id = ? AND status = 'BREAKDOWN'",
                    (wo["machine_id"],))
        params.append(wo_id)
        conn.execute("UPDATE work_orders SET %s WHERE id = ?" % ", ".join(sets), params)

        if target == "WAITING_FOR_PARTS":
            notify(conn, "storekeeper",
                   "%s (%s) is WAITING_FOR_PARTS - issue the required spare." % (wo_id, wo["machine_id"]),
                   at)
        elif target == "CLOSED":
            notify(conn, "reliability_eng",
                   "%s (%s, %s) CLOSED." % (wo_id, wo["machine_id"], wo["type"]), at)

        if target == "CLOSED" and wo["type"] == "BREAKDOWN":
            # If we just closed a breakdown, the machine goes RUNNING; AT_RISK flag
            # from preemption should already be set if applicable.
            pass

        row = conn.execute("SELECT * FROM work_orders WHERE id = ?", (wo_id,)).fetchone()
    wo = dict(row)
    wo["allowed_next"] = sorted(ALLOWED_TRANSITIONS[wo["status"]])
    return wo


def _ensure_open_pr(conn, spare, available, at):
    """Create an OPEN PR if needed. The partial unique index guarantees at most
    one OPEN PR per spare; INSERT OR IGNORE makes concurrent triggers idempotent.
    Returns True only when a row was actually inserted."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO purchase_requisitions (spare_id, qty, status, created_at)"
        " VALUES (?, ?, 'OPEN', ?)",
        (spare["id"], spare["reorder_qty"], at))
    created = cur.rowcount == 1
    if created:
        notify(conn, "storekeeper",
               "OPEN PR: %d x %s (%s) - available %d <= reorder point %d."
               % (spare["reorder_qty"], spare["id"], spare["name"],
                  available, spare["reorder_point"]), at)
    return created


def consume_spare(spare_id, wo_id, qty, emergency_preempt):
    if qty < 1:
        raise ValueError("quantity must be >= 1")
    at = iso(now())
    with tx() as conn:
        spare = conn.execute("SELECT * FROM spares WHERE id = ?", (spare_id,)).fetchone()
        if spare is None:
            raise LookupError("unknown spare '%s'" % spare_id)
        wo = conn.execute("SELECT * FROM work_orders WHERE id = ?", (wo_id,)).fetchone()
        if wo is None:
            raise LookupError("unknown work order '%s'" % wo_id)
        if wo["status"] == "CLOSED":
            raise ValueError("%s is CLOSED - parts cannot be issued to it" % wo_id)
        machine = conn.execute("SELECT * FROM machines WHERE id = ?",
                               (wo["machine_id"],)).fetchone()

        available = spare["on_hand"] - spare["reserved"]
        short = qty - available
        preempted = []

        if short > 0:
            if not emergency_preempt:
                raise ValueError(
                    "insufficient available stock for %s: available %d (on_hand %d - "
                    "reserved %d) < qty %d. Set emergency_preempt=true to steal a PM "
                    "reservation (Tier-1 BREAKDOWN only)."
                    % (spare_id, available, spare["on_hand"], spare["reserved"], qty))
            if wo["type"] != "BREAKDOWN" or machine["tier"] != "Tier-1":
                raise ValueError(
                    "emergency preemption only for BREAKDOWN WOs on Tier-1 machines "
                    "(%s is %s on %s / %s)"
                    % (wo_id, wo["type"], machine["id"], machine["tier"]))

            # Steal from the PM scheduled FURTHEST in the future first.
            rows = conn.execute(
                """SELECT r.id AS rid, r.qty AS rqty, m.id AS mid, m.next_pm_at
                   FROM reservations r
                   JOIN machines m ON m.id = r.machine_id
                   WHERE r.spare_id = ?
                   ORDER BY m.next_pm_at DESC, m.id DESC""",
                (spare_id,)).fetchall()
            need = short
            for row in rows:
                if need <= 0:
                    break
                take = min(row["rqty"], need)
                if take == row["rqty"]:
                    conn.execute("DELETE FROM reservations WHERE id = ?", (row["rid"],))
                else:
                    conn.execute("UPDATE reservations SET qty = qty - ? WHERE id = ?",
                                 (take, row["rid"]))
                need -= take
                conn.execute(
                    "UPDATE machines SET pm_at_risk = 1, pm_risk_note = ? WHERE id = ?",
                    ("%d x %s preempted for %s; PM parts no longer reserved"
                     % (take, spare_id, wo_id), row["mid"]))
                preempted.append({"machine_id": row["mid"], "qty": take,
                                  "next_pm_at": row["next_pm_at"]})
            if need > 0:
                raise ValueError(
                    "cannot preempt: only %d of %d required units are reserved on PM schedules"
                    % (short - need, short))
            # reserved -= short (stolen), on_hand -= qty (physically issued).
            conn.execute(
                "UPDATE spares SET reserved = reserved - ?, on_hand = on_hand - ? WHERE id = ?",
                (short, qty, spare_id))
        else:
            conn.execute("UPDATE spares SET on_hand = on_hand - ? WHERE id = ?",
                         (qty, spare_id))

        conn.execute(
            "INSERT INTO stock_movements (spare_id, wo_id, qty, kind, note, at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (spare_id, wo_id, qty,
             "EMERGENCY_ISSUE" if preempted else "ISSUE",
             "preempted from: " + ", ".join(p["machine_id"] for p in preempted) if preempted
             else "issued from available stock", at))

        after = conn.execute("SELECT * FROM spares WHERE id = ?", (spare_id,)).fetchone()
        new_available = after["on_hand"] - after["reserved"]
        if after["on_hand"] < 0 or after["reserved"] < 0 or new_available < 0:
            raise ValueError("stock invariant violated (on_hand >= reserved >= 0)")  # rolls back

        if preempted:
            detail = ", ".join(
                "%s PM (due %s) -%d" % (p["machine_id"], p["next_pm_at"][:16], p["qty"])
                for p in preempted)
            msg = ("EMERGENCY PREEMPTION for %s on %s: stole %d x %s from %s. "
                   "Those PMs are now AT_RISK - replan required."
                   % (wo_id, machine["id"], short, spare_id, detail))
            notify(conn, "reliability_eng", msg, at)
            notify(conn, "storekeeper", msg, at)

        pr_created = _ensure_open_pr(conn, dict(after), new_available, at)

        spare_out = dict(after)
        spare_out["available"] = new_available
        return {"spare": spare_out, "preempted": preempted,
                "pr_created": pr_created, "wo_id": wo_id, "qty": qty}


def approve_pr(pr_id):
    at = iso(now())
    with tx() as conn:
        pr = conn.execute("SELECT * FROM purchase_requisitions WHERE id = ?", (pr_id,)).fetchone()
        if pr is None:
            raise LookupError("unknown PR #%s" % pr_id)
        if pr["status"] != "OPEN":
            raise ValueError("PR #%s is %s - only OPEN PRs can be approved" % (pr_id, pr["status"]))
        conn.execute("UPDATE purchase_requisitions SET status = 'APPROVED', approved_at = ?"
                     " WHERE id = ?", (at, pr_id))
        notify(conn, "storekeeper",
               "PR #%s approved: %d x %s - arrange procurement."
               % (pr_id, pr["qty"], pr["spare_id"]), at)
        row = conn.execute("SELECT * FROM purchase_requisitions WHERE id = ?", (pr_id,)).fetchone()
    return dict(row)


def receive_pr(pr_id, qty=None):
    at = iso(now())
    with tx() as conn:
        pr = conn.execute("SELECT * FROM purchase_requisitions WHERE id = ?", (pr_id,)).fetchone()
        if pr is None:
            raise LookupError("unknown PR #%s" % pr_id)
        if pr["status"] not in ("OPEN", "APPROVED"):
            raise ValueError("PR #%s is %s - cannot receive stock" % (pr_id, pr["status"]))
        amount = qty if qty is not None else pr["qty"]
        if amount < 1:
            raise ValueError("received quantity must be >= 1")
        conn.execute("UPDATE purchase_requisitions SET status = 'RECEIVED', received_at = ?"
                     " WHERE id = ?", (at, pr_id))
        conn.execute("UPDATE spares SET on_hand = on_hand + ? WHERE id = ?", (amount, pr["spare_id"]))
        spare = conn.execute("SELECT * FROM spares WHERE id = ?", (pr["spare_id"],)).fetchone()
        conn.execute(
            "INSERT INTO stock_movements (spare_id, wo_id, qty, kind, note, at)"
            " VALUES (?, NULL, ?, 'PR_RECEIPT', ?, ?)",
            (pr["spare_id"], amount, "PR #%s" % pr_id, at))
        notify(conn, "reliability_eng",
               "Receipt posted: +%d x %s (PR #%s) - available now %d."
               % (amount, pr["spare_id"], pr_id, spare["on_hand"] - spare["reserved"]), at)
        row = conn.execute("SELECT * FROM purchase_requisitions WHERE id = ?", (pr_id,)).fetchone()
        spare_out = dict(spare)
        spare_out["available"] = spare["on_hand"] - spare["reserved"]
    return {"pr": dict(row), "spare": spare_out}
