# My Approach - Maintenance Work-Order & Critical Spares Desk

I started by reading the stakeholder notes carefully and writing DESIGN.md and ASSUMPTIONS.md before generating any code. My main goal was to keep the system simple and reliable on a single LAN server without Docker or heavy frontend build tools, so I chose Python FastAPI, SQLite in WAL mode, and a plain HTML/JS interface on port 8080.

The hardest trade-off in the brief was balancing Arun's need for instant 2 AM emergency part access against Mohan's stock rules and Priya's PM schedule. I handled this using SQLite BEGIN IMMEDIATE transactions so two technicians cannot grab the last part at the same time, and a partial unique index on open purchase requisitions so low-stock alerts only trigger once. For emergency overrides on Tier-1 breakdowns, the system takes reserved stock from the scheduled PM furthest in the future first (M09 on Nov 12 before M01 on Nov 11) and immediately marks that PM as AT_RISK while notifying Priya and Mohan.

For reliability metrics, I filtered out planned PMs (WO-399) and open work orders (WO-401) from MTTR and MTBF, and tracked transition timestamps separately so Priya can see wrench time versus waiting-for-parts time.

While testing locally, I caught that the generated server defaulted to port 8081 instead of 8080 and that the seed script added an extra work order (WO-402). I fixed the port binding, verified the UI on localhost:8080, and ran unit and concurrency tests to confirm all stock invariants held.
