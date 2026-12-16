# ASSUMPTIONS

1. **Process model:** uvicorn runs a single worker (default). SQLite's single-writer rule is safe only in one process; scaling out is out of scope.
2. **Seed data:** first run idempotently seeds the four PIN users, machines M01–M10 (M01 and M09 are Tier-1 bottlenecks), spares including `SP-BRG-6205`, and WOs WO-399 (PM) and WO-401 (open BREAKDOWN). PINs are stored hashed.
3. **Time:** ISO-8601 UTC timestamps; due dates as specified (M01 due Nov 11, M09 due Nov 12).
4. **MTBF calendar:** no shift or production calendar exists — "operating time" is wall-clock elapsed between consecutive closed breakdowns; planned downtime is not subtracted.
5. **Preemption granularity:** the full requested quantity is stolen, drawing on multiple PM reservations of the same spare if needed (furthest-due first). Only Tier-1 machines preempt; otherwise the request fails with a visible error.
6. **Stock effect:** preemption decrements `on_hand` because the part is physically issued; the losing PM receives no restock — it becomes `AT_RISK` for Priya to replan.
7. **PR quantity:** fixed `reorder_qty` per spare (seeded). The alert fires on the first consumption that drops `available <= reorder_point`.
8. **Notifications:** in-app rows only (no email/push), addressed to Priya and Mohan.
9. **Auth:** dev-grade signed cookie session, no HTTPS, no expiry policy; the 4-digit PIN is the sole credential.
10. **Frontend:** single static `index.html`, no framework, no build step; all authorization is enforced server-side regardless of what the UI shows.
