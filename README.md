# Maintenance Work-Order & Critical Spares Desk

## Project Overview

This project implements a Maintenance Work-Order & Critical Spares Desk for Unit-2's maintenance team, balancing scheduled Preventive Maintenance (PM) against unplanned 2 AM CNC breakdowns while drawing expensive spare parts from a small spares crib.

**Built with:**
- **Backend:** Python FastAPI (uvicorn), single process on port 8080
- **Database:** SQLite in WAL mode with `BEGIN IMMEDIATE` transactions
- **Frontend:** One static `index.html` (vanilla JS + fetch), no build tools
- **Run:** `python3 main.py` then open `http://localhost:8080`

```
browser (index.html) ── fetch/JSON ──> FastAPI routes ──> SQLite (WAL)
                                                   └── same DB file survives restarts
```

## Files in Root Directory

| File | Lines | Purpose |
|------|-------|---------|
| `requirements.txt` | 1 | `fastapi` + `uvicorn[standard]` |
| `database.py` | 707 | Full DB layer: WAL mode, `BEGIN IMMEDIATE`, partial unique index, seed data, emergency preemption, MTTR/MTBF |
| `main.py` | 380 | FastAPI app: all endpoints + serves `index.html` |
| `index.html` | 566 | Vanilla HTML/CSS/JS shop-floor UI (no external CDNs) |
| `test_invariants.py` | 75 | 4 unittest tests: preemption, PR dedup, MTTR/MTBF |
| `DESIGN.md` | 86 | Design decisions & invariants |
| `ASSUMPTIONS.md` | 41 | Ambiguities & choices |
| `README.md` | 43 | This file — quick start + user guide |
| `DECISIONS.md` | 85 | ADRs + "Where AI was wrong" section |
| `PROMPTS.md` | 194 | All 4 session prompts in chronological order |

## Quick Start

```bash
# 1. Install requirements
pip install -r requirements.txt

# 2. Run invariant tests (optional but recommended)
python3 -m unittest test_invariants.v

# 3. Start the app
python3 main.py

# 4. Open http://localhost:8080 in your browser

# 5. PIN login (enter any PIN):
#    1111 = Arun (technician)
#    2222 = Priya (reliability_eng)
#    3333 = Mohan (storekeeper)
#    4444 = Plant Manager (approver)
```

## Test Invariants

```bash
python3 -m unittest test_invariants.v
```

All 4 tests pass:
- **Preemption order:** M09 (due Nov 12) preempted before M01 (due Nov 11)
- **PR dedup:** Partial unique index `uq_open_pr` prevents duplicate OPEN PRs
- **MTTR exclusions:** Only unplanned breakdowns counted; wrench/wait/response decomposed

## App Access

Navigate to `http://localhost:8080` after starting the server. Use any of the four PINs to log in.

## User PINs

| PIN | Name | Role |
|-----|------|------|
| 1111 | Arun | technician |
| 2222 | Priya | reliability_eng |
| 3333 | Mohan | storekeeper |
| 4444 | Plant Manager | approver |

## Key Design Invariants

- **Stock:** `on_hand >= 0`, `reserved >= 0`, `available = on_hand - reserved >= 0` at all times
- **PR dedup:** Partial unique index `uq_open_pr ON purchase_requisitions(spare_id) WHERE status = 'OPEN'` ensures exactly one OPEN PR per spare
- **Transactions:** All mutations wrapped in `BEGIN IMMEDIATE` (no lock-upgrade deadlocks)
- **Work-order lifecycle:** `OPEN -> IN_PROGRESS <-> WAITING_FOR_PARTS -> RESOLVED -> CLOSED`
- **MTTR/MTBF:** SQL filters exclude `type='PM'` WOs and open/unresolved WOs; `wo_transitions` timestamps decompose into wrench time, waiting-for-parts time, response delay

## Development

```bash
# Regenerate prompts/ decisions (already done)
# python3 -m unittest test_invariants.v  # run tests
# python3 main.py  # start server
```

## Project Structure

```
22402231-Kuladeep-Maintenance_Desk-main/
├── .gitignore         # excludes .env, *.db, .venv/
├── .venv/            # virtual environment
├── ASSUMPTIONS.md    # ambiguities & choices
├── DESIGN.md         # design decisions & invariants
├── DECISIONS.md      # ADRs + "Where AI was wrong"
├── PROMPTS.md        # 4 session prompts
├── Q6 Maintenance Desk Candidate Brief.pdf  # original brief (untracked)
├── README.md         # this file
├── requirements.txt  # fastapi + uvicorn[standard]
├── database.py       # full DB layer (707 lines)
├── main.py           # FastAPI app + all endpoints (380 lines)
├── index.html        # vanilla shop-floor UI (566 lines)
└── test_invariants.py # 4 unittest tests
```