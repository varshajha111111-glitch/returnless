import asyncio, hashlib, hmac, json, os, secrets, time
from pathlib import Path
from typing import Literal, Optional
import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from . import agents, db, engine

app = FastAPI(title="ReturnLess API", version="0.1.0",
              description="Returns intelligence for marketplaces. Rules compute, agents explain, humans approve. No shopper personal data is stored; tool users have accounts (name, email, hashed password).")
API_KEY = os.getenv("API_KEY", "")
WEBHOOK_URL = os.getenv("WEBHOOK_URL", ""); WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
# Demo mode: with no real customer system, approved plans go to a simulated seller inbox on this same server.
DEMO_INBOX = os.getenv("DEMO_INBOX") == "1" and not WEBHOOK_URL
if DEMO_INBOX:
    WEBHOOK_URL = f"http://127.0.0.1:{os.getenv('PORT', '8000')}/demo/webhook"
    WEBHOOK_SECRET = WEBHOOK_SECRET or secrets.token_hex(16)
if os.getenv("ALLOWED_ORIGINS"):   # only needed when the page is hosted on a different site
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in os.environ["ALLOWED_ORIGINS"].split(",")], allow_methods=["GET", "POST"], allow_headers=["x-api-key", "authorization", "content-type"])
ROOT = Path(__file__).resolve().parents[1]
PAGE = Path(os.getenv("WEB_PAGE", ROOT.parent / "web" / "index.html"))
db.x("insert or replace into datasets values(?,?,?,?,?)", ("demo", "Synthetic demo marketplace", time.time(), "[]", (ROOT / "sample" / "demo_products.json").read_text()))


# ---------- accounts ----------
# People sign up with name, email and password. Passwords are stored only as salted scrypt hashes; login tokens are
# stored only as SHA-256 hashes, so a database leak reveals neither. The X-API-Key still works (admin and scripts).
SESSION_DAYS = 7
SIGNUP_CODE = os.getenv("SIGNUP_CODE", "")   # optional: if set, people need this code to create an account
_fails: dict = {}


def _pw_hash(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + "$" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()


def _pw_ok(pw: str, stored: str) -> bool:
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(_pw_hash(pw, bytes.fromhex(salt)), stored)


def _tok(t: str) -> str: return hashlib.sha256(t.encode()).hexdigest()


def _new_session(user_id: str) -> str:
    t = secrets.token_urlsafe(32); now = time.time()
    db.x("insert into sessions values(?,?,?,?)", (_tok(t), user_id, now, now + SESSION_DAYS * 86400))
    return t


def _user_for(token: str):
    r = db.q("select u.id, u.email, u.name from sessions s join users u on u.id = s.user_id where s.token=? and s.expires>?", (_tok(token), time.time()))
    return r[0] if r else None


def auth(x_api_key: str = Header(default=""), authorization: str = Header(default="")):
    if authorization[:7].lower() == "bearer ":
        u = _user_for(authorization[7:].strip())
        if u: return u["email"]
        raise HTTPException(401, "Your login has expired. Please log in again.")
    if not API_KEY: return "local user"
    if x_api_key and hmac.compare_digest(x_api_key, API_KEY): return "api-key"
    raise HTTPException(401, "Please log in (or send the X-API-Key header).")


EMAIL = r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$"
class Signup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=80); email: str = Field(max_length=254, pattern=EMAIL)
    password: str = Field(min_length=8, max_length=200); invite_code: Optional[str] = Field(default=None, max_length=100)
class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254); password: str = Field(max_length=200)


@app.post("/v1/auth/signup", summary="Create an account. Returns a login token.")
def signup(b: Signup):
    if SIGNUP_CODE and not hmac.compare_digest(b.invite_code or "", SIGNUP_CODE): raise HTTPException(403, "This sign-up needs an invite code.")
    email, name = b.email.strip().lower(), b.name.strip()
    if db.q("select id from users where email=?", (email,)): raise HTTPException(409, "An account with this email already exists. Please log in.")
    uid = db.uid("usr")
    db.x("insert into users values(?,?,?,?,?)", (uid, email, name, _pw_hash(b.password), time.time()))
    db.audit(email, "account_created", {"user": uid})
    return {"token": _new_session(uid), "user": {"name": name, "email": email}}


@app.post("/v1/auth/login", summary="Log in with email and password. Returns a login token.")
def login(b: Login):
    email, now = b.email.strip().lower(), time.time()
    recent = [t for t in _fails.get(email, []) if now - t < 900]
    if len(recent) >= 5: raise HTTPException(429, "Too many wrong tries. Please wait 15 minutes and try again.")
    r = db.q("select id, name, pw from users where email=?", (email,))
    if not r or not _pw_ok(b.password, r[0]["pw"]):
        _fails[email] = recent + [now]; raise HTTPException(401, "Email or password is not right.")
    _fails.pop(email, None); db.audit(email, "login", {})
    return {"token": _new_session(r[0]["id"]), "user": {"name": r[0]["name"], "email": email}}


@app.get("/v1/auth/me")
def me(authorization: str = Header(default="")):
    u = _user_for(authorization[7:].strip()) if authorization[:7].lower() == "bearer " else None
    if not u: raise HTTPException(401, "Not logged in.")
    return {"name": u["name"], "email": u["email"]}


@app.post("/v1/auth/logout")
def logout(authorization: str = Header(default="")):
    if authorization[:7].lower() == "bearer ": db.x("delete from sessions where token=?", (_tok(authorization[7:].strip()),))
    return {"ok": True}


@app.get("/healthz")
def healthz(): return {"ok": True, "service": "returnless", "ai_enabled": bool(agents.provider()), "ai_provider": agents.provider(), "model": agents.model_name(),
                       "auth": bool(API_KEY), "webhook": bool(WEBHOOK_URL), "simulated_inbox": DEMO_INBOX, "database": db.KIND, "accounts": True, "signup_code": bool(SIGNUP_CODE)}


@app.get("/", include_in_schema=False)
def page():
    if not PAGE.exists(): raise HTTPException(404, "Web page not found. Set WEB_PAGE.")
    return FileResponse(PAGE, headers={"cache-control": "no-cache"})


# ---------- 1. ingest ----------
@app.post("/v1/datasets", summary="Upload a returns CSV. Optional mapping and returned_values; otherwise auto-matched.")
async def create_dataset(file: UploadFile = File(...), name: str = Form(""), mapping: str = Form(""), returned_values: str = Form(""),
                         actor: str = Depends(auth)):
    raw = await file.read()
    if len(raw) > 25_000_000: raise HTTPException(413, "File over 25 MB.")
    try:
        header, rows = engine.read_csv(raw.decode("utf-8-sig", errors="replace"))
    except ValueError as e: raise HTTPException(422, str(e))
    auto, pii = engine.auto_map(header, rows)
    if mapping:  # {"sku":"Item Code", ...} by column name
        try: wanted = json.loads(mapping)
        except json.JSONDecodeError: raise HTTPException(422, "mapping must be JSON like {\"sku\":\"Item Code\",\"ret\":\"Order State\"}")
        low = {h.lower(): i for i, h in enumerate(header)}
        for f, col in wanted.items():
            if f not in engine.FIELDS: raise HTTPException(422, f"Unknown field '{f}'. Allowed: {engine.FIELDS}")
            i = col if isinstance(col, int) and -1 <= col < len(header) else low.get(str(col or "").lower(), -1)   # column name or position
            if i in pii: raise HTTPException(422, f"Column '{col}' contains personal data and is locked.")
            if i < 0 and col and col != -1: raise HTTPException(422, f"Column '{col}' not found. Columns: {header}")
            auto[f] = i
    missing = [f for f in engine.REQUIRED if auto[f] < 0]
    try: rv = json.loads(returned_values) if returned_values else None
    except json.JSONDecodeError: rv = 0
    if rv is not None and not (isinstance(rv, list) and all(isinstance(v, str) for v in rv)):
        raise HTTPException(422, 'returned_values must be a JSON list like ["returned","rto"]')
    if rv is None and auto["ret"] >= 0:
        rv = [v for v, _ in engine.distinct_values(rows, auto["ret"]) if engine.guess_returned(v)]
    if missing or not rv:
        raise HTTPException(422, {"error": "needs_mapping", "message": "Confirm the mapping and which values mean 'returned', then resend.",
                                  "columns": header, "suggested_mapping": {f: (header[i] if i >= 0 else None) for f, i in auto.items()},
                                  "locked_personal_data_columns": [header[i] for i in sorted(pii)],
                                  "returned_column_values": engine.distinct_values(rows, auto["ret"]) if auto["ret"] >= 0 else []})
    try: skus, notes = engine.aggregate(header, rows, auto, rv, pii)
    except ValueError as e: raise HTTPException(422, str(e))
    did = db.uid("ds")
    db.x("insert into datasets values(?,?,?,?,?)", (did, name or file.filename, time.time(), json.dumps(notes), json.dumps(skus)))
    db.audit(actor, "dataset_created", {"dataset": did, "products": len(skus), "order_lines": len(rows), "notes": notes})
    return {"dataset_id": did, "products": len(skus), "order_lines": len(rows), "data_quality_notes": notes,
            "privacy": "Raw rows and customer IDs were not stored; only per-product aggregates."}


def excess(s): return max(0, (s["rate"] - s["bench"]) * s["orders"]) * engine.rupee_cost(s["price"])
def load(did):
    r = db.q("select * from datasets where id=?", (did,))
    if not r: raise HTTPException(404, "Unknown dataset.")
    skus = json.loads(r[0]["skus"])
    for s in skus: s["excess"] = excess(s); s["cost"] = s["returns"] * engine.rupee_cost(s["price"])
    return r[0], skus


@app.get("/v1/datasets/{did}/summary")
def summary(did: str, actor: str = Depends(auth)):
    d, skus = load(did); return {"dataset_id": did, "name": d["name"], "notes": json.loads(d["notes"]), **engine.summarize(skus)}


@app.get("/v1/datasets/{did}/products", summary="Per-product totals that the dashboard draws")
def products(did: str, actor: str = Depends(auth)):
    d, skus = load(did); return {"dataset_id": did, "name": d["name"], "notes": json.loads(d["notes"]), "products": skus}


class Column(BaseModel):
    name: str = Field(max_length=200); examples: list[str] = Field(default=[], max_length=5)
class SuggestReq(BaseModel):
    columns: list[Column] = Field(min_length=1, max_length=200)


@app.post("/v1/mapping/suggest", summary="AI suggestion for which column is which. Examples that look like personal data are dropped.")
async def suggest(b: SuggestReq, actor: str = Depends(auth)):
    if not agents.provider(): raise HTTPException(503, "AI is switched off. Use the dropdowns.")
    cols = [{"name": c.name, "examples": [] if any(engine.is_pii(e) for e in c.examples) else [e[:24] for e in c.examples]} for c in b.columns]
    try: return {"mapping": await agents.suggest_mapping(cols, {"sku": "product ID", "ret": "was it returned", "name": "product name", "cat": "category", "seller": "seller",
                 "price": "price", "reason": "return reason", "pay": "payment type", "cust": "anonymous customer ID", "days": "days to return"})}
    except Exception as e: raise HTTPException(502, f"AI suggestion failed ({type(e).__name__}). Use the dropdowns.")


# ---------- 2. agents ----------
class RunReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    use_ai: bool = True


@app.post("/v1/datasets/{did}/cases/{sku}/runs", summary="Run the agent team on one product. Result waits for human approval.")
async def run_case(did: str, sku: str, body: RunReq = RunReq(), actor: str = Depends(auth)):
    _, skus = load(did)
    s = next((k for k in skus if k["id"] == sku), None)
    if not s: raise HTTPException(404, "Unknown product in this dataset.")
    return save_run(did, s, await agents.run_agents(s, body.use_ai), actor)


@app.post("/v1/datasets/{did}/cases/{sku}/runs/stream", summary="Same as above, but sends each agent's result as soon as it is ready (one JSON object per line).")
async def stream_case(did: str, sku: str, body: RunReq = RunReq(), actor: str = Depends(auth)):
    _, skus = load(did)
    s = next((k for k in skus if k["id"] == sku), None)
    if not s: raise HTTPException(404, "Unknown product in this dataset.")
    async def events():
        q = asyncio.Queue()
        task = asyncio.create_task(agents.run_agents(s, body.use_ai, q.put_nowait))
        task.add_done_callback(lambda _: q.put_nowait(None))
        while (e := await q.get()) is not None: yield json.dumps(e) + "\n"
        try: yield json.dumps({"type": "done", **save_run(did, s, task.result(), actor)}) + "\n"
        except Exception as e: yield json.dumps({"type": "error", "detail": f"Run failed ({type(e).__name__})."}) + "\n"
    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"cache-control": "no-store", "x-accel-buffering": "no"})


def save_run(did, s, res, actor):
    sku, rid = s["id"], db.uid("run")
    db.x("insert into runs values(?,?,?,?,?,?,?)", (rid, did, sku, time.time(), "pending_approval", json.dumps(res), ""))
    db.audit(actor, "run_created", {"run": rid, "dataset": did, "sku": sku, "modes": res["modes"], "guardrail_log": res["guardrail_log"]})
    return {"run_id": rid, "status": "pending_approval", "case": {"sku": sku, "name": s["name"], "excess_cost_inr": round(excess(s))}, **res}


@app.get("/v1/runs")
def list_runs(limit: int = 20, actor: str = Depends(auth)):
    rows = db.q("select * from runs order by created desc limit ?", (max(1, min(limit, 100)),))
    return [{"run_id": r["id"], "sku": r["sku"], "created": r["created"], "status": r["status"], "briefing": json.loads(r["payload"])["briefing"],
             "modes": json.loads(r["payload"])["modes"], "decision": json.loads(r["decision"] or "null")} for r in rows]


@app.get("/v1/runs/{rid}")
def get_run(rid: str, actor: str = Depends(auth)):
    r = db.q("select * from runs where id=?", (rid,))
    if not r: raise HTTPException(404, "Unknown run.")
    r = r[0]; return {"run_id": rid, "status": r["status"], "decision": json.loads(r["decision"] or "null"), **json.loads(r["payload"])}


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "request_changes"]
    decided_by: str = Field(min_length=2, max_length=80)
    note: Optional[str] = Field(default=None, max_length=500)


@app.post("/v1/runs/{rid}/decision", summary="Human decision. Only an approval can trigger the outbound webhook.")
async def decide(rid: str, body: Decision, actor: str = Depends(auth)):
    r = db.q("select * from runs where id=?", (rid,))
    if not r: raise HTTPException(404, "Unknown run.")
    r = r[0]
    if r["status"] != "pending_approval": raise HTTPException(409, f"Run already {r['status']}.")
    status = "approved" if body.decision == "approve" else "changes_requested"
    hook = {"sent": False, "reason": "not approved" if status != "approved" else "no WEBHOOK_URL configured"}
    if status == "approved" and WEBHOOK_URL:
        p = json.loads(r["payload"])
        payload = json.dumps({"event": "returnless.plan_approved", "run_id": rid, "dataset_id": r["dataset_id"], "sku": r["sku"], "approved_by": body.decided_by,
                              "seller_message": p["outputs"]["coach"], "fit_nudge": p["outputs"]["fit"], "listing_fixes": p["outputs"]["listing"],
                              "test_plan": "50% holdout for 4 weeks"}).encode()
        sig = hmac.new(WEBHOOK_SECRET.encode(), payload, hashlib.sha256).hexdigest()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                resp = await c.post(WEBHOOK_URL, content=payload, headers={"content-type": "application/json", "x-returnless-signature": sig})
            hook = {"sent": resp.status_code < 300, "http_status": resp.status_code, "simulated": DEMO_INBOX}
            if resp.status_code >= 300: hook["reason"] = f"receiver answered {resp.status_code}"
        except Exception as e: hook = {"sent": False, "reason": f"webhook error: {type(e).__name__}"}
    dec = {"decision": body.decision, "decided_by": body.decided_by, "note": body.note, "at": time.time(), "webhook": hook}
    db.x("update runs set status=?, decision=? where id=?", (status, json.dumps(dec), rid))
    db.audit(body.decided_by, "decision_" + body.decision, {"run": rid, "webhook": hook})
    return {"run_id": rid, "status": status, "webhook": hook}


# ---------- simulated seller system (demo only) ----------
@app.post("/demo/webhook", include_in_schema=False)
async def demo_webhook(request: Request, x_returnless_signature: str = Header(default="")):
    """Plays the marketplace's own system: accepts a plan only if its signature is genuine."""
    body = await request.body()
    good = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not DEMO_INBOX or not hmac.compare_digest(good, x_returnless_signature): raise HTTPException(401, "Bad signature.")
    db.x("insert into inbox(ts,payload) values(?,?)", (time.time(), body.decode())); return {"ok": True}


@app.get("/v1/inbox", summary="Plans delivered to the simulated seller inbox")
def inbox(actor: str = Depends(auth)):
    return [{"ts": r["ts"], **json.loads(r["payload"])} for r in db.q("select * from inbox order by id desc limit 20")]


# ---------- 3. checkout risk + impact ----------
class RiskReq(BaseModel):
    model_config = ConfigDict(extra="forbid")   # pincode, gender, name... are rejected with 422 on purpose
    category: str
    size_gap: int = Field(0, ge=-2, le=2)
    size_chart_accuracy: float = Field(80, ge=0, le=100)
    customer_return_rate_90d: float = Field(0.15, ge=0, le=1)
    bracketing: bool = False
    cod: bool = False


@app.post("/v1/risk/score")
def risk(b: RiskReq, actor: str = Depends(auth)):
    return engine.risk_score(b.category, b.size_gap, b.size_chart_accuracy, b.customer_return_rate_90d, b.bracketing, b.cod)


class ImpactReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    orders_per_year: float = Field(gt=0); aov_inr: float = Field(gt=0)
    return_rate: float = Field(gt=0, lt=1); cost_per_return_inr: float = Field(gt=0); relative_reduction: float = Field(gt=0, lt=1)


@app.post("/v1/impact")
def impact(b: ImpactReq, actor: str = Depends(auth)):
    return engine.impact(b.orders_per_year, b.aov_inr, b.return_rate, b.cost_per_return_inr, b.relative_reduction)


# ---------- 4. audit ----------
@app.get("/v1/audit")
def audit(limit: int = 100, actor: str = Depends(auth)):
    rows = db.q("select * from audit order by id desc limit ?", (max(1, min(limit, 500)),))
    return [{**r, "detail": json.loads(r["detail"])} for r in rows]
