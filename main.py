"""FastAPI app for the Maintenance Work-Order & Critical Spares Desk.

Run:  uvicorn main:app --host 0.0.0.0 --port 8080
(or)  python main.py
"""
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import database as db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Maintenance Work-Order & Critical Spares Desk", lifespan=lifespan)


# --------------------------------------------------------------------------
# Auth: signed HttpOnly session cookie carrying the PIN
# --------------------------------------------------------------------------

def get_user(request: Request) -> dict:
    token = request.cookies.get("session")
    pin = db.verify_token(token) if token else None
    user = db.get_user(db.hash_pin(pin)) if pin else None
    if user is None:
        raise HTTPException(status_code=401, detail="not logged in or session expired")
    return user


def require(*roles):
    def dep(request: Request) -> dict:
        user = get_user(request)
        if roles and user["role"] not in roles:
            raise HTTPException(
                status_code=403,
                detail="role '%s' cannot perform this action (needs %s)"
                       % (user["role"], ", ".join(roles)))
        return user
    return dep


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    raise exc


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------

class LoginIn(BaseModel):
    pin: str


class CreateWOIn(BaseModel):
    machine_id: str
    type: str
    description: str = ""


class TransitionIn(BaseModel):
    to: str


class ConsumeIn(BaseModel):
    spare_id: str
    wo_id: str
    qty: int = Field(default=1, ge=1)
    emergency_preempt: bool = False


class ReceiveIn(BaseModel):
    qty: int = Field(default=None)


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(BASE_DIR, "index.html"))


@app.post("/api/login")
def login(body: LoginIn):
    pin = body.pin.strip()
    user = db.get_user(db.hash_pin(pin))
    if user is None:
        raise HTTPException(status_code=401, detail="unknown PIN")
    resp = JSONResponse({"user": user})
    resp.set_cookie("session", db.make_token(pin), httponly=True,
                    samesite="lax", max_age=86400)
    return resp


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("session")
    return resp


@app.get("/api/dashboard")
def dashboard(user: dict = Depends(get_user)):
    payload = db.dashboard()
    payload["user"] = user
    return payload


@app.post("/api/wos")
def create_wo(body: CreateWOIn, user: dict = Depends(require("technician", "reliability_eng"))):
    try:
        return db.create_wo(body.machine_id, body.type, body.description)
    except (ValueError, LookupError) as exc:
        raise _err(exc)


@app.post("/api/wos/{wo_id}/transition")
def transition_wo(wo_id: str, body: TransitionIn,
                  user: dict = Depends(require("technician", "reliability_eng"))):
    try:
        return db.transition_wo(wo_id, body.to)
    except (ValueError, LookupError) as exc:
        raise _err(exc)


@app.post("/api/spares/consume")
def consume_spare(body: ConsumeIn,
                  user: dict = Depends(require("technician", "reliability_eng", "storekeeper"))):
    try:
        return db.consume_spare(body.spare_id, body.wo_id, body.qty, body.emergency_preempt)
    except (ValueError, LookupError) as exc:
        raise _err(exc)


@app.post("/api/prs/{pr_id}/approve")
def approve_pr(pr_id: int, user: dict = Depends(require("approver"))):
    try:
        return db.approve_pr(pr_id)
    except (ValueError, LookupError) as exc:
        raise _err(exc)


@app.post("/api/prs/{pr_id}/receive")
def receive_pr(pr_id: int, body: ReceiveIn = None,
               user: dict = Depends(require("storekeeper"))):
    try:
        q = body.qty if body is not None else None
        return db.receive_pr(pr_id, q)
    except (ValueError, LookupError) as exc:
        raise _err(exc)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
