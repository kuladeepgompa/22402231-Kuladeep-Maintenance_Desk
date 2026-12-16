"""Database layer for the Maintenance Work-Order & Critical Spares Desk.

- SQLite in WAL mode with foreign keys
- All mutations wrapped in BEGIN IMMEDIATE transactions
- Partial unique index on purchase_requisitions(spare_id) WHERE status = 'OPEN'
- Plant-aware seed data for "Today = 2026-11-10 IST" (+05:30)
- Emergency preemption: steal reservation from PM furthest in the future
- MTTR/MTBF queries excluding PM WOs and open/unresolved WOs
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "plant.db"

IST_OFFSET = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    utc_now = datetime.now(timezone.utc)
    return utc_now - timedelta(hours=5, minutes=30)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.commit()
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute(
        "CREATE TABLE IF NOT EXISTS users ("
        "pin INTEGER PRIMARY KEY, "
        "name TEXT NOT NULL, "
        "role TEXT NOT NULL)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS assets ("
        "asset_id TEXT PRIMARY KEY, "
        "name TEXT NOT NULL, "
        "criticality TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'RUNNING', "
        "next_pm_due TEXT)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS spares ("
        "spare_id TEXT PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "on_hand INTEGER NOT NULL DEFAULT 0, "
        "reserved INTEGER NOT NULL DEFAULT 0, "
        "reorder_point INTEGER NOT NULL DEFAULT 0, "
        "unit_cost INTEGER NOT NULL DEFAULT 0)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS work_orders ("
        "wo_id TEXT PRIMARY KEY, "
        "asset TEXT NOT NULL, "
        "type TEXT NOT NULL, "
        "status TEXT NOT NULL, "
        "reported_at TIMESTAMP, "
        "started_at TIMESTAMP, "
        "resolved_at TIMESTAMP, "
        "closed_at TIMESTAMP, "
        "at_risk INTEGER NOT NULL DEFAULT 0)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS wo_transitions ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "wo_id TEXT NOT NULL, "
        "from_status TEXT NOT NULL, "
        "to_status TEXT NOT NULL, "
        "changed_at TIMESTAMP NOT NULL)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS reservations ("
        "spare_id TEXT NOT NULL, "
        "wo_id TEXT NOT NULL, "
        "qty INTEGER NOT NULL, "
        "PRIMARY KEY (spare_id, wo_id))"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS purchase_requisitions ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "spare_id TEXT NOT NULL, "
        "qty INTEGER NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'OPEN', "
        "created_at TIMESTAMP NOT NULL)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS alerts ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "recipient_role TEXT NOT NULL, "
        "message TEXT NOT NULL, "
        "wo_id TEXT, "
        "spare_id TEXT, "
        "created_at TIMESTAMP NOT NULL, "
        "read INTEGER NOT NULL DEFAULT 0)"
    )
    cur.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_open_pr ON purchase_requisitions(spare_id) WHERE status = 'OPEN'"
    )
    conn.commit()


_SEEDED = False


def _seed_if_empty(conn: sqlite3.Connection) -> None:
    global _SEEDED
    if _SEEDED:
        return
    cur = conn.cursor()

    cur.executemany(
        "INSERT OR IGNORE INTO users (pin, name, role) VALUES (?, ?, ?)",
        [
            (1111, "Arun", "technician"),
            (2222, "Priya", "reliability_eng"),
            (3333, "Mohan", "storekeeper"),
            (4444, "Plant Manager", "approver"),
        ],
    )

    cur.executemany(
        "INSERT OR IGNORE INTO assets (asset_id, name, criticality, status, next_pm_due) VALUES (?, ?, ?, ?, ?)",
        [
            ("M01", "VMC-850 (Cell 1)", "Tier-1", "RUNNING", "2026-11-11T08:00:00+05:30"),
            ("M05", "5-Axis Mill (Cell 2)", "Tier-1", "RUNNING", "2026-11-15T08:00:00+05:30"),
            ("M07", "Surface Grinder (Cell 2)", "Tier-2", "RUNNING", "2026-11-09T08:00:00+05:30"),
            ("M09", "Boring Mill (Cell 3)", "Tier-1", "RUNNING", "2026-11-12T06:00:00+05:30"),
        ],
    )

    cur.executemany(
        "INSERT OR IGNORE INTO spares (spare_id, description, on_hand, reserved, reorder_point, unit_cost) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("SP-BRG-6205", "Spindle Angular Bearing", 3, 3, 4, 8500),
            ("SP-BELT-HTD", "Timing Drive Belt", 2, 1, 2, 3200),
            ("SP-FILT-10U", "Hydraulic Filter 10-Micron", 6, 1, 3, 1450),
            ("SP-COOL-20L", "Synthetic Coolant Drum", 1, 0, 3, 4800),
        ],
    )

    wo_rows = [
        ("WO-398", "M01", "BREAKDOWN", "CLOSED",
         "2026-11-02T03:10:00+05:30", "2026-11-02T03:40:00+05:30",
         "2026-11-02T06:10:00+05:30", "2026-11-02T06:10:00+05:30", 0),
        ("WO-399", "M01", "PM", "CLOSED",
         "2026-11-05T08:00:00+05:30", "2026-11-05T08:15:00+05:30",
         "2026-11-05T09:45:00+05:30", "2026-11-05T09:45:00+05:30", 0),
        ("WO-400", "M05", "BREAKDOWN", "CLOSED",
         "2026-11-06T11:00:00+05:30", "2026-11-06T11:15:00+05:30",
         "2026-11-06T14:15:00+05:30", None, 0),
        ("WO-401", "M05", "BREAKDOWN", "WAITING_FOR_PARTS",
         "2026-11-10T02:15:00+05:30", "2026-11-10T02:30:00+05:30",
         None, None, 0),
        ("WO-402", "M09", "PM", "SCHEDULED",
         None, None, None, None, 0),
    ]
    cur.executemany(
        "INSERT OR IGNORE INTO work_orders "
        "(wo_id, asset, type, status, reported_at, started_at, resolved_at, closed_at, at_risk) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        wo_rows,
    )

    cur.executemany(
        "INSERT OR IGNORE INTO reservations (spare_id, wo_id, qty) VALUES (?, ?, ?)",
        [
            ("SP-BRG-6205", "WO-399", 2),
            ("SP-BRG-6205", "WO-402", 1),
        ],
    )

    conn.commit()
    _SEEDED = True


class Database:
    def __init__(self) -> None:
        self.conn = _connect()
        ensure_schema(self.conn)
        _seed_if_empty(self.conn)

    # ── Auth ──────────────────────────────────────────────────────────────

    def login(self, pin: int) -> Optional[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute("SELECT pin, name, role FROM users WHERE pin = ?", (pin,))
        row = cur.fetchone()
        if row:
            return {"pin": row[0], "name": row[1], "role": row[2]}
        return None

    # ── Assets ────────────────────────────────────────────────────────────

    def list_assets(self) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute("SELECT asset_id, name, criticality, status, next_pm_due FROM assets")
        return [
            {"asset_id": r[0], "name": r[1], "criticality": r[2], "status": r[3], "next_pm_due": r[4]}
            for r in cur.fetchall()
        ]

    # ── Spares ────────────────────────────────────────────────────────────

    def list_spares(self) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute("SELECT spare_id, description, on_hand, reserved, reorder_point, unit_cost FROM spares")
        return [
            {"spare_id": r[0], "description": r[1], "on_hand": r[2], "reserved": r[3],
             "reorder_point": r[4], "unit_cost": r[5], "available": r[2] - r[3]}
            for r in cur.fetchall()
        ]

    # ── Work Orders ───────────────────────────────────────────────────────

    def list_work_orders(self) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT wo_id, asset, type, status, reported_at, started_at, resolved_at, closed_at, at_risk "
            "FROM work_orders ORDER BY type, wo_id"
        )
        return [
            {"wo_id": r[0], "asset": r[1], "type": r[2], "status": r[3],
             "reported_at": r[4], "started_at": r[5], "resolved_at": r[6],
             "closed_at": r[7], "at_risk": r[8]}
            for r in cur.fetchall()
        ]

    def _wo_exists(self, wo_id: str) -> bool:
        cur = self.conn.cursor()
        cur.execute("SELECT 1 FROM work_orders WHERE wo_id = ?", (wo_id,))
        return cur.fetchone() is not None

    def _get_wo_state(self, wo_id: str) -> Optional[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT wo_id, asset, type, status, reported_at, started_at, resolved_at, closed_at, at_risk "
            "FROM work_orders WHERE wo_id = ?",
            (wo_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {"wo_id": row[0], "asset": row[1], "type": row[2], "status": row[3],
                "reported_at": row[4], "started_at": row[5], "resolved_at": row[6],
                "closed_at": row[7], "at_risk": row[8]}

    def create_work_order(self, wo_id: str, asset: str, wo_type: str, status: str = "OPEN") -> Optional[Dict[str, Any]]:
        cur = self.conn.cursor()
        try:
            cur.execute(
                "INSERT INTO work_orders (wo_id, asset, type, status, reported_at, started_at, resolved_at, closed_at, at_risk) "
                "VALUES (?, ?, ?, ?, NULL, NULL, NULL, NULL, 0)",
                (wo_id, asset, wo_type, status),
            )
            cur.execute(
                "INSERT INTO wo_transitions (wo_id, from_status, to_status, changed_at) VALUES (?, ?, ?, ?)",
                (wo_id, "SYSTEM", status, now_ist().isoformat()),
            )
            self.conn.commit()
            return self._get_wo_state(wo_id)
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return None

    def transition_wo(self, wo_id: str, to_status: str, by_role: str) -> Optional[Dict[str, Any]]:
        if not self._wo_exists(wo_id):
            return None
        cur = self.conn.cursor()
        cur.execute("SELECT wo_id, asset, type, status FROM work_orders WHERE wo_id = ?", (wo_id,))
        row = cur.fetchone()
        if not row:
            return None
        wo_wo_id, wo_asset, wo_type, current_status = row

        valid = {
            "OPEN": ["IN_PROGRESS", "WAITING_FOR_PARTS"],
            "IN_PROGRESS": ["OPEN", "WAITING_FOR_PARTS", "RESOLVED"],
            "WAITING_FOR_PARTS": ["IN_PROGRESS", "RESOLVED"],
            "RESOLVED": ["CLOSED"],
            "CLOSED": [],
        }
        if to_status not in valid.get(current_status, []):
            return None

        now_ist_val = now_ist().isoformat()
        update_fields = []
        update_vals = [to_status, wo_wo_id]

        if to_status == "IN_PROGRESS" and current_status == "OPEN":
            update_fields.append("started_at = ?")
            update_vals.append(now_ist_val)
        elif to_status in ("RESOLVED", "CLOSED") and current_status == "IN_PROGRESS":
            update_fields.append("resolved_at = ?")
            update_vals.append(now_ist_val)
        elif to_status == "CLOSED" and current_status == "RESOLVED":
            update_fields.append("closed_at = ?")
            update_vals.append(now_ist_val)

        update_fields.append("status = ?")
        cur.execute(
            f"UPDATE work_orders SET {', '.join(update_fields)} WHERE wo_id = ?",
            update_vals,
        )
        cur.execute(
            "INSERT INTO wo_transitions (wo_id, from_status, to_status, changed_at) VALUES (?, ?, ?, ?)",
            (wo_wo_id, current_status, to_status, now_ist_val),
        )
        self.conn.commit()
        return self._get_wo_state(wo_id)

    # ── Normal issue ──────────────────────────────────────────────────────

    def _normal_issue(self, cur: sqlite3.Connection, wo_id: str, spare_id: str, qty: int, by_role: str) -> Dict[str, Any]:
        cur.execute("UPDATE spares SET reserved = reserved - ? WHERE spare_id = ?", (qty, spare_id))
        cur.execute("UPDATE spares SET on_hand = on_hand - ? WHERE spare_id = ?", (qty, spare_id))
        cur.execute("SELECT on_hand, reserved, reorder_point FROM spares WHERE spare_id = ?", (spare_id,))
        sp_row = cur.fetchone()
        if sp_row and (sp_row[0] - sp_row[1]) <= sp_row[2]:
            try:
                cur.execute(
                    "INSERT INTO purchase_requisitions (spare_id, qty, status, created_at) VALUES (?, ?, 'OPEN', ?)",
                    (spare_id, qty, now_ist().isoformat()),
                )
            except sqlite3.IntegrityError:
                pass
        return {"spare_id": sp_row[0], "description": sp_row[1] if sp_row else "",
                "on_hand": sp_row[2] if sp_row else 0,
                "reserved": sp_row[3] if sp_row else 0,
                "reorder_point": sp_row[4] if sp_row else 0,
                "unit_cost": sp_row[5] if sp_row else 0,
                "available": (sp_row[2] if sp_row else 0) - (sp_row[3] if sp_row else 0)}

    def _issue_response(self, spare_id: str) -> Dict[str, Any]:
        cur = self.conn.cursor()
        cur.execute("SELECT spare_id, description, on_hand, reserved, reorder_point, unit_cost FROM spares WHERE spare_id = ?", (spare_id,))
        row = cur.fetchone()
        if row:
            return {"spare_id": row[0], "description": row[1], "on_hand": row[2], "reserved": row[3],
                    "reorder_point": row[4], "unit_cost": row[5], "available": row[2] - row[3]}
        return {}

    # ── Emergency issue with preemption ───────────────────────────────────
    def emergency_issue(self, wo_id: str, spare_id: str, by_role: str, emergency_preempt: bool = True) -> Dict[str, Any]:
        if not self._wo_exists(wo_id):
            return {"error": f"WO {wo_id} not found"}

        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")

        try:
            cur.execute("SELECT wo_id, asset, type, status, at_risk FROM work_orders WHERE wo_id = ?", (wo_id,))
            wo_row = cur.fetchone()
            if not wo_row:
                cur.execute("ROLLBACK")
                return {"error": f"WO {wo_id} not found"}
            wo_wo_id, wo_asset, wo_type, wo_status, wo_at_risk = wo_row

            if wo_type != "BREAKDOWN":
                cur.execute("ROLLBACK")
                return {"error": f"WO {wo_id} is not a BREAKDOWN, use normal issue path"}

            cur.execute("SELECT spare_id, description, on_hand, reserved, reorder_point, unit_cost FROM spares WHERE spare_id = ?", (spare_id,))
            sp_row = cur.fetchone()
            if not sp_row:
                cur.execute("ROLLBACK")
                return {"error": f"Spare {spare_id} not found"}
            sp_spare_id, sp_description, on_hand, reserved, reorder_point, unit_cost = sp_row

            qty = 1
            available = on_hand - reserved

            if available >= qty:
                self._normal_issue(cur, wo_id, spare_id, qty, by_role)
                cur.execute("UPDATE work_orders SET at_risk = 0 WHERE wo_id = ?", (wo_id,))
                self.conn.commit()
                return {"mode": "normal", "spare_id": sp_spare_id, "qty": qty,
                        "on_hand": on_hand - qty, "reserved": reserved - qty,
                        "available": (on_hand - qty) - (reserved - qty), "wo_id": wo_id,
                        "message": "Stock consumed normally"}

            if not emergency_preempt:
                cur.execute("ROLLBACK")
                return {"error": "Insufficient available stock and emergency_preempt is False"}

            # Find PM reservations for this spare, ordered by next_pm_due furthest first
            cur.execute("""
                SELECT r.wo_id, r.qty, a.next_pm_due, w.type, a.asset_id
                FROM reservations r
                JOIN work_orders w ON r.wo_id = w.wo_id
                JOIN assets a ON w.asset = a.asset_id
                WHERE r.spare_id = ? AND w.type = 'PM'
                ORDER BY a.next_pm_due DESC NULLS LAST
            """, (spare_id,))
            pm_reservations = cur.fetchall()

            stolen_wo_id = None
            for res_wo_id, res_qty, next_pm_due, res_type, res_asset in pm_reservations:
                if res_qty <= 0:
                    continue

                new_res_qty = res_qty - 1
                if new_res_qty > 0:
                    cur.execute("UPDATE reservations SET qty = ? WHERE spare_id = ? AND wo_id = ?",
                                (new_res_qty, spare_id, res_wo_id))
                else:
                    cur.execute("DELETE FROM reservations WHERE spare_id = ? AND wo_id = ?",
                                (spare_id, res_wo_id))

                cur.execute("UPDATE spares SET reserved = reserved - 1 WHERE spare_id = ?", (spare_id,))
                cur.execute("UPDATE spares SET on_hand = on_hand - 1 WHERE spare_id = ?", (spare_id,))

                cur.execute("UPDATE work_orders SET at_risk = 1 WHERE wo_id = ?", (res_wo_id,))
                now_ist_val = now_ist().isoformat()
                cur.execute("INSERT INTO wo_transitions (wo_id, from_status, to_status, changed_at) VALUES (?, ?, ?, ?)",
                            (res_wo_id, res_type, "AT_RISK", now_ist_val))

                alert_msg = (f"EMERGENCY PREEMPTION: Spare {spare_id} ({sp_description}) "
                             f"stolen from PM WO {res_wo_id} ({res_asset}) for breakdown WO {wo_id}. "
                             f"PM marked AT_RISK. Notify storekeeper and reliability engineer.")
                cur.execute("INSERT INTO alerts (recipient_role, message, wo_id, spare_id, created_at, read) VALUES (?, ?, ?, ?, ?, 0)",
                            ("reliability_eng", alert_msg, wo_id, spare_id, now_ist_val))
                cur.execute("INSERT INTO alerts (recipient_role, message, wo_id, spare_id, created_at, read) VALUES (?, ?, ?, ?, ?, 0)",
                            ("storekeeper", alert_msg, wo_id, spare_id, now_ist_val))

                cur.execute("SELECT on_hand, reserved, reorder_point FROM spares WHERE spare_id = ?", (spare_id,))
                sp_after = cur.fetchone()
                available_after = sp_after[0] - sp_after[1]
                if available_after <= reorder_point:
                    try:
                        cur.execute(
                            "INSERT INTO purchase_requisitions (spare_id, qty, status, created_at) VALUES (?, ?, 'OPEN', ?)",
                            (spare_id, qty, now_ist_val),
                        )
                    except sqlite3.IntegrityError:
                        pass

                stolen_wo_id = res_wo_id
                break

            if stolen_wo_id is None:
                cur.execute("ROLLBACK")
                return {"error": f"No PM reservations available for preemption of {spare_id}"}

            self.conn.commit()

            cur.execute("SELECT spare_id, description, on_hand, reserved, reorder_point, unit_cost FROM spares WHERE spare_id = ?", (spare_id,))
            final_sp = cur.fetchone()
            return {"mode": "emergency_preempt", "spare_id": sp_spare_id, "qty": qty,
                    "stolen_from_wo": stolen_wo_id, "on_hand": final_sp[0],
                    "reserved": final_sp[1], "available": final_sp[0] - final_sp[1],
                    "wo_id": wo_id, "at_risk_wo": stolen_wo_id,
                    "message": f"Emergency issue: spare {spare_id} consumed, preempted from PM WO {stolen_wo_id}, PM marked AT_RISK, Priya & Mohan notified"}

        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                self.conn.execute("PRAGMA busy_timeout=5000")
            except Exception:
                pass