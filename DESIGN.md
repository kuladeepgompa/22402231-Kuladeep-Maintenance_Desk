# DESIGN — The Maintenance Work-Order & Critical Spares Desk

## Stack
Single Python process: FastAPI + uvicorn on `:8080`; SQLite with `PRAGMA journal_mode=WAL`, `busy_timeout=5000`, `foreign_keys=ON`. One `index.html` (vanilla JS + `fetch`) served at `/` via `FileResponse`. No Docker, no npm, no build: `uvicorn app:app --port 8080` is the entire deploy. **Justification:** WAL gives concurrent readers with one writer, matching a single-worker process; `BEGIN IMMEDIATE` acquires the write lock up front, so read-then-write paths never hit `SQLITE_BUSY` lock-upgrade deadlocks.

## Schema (core)
`users`, `machines(tier, is_bottleneck)`, `spares(on_hand, reserved, reorder_point, reorder_qty)` with `CHECK(on_hand>=0)` and `CHECK(reserved>=0)`, `work_orders(type, machine_id, due_at, status)`, `wo_transitions(reported_at, started_at, waiting_parts_at, resumed_at, resolved_at, closed_at)`, `stock_movements`, `purchase_requisitions(spare_id, status)`, `notifications`. `available` is always computed as `on_hand - reserved` — never stored, never trusted from the client.

## Auth
PIN login → signed HttpOnly session cookie: `1111` Arun (technician), `2222` Priya (reliability_eng), `3333` Mohan (storekeeper), `4444` Plant Manager (approver). Role checks are server-side: stock edits require storekeeper; PR approval/close requires approver.

## Emergency preemption (atomic)
Inside one `BEGIN IMMEDIATE` transaction:
1. Assert the WO is a BREAKDOWN on a Tier-1 machine and the part has `available == 0 && reserved > 0`.
2. Select the PM reservation with the **furthest** `due_at` (tie-break: highest WO id) — M09 (Nov 12) loses `SP-BRG-6205` before M01 (Nov 11).
3. `reserved -= qty`, `on_hand -= qty` (part is physically issued to the breakdown).
4. Set that PM's status to `AT_RISK` and append its transition row.
5. Insert notifications for Priya and Mohan in the same transaction.

Any failure rolls back everything; the invariant `on_hand >= reserved >= 0` is never observable in a violated state.

## Duplicate PR prevention
`CREATE UNIQUE INDEX ux_pr_open ON purchase_requisitions(spare_id) WHERE status='OPEN'`. Stock consumption runs in `BEGIN IMMEDIATE`; when computed `available <= reorder_point` it executes `INSERT OR IGNORE`. Concurrent consumers serialize on the write lock; the partial unique index is the second gate — at most one OPEN PR per spare.

## MTTR / MTBF
Only closed BREAKDOWN WOs enter the averages; `type='PM'` (WO-399) and non-closed WOs (WO-401) are excluded.
- `wrench_time` = Σ(`resumed_at − started_at`); `waiting_for_parts_time` = Σ(`resumed_at − waiting_parts_at`), paired per wait cycle.
- **MTTR** = avg(`resolved_at − reported_at`) over closed BREAKDOWN WOs.
- **MTBF** = per asset, avg elapsed operating time between consecutive closed BREAKDOWN WOs (`next.reported_at − prev.resolved_at`).
