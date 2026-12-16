# Maintenance Work-Order & Critical Spares Desk

## Quick Start

```bash
# 1. Install requirements
pip install -r requirements.txt

# 2. Run test invariants
python3 -m unittest test_invariants.v

# 3. Start the app
python3 main.py

# 4. Open http://localhost:8080 in your browser

# 5. PIN login (enter any PIN at the login prompt):
#    1111 = Arun (technician)
#    2222 = Priya (reliability_eng)
#    3333 = Mohan (storekeeper)
#    4444 = Plant Manager (approver)
```

## Overview

This is a Maintenance Work-Order & Critical Spares Desk built with Python FastAPI, SQLite (WAL mode), and a single vanilla `index.html` served at `http://localhost:8080`. No Docker or frontend build tools are required.

The system models Unit-2's maintenance team balancing scheduled Preventive Maintenance (PM) against unplanned 2 AM CNC breakdowns while drawing expensive spare parts from a small spares crib.

**Key invariants enforced in the database:**
- `on_hand >= 0`, `reserved >= 0`, `available = on_hand - reserved >= 0` at all times
- Partial unique index `uq_open_pr ON purchase_requisitions(spare_id) WHERE status = 'OPEN'` ensures exactly one OPEN PR per spare
- All mutations wrapped in `BEGIN IMMEDIATE` transactions for serialization without lock-upgrade deadlocks
- Work-order status transitions: `OPEN -> IN_PROGRESS <-> WAITING_FOR_PARTS -> RESOLVED -> CLOSED`
- MTTR/MTBF eligibility: only unplanned breakdowns (excluding PM WOs and open/unresolved WOs); wrench time vs. waiting-for-parts time separated via `wo_transitions` audit trail

## Running Tests

```bash
python3 -m unittest test_invariants.v
```

## App Access

Navigate to `http://localhost:8080` after starting the server. Use any of the four PINs to log in.

## User PINs

| PIN | Name | Role |
|-----|------|------|
| 1111 | Arun | technician |
| 2222 | Priya | reliability_eng |
| 3333 | Mohan | storekeeper |
| 4444 | Plant Manager | approver |