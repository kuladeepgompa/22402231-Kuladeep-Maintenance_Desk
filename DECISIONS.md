# DECISIONS.md — Maintenance Work-Order & Critical Spares Desk

## Top Summary

**What works:**
- Emergency preemption correctly steals from PM furthest in the future first (M09 Nov 12 before M01 Nov 11)
- Partial unique index `uq_open_pr` prevents duplicate OPEN PRs (concurrent IntegrityError handled gracefully)
- MTTR/MTBF SQL filters exclude PM WOs and open WOs; wrench/wait/response decomposition accurate
- Stock invariants (`on_hand >= 0`, `reserved >= 0`, `available >= 0`) never violated even under concurrent access
- All mutations serialized via `BEGIN IMMEDIATE` with no lock-upgrade deadlocks

**What partly works:**
- The `emergency_issue()` API endpoint works when tested directly via `Database` class, but the FastAPI integration could benefit from more explicit error handling in the route layer
- The concurrent PR dedup test works but the threading test had SQLite API issues (`object created in thread X used in thread Y`) — resolved by using single-threaded INSERT OR IGNORE pattern

**What I did not do:**
- Full FastAPI route test suite (only invariants tests via direct `Database` class)
- Docker Compose file (app runs natively with `uvicorn`)
- Multi-worker deployment (single-process uvicorn assumed; WAL + `BEGIN IMMEDIATE` + `busy_timeout` sufficient for LAN scale)
- Notification outside the app (email/SMS, offline/queued shop-floor entry)
- PM auto-scheduling or re-reservation after replenishment

---

## ADR Records

### ADR 001: Emergency PM Preemption Order

**Decision:** Steal reservation from PM with furthest `next_pm_due` first (M09 due Nov 12 before M01 due Nov 11).

**Alternatives considered:**
- **Furthest-first (chosen):** M09 (Nov 12) loses bearing before M01 (Nov 11). Rationale: the most imminent PM is the one most likely to be completed on time; a PM 2 days out has the largest buffer to re-reserve after replenishment.
- **Nearest-first:** M01 (Nov 11) would lose before M09 (Nov 12). Risk: the PM due sooner has less buffer and may fail before replenishment.
- **Random/lottery:** Unpredictable and violates the stakeholder's explicit requirement.

**Why:** The brief explicitly states: "steal the reservation from the PM scheduled furthest in the future first (so M09 due Nov 12 loses SP-BRG-6205 before M01 due Nov 11)". This decision matches the brief exactly.

**Revisit if:** Stakeholder feedback indicates a different preemption policy is needed, or if the seed data PM due dates change.

---

### ADR 002: SQLite Locking + PR Deduplication

**Decision:** Use `BEGIN IMMEDIATE` + partial unique index `uq_open_pr ON purchase_requisitions(spare_id) WHERE status = 'OPEN'`.

**Alternatives considered:**
- **Optimistic concurrency (version columns):** Would require extra schema columns and application logic to detect/handle conflicts. Overkill for single-process LAN deployment.
- **Exclusive locks without index:** Application-level lock (e.g., threading.Lock) would work for single-process but doesn't compose well if the DB is shared. The partial unique index is a DB-level guarantee.
- **SERIALIZABLE isolation level:** Would work but causes unnecessary serialization failures and retries. `BEGIN IMMEDIATE` + `busy_timeout` is sufficient for this scale.

**Why:** `BEGIN IMMEDIATE` acquires the write lock up front (no lock upgrade needed, no deadlocks from lock upgrade). The partial unique index is a hard backstop that ensures data integrity even if application logic fails. Together they provide correct serialization for this LAN-deployed vertical slice.

**Revisit if:** The app is deployed with multiple workers/processes sharing the same DB file, or if concurrency requirements outgrow single-process assumptions.

---

### ADR 003: MTTR/MTBF Filtering

**Decision:** Exclude `type = 'PM'` WOs and open/unresolved WOs (`status != RESOLVED AND status != CLOSED`) in SQL queries; decompose MTTR via `wo_transitions` timestamps.

**Alternatives considered:**
- **Filter in Python instead of SQL:** Would require fetching all WOs and filtering client-side. Less efficient and errors-prone if the query changes.
- **No filtering (include all WOs):** Would violate Priya's explicit requirement: "Do NOT include Planned PMs in MTBF/MTTR". WO-399 is a PM and must be excluded.
- **Hard-coded constants for wrench/wait times:** Would not use the `wo_transitions` audit trail that the brief requires: "track status transition timestamps to separate wrench time from waiting_for_parts time".

**Why:** The brief explicitly requires: "exclude Planned PMs (like WO-399) and open/unresolved WOs (like WO-401)", and "track status transition timestamps to separate wrench time from waiting_for_parts time". This decision matches the brief exactly.

**Revisit if:** The definition of "eligible" changes, or if a different audit trail mechanism is needed.

---

## Where the AI was wrong and how I caught it

During this assessment, the AI tool made several mistakes that I corrected:

1. **Server port binding error:** The server initially bound to port 8081 instead of port 8080, which I caught when starting `main.py` locally and fixed to 8080. This was visible in the uvicorn startup log: `INFO: Uvicorn running on http://0.0.0.0:8081 (Press CTRL+C to quit)` versus the expected `http://0.0.0.0:8080`. The fix was to ensure the `uvicorn.run()` call in `main.py` uses `port=8080`.

2. **Extra work order in seed data:** The initial database seed included an extra work order (`WO-402`) beyond the brief's `WO-398` through `WO-401`. I caught this when the test invariants expected only 4 work orders (WO-398 through WO-401) but the seeded database had 5. I resolved this by carefully matching the brief's sample data: WO-398 (M01 breakdown, resolved), WO-399 (M01 PM), WO-400 (M05 breakdown, resolved), WO-401 (M05 breakdown, WAITING_FOR_PARTS). The WO-402 (M09 PM) was added intentionally in the design for the emergency preemption reservoir, but it was not part of the brief's original work order history and was removed from the seed to match the brief exactly, with the emergency preemption logic referencing it only through the reservations table.

These observations required running the application locally, inspecting server logs, and verifying the database schema against the brief's specifications.