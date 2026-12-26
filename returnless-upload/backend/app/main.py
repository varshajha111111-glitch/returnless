import asyncio, hashlib, hmac, json, os, secrets, time
from pathlib import Path
from typing import Optional
import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from . import agents, db, engine

app = FastAPI(title="ReturnLess API", version="0.1.0",
              description="Returns intelligence for marketplaces. Rules compute, agents explain and suggest; people decide. No shopper personal data is stored; tool users have accounts (name, email, hashed password).")
API_KEY = os.getenv("API_KEY", "")
if os.getenv("ALLOWED_ORIGINS"):   # only needed when the page is hosted on a different site
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in os.environ["ALLOWED_ORIGINS"].split(",")], allow_methods=["GET", "POST"], allow_headers=["x-api-key", "authorization", "content-type"])
ROOT = Path(__file__).resolve().parents[1]
PAGE = Path(os.getenv("WEB_PAGE", ROOT.parent / "web" / "index.html"))
SAMPLE_NAME = "Sample marketplace (synthetic)"
db.x("insert or replace into datasets(id,name,created,notes,skus) values(?,?,?,?,?)", ("demo", SAMPLE_NAME, time.time(), "[]", (ROOT / "sample" / "demo_products.json").read_text()))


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


def me_of(actor: str):
    """The signed-in person's email, or None for the admin key / local use (they see everything)."""
    return actor if "@" in actor else None


def visible(owner, actor):
    m = me_of(actor); return m is None or owner == m   # items from before accounts existed (no owner) are admin-only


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


MAIL_KEY = os.getenv("BREVO_API_KEY", ""); MAIL_FROM = os.getenv("MAIL_FROM", "")
_reset_asks: dict = {}


def public_url(request: Request) -> str:
    return (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or str(request.base_url)).rstrip("/")


async def send_mail(to: str, subject: str, text: str, html: str):
    """Free transactional email through Brevo's HTTP API (free plan: 300 emails a day). Without a key, the message is
    written to the server log instead, so an admin can still help someone."""
    if not (MAIL_KEY and MAIL_FROM):
        print(f"[email not configured] to={to} subject={subject}\n{text}", flush=True); return False
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post("https://api.brevo.com/v3/smtp/email", headers={"api-key": MAIL_KEY, "accept": "application/json"},
                             json={"sender": {"name": "ReturnLess", "email": MAIL_FROM}, "to": [{"email": to}], "subject": subject, "textContent": text, "htmlContent": html})
        if r.status_code >= 300: print(f"[email failed] status={r.status_code}", flush=True)
        return r.status_code < 300
    except Exception as e:
        print(f"[email failed] {type(e).__name__}", flush=True); return False


class Forgot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
class Reset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200); password: str = Field(min_length=8, max_length=200)


@app.post("/v1/auth/forgot", summary="Email a password-reset link (valid 30 minutes). Always answers the same way, so it cannot be used to find accounts.")
def forgot(b: Forgot, request: Request, tasks: BackgroundTasks):
    email, now = b.email.strip().lower(), time.time()
    asks = [t for t in _reset_asks.get(email, []) if now - t < 3600]
    r = db.q("select id, name from users where email=?", (email,))
    if r and len(asks) < 3:
        _reset_asks[email] = asks + [now]
        t = secrets.token_urlsafe(32)
        db.x("delete from resets where user_id=? or expires<?", (r[0]["id"], now))
        db.x("insert into resets values(?,?,?)", (_tok(t), r[0]["id"], now + 1800))
        link = f"{public_url(request)}/#reset={t}"
        name = r[0]["name"].split(" ")[0]
        text = f"Hi {name},\n\nSomeone asked to reset your ReturnLess password. Open this link within 30 minutes to choose a new one:\n{link}\n\nIf this wasn't you, ignore this email; your password stays the same."
        html = (f"<p>Hi {name},</p><p>Someone asked to reset your ReturnLess password. This link works for 30 minutes:</p>"
                f'<p><a href="{link}" style="background:#4F46E5;color:#fff;padding:10px 18px;border-radius:8px;text-decoration:none;display:inline-block">Choose a new password</a></p>'
                "<p>If this wasn't you, ignore this email; your password stays the same.</p><p>ReturnLess</p>")
        tasks.add_task(send_mail, email, "Reset your ReturnLess password", text, html)
        db.audit(email, "password_reset_requested", {})
    return {"ok": True, "message": "If an account exists for that email, a reset link is on its way. It works for 30 minutes."}


@app.post("/v1/auth/reset", summary="Set a new password with the link from the email. Signs out every other session.")
def reset(b: Reset):
    r = db.q("select r.user_id, u.email, u.name from resets r join users u on u.id = r.user_id where r.token=? and r.expires>?", (_tok(b.token), time.time()))
    if not r: raise HTTPException(400, "This reset link has expired or was already used. Please ask for a new one.")
    uid, email = r[0]["user_id"], r[0]["email"]
    db.x("update users set pw=? where id=?", (_pw_hash(b.password), uid))
    db.x("delete from sessions where user_id=?", (uid,)); db.x("delete from resets where user_id=?", (uid,))
    _fails.pop(email, None); db.audit(email, "password_reset", {})
    return {"token": _new_session(uid), "user": {"name": r[0]["name"], "email": email}}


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
                       "auth": bool(API_KEY), "database": db.KIND, "accounts": True, "signup_code": bool(SIGNUP_CODE), "email": bool(MAIL_KEY and MAIL_FROM)}


@app.get("/", include_in_schema=False)
def page():
    if not PAGE.exists(): raise HTTPException(404, "Web page not found. Set WEB_PAGE.")
    return FileResponse(PAGE, headers={"cache-control": "no-cache"})


# ---------- 1. ingest ----------
@app.post("/v1/datasets", summary="Upload a returns CSV. Optional mapping and returned_values; otherwise auto-matched.")
async def create_dataset(file: UploadFile = File(...), name: str = Form(""), mapping: str = Form(""), returned_values: str = Form(""),
                         files: str = Form(""), actor: str = Depends(auth)):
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
    try: src = [str(f)[:200] for f in json.loads(files)][:50] if files else []
    except (json.JSONDecodeError, TypeError): src = []
    meta = {"files": src or [file.filename], "order_lines": len(rows), "products": len(skus),
            "orders": sum(k["orders"] for k in skus), "returns": sum(k["returns"] for k in skus)}
    db.x("insert into datasets(id,name,created,notes,skus,owner,meta) values(?,?,?,?,?,?,?)",
         (did, (name or file.filename or "My data")[:120], time.time(), json.dumps(notes), json.dumps(skus), me_of(actor), json.dumps(meta)))
    db.audit(actor, "dataset_created", {"dataset": did, "products": len(skus), "order_lines": len(rows), "notes": notes})
    return {"dataset_id": did, "products": len(skus), "order_lines": len(rows), "data_quality_notes": notes,
            "privacy": "Raw rows and customer IDs were not stored; only per-product aggregates."}


def excess(s): return max(0, (s["rate"] - s["bench"]) * s["orders"]) * engine.rupee_cost(s["price"])
def load(did, actor):
    r = db.q("select * from datasets where id=?", (did,))
    if not r or (did != "demo" and not visible(r[0].get("owner"), actor)): raise HTTPException(404, "Unknown dataset.")
    skus = json.loads(r[0]["skus"])
    for s in skus: s["excess"] = excess(s); s["cost"] = s["returns"] * engine.rupee_cost(s["price"])
    return r[0], skus


@app.get("/v1/datasets/{did}/summary")
def summary(did: str, actor: str = Depends(auth)):
    d, skus = load(did, actor); return {"dataset_id": did, "name": d["name"], "notes": json.loads(d["notes"]), **engine.summarize(skus)}


@app.get("/v1/datasets/{did}/products", summary="Per-product totals that the dashboard draws")
def products(did: str, actor: str = Depends(auth)):
    d, skus = load(did, actor); return {"dataset_id": did, "name": d["name"], "notes": json.loads(d["notes"]), "products": skus, "sample": did == "demo"}


@app.get("/v1/datasets", summary="Your saved datasets (newest first), after the shared synthetic sample")
def list_datasets(actor: str = Depends(auth)):
    m = me_of(actor)
    rows = db.q("select id, name, created, meta, owner from datasets where id<>'demo' and owner=? order by created desc", (m,)) if m else \
           db.q("select id, name, created, meta, owner from datasets where id<>'demo' order by created desc limit 200")
    counts = {}
    for r in (db.q("select dataset_id, count(*) n from runs where owner=? group by dataset_id", (m,)) if m else db.q("select dataset_id, count(*) n from runs group by dataset_id")):
        counts[r["dataset_id"]] = r["n"]
    out = [{"id": "demo", "name": SAMPLE_NAME, "sample": True, "created": None, "files": [], "products": 120, "runs": counts.get("demo", 0)}]
    for r in rows:
        meta = json.loads(r["meta"] or "{}")
        out.append({"id": r["id"], "name": r["name"], "sample": False, "created": r["created"], "runs": counts.get(r["id"], 0), **meta})
    return out


def own_dataset(did, actor):
    r = db.q("select id, owner from datasets where id=?", (did,))
    if not r or did == "demo" or not visible(r[0]["owner"], actor): raise HTTPException(404, "Unknown dataset.")


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)


@app.patch("/v1/datasets/{did}", summary="Rename one of your datasets")
def rename_dataset(did: str, b: Rename, actor: str = Depends(auth)):
    own_dataset(did, actor); db.x("update datasets set name=? where id=?", (b.name.strip(), did))
    db.audit(actor, "dataset_renamed", {"dataset": did}); return {"ok": True}


@app.delete("/v1/datasets/{did}", summary="Delete one of your datasets and its agent runs")
def delete_dataset(did: str, actor: str = Depends(auth)):
    own_dataset(did, actor)
    db.x("delete from runs where dataset_id=?", (did,)); db.x("delete from datasets where id=?", (did,))
    db.audit(actor, "dataset_deleted", {"dataset": did}); return {"ok": True}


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


@app.post("/v1/datasets/{did}/cases/{sku}/runs", summary="Run the agent team on one product. The result is saved to your workspace.")
async def run_case(did: str, sku: str, body: RunReq = RunReq(), actor: str = Depends(auth)):
    _, skus = load(did, actor)
    s = next((k for k in skus if k["id"] == sku), None)
    if not s: raise HTTPException(404, "Unknown product in this dataset.")
    return save_run(did, s, await agents.run_agents(s, body.use_ai), actor)


@app.post("/v1/datasets/{did}/cases/{sku}/runs/stream", summary="Same as above, but sends each agent's result as soon as it is ready (one JSON object per line).")
async def stream_case(did: str, sku: str, body: RunReq = RunReq(), actor: str = Depends(auth)):
    _, skus = load(did, actor)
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
    case = {"sku": sku, "name": s["name"], "excess_cost_inr": round(excess(s))}
    db.x("insert into runs(id,dataset_id,sku,created,status,payload,decision,owner) values(?,?,?,?,?,?,?,?)",
         (rid, did, sku, time.time(), "saved", json.dumps({**res, "case": case}), "", me_of(actor)))
    db.audit(actor, "run_created", {"run": rid, "dataset": did, "sku": sku, "modes": res["modes"], "guardrail_log": res["guardrail_log"]})
    return {"run_id": rid, "dataset_id": did, "created": time.time(), "case": case, **res}


@app.get("/v1/runs", summary="Your saved agent runs, newest first. Optional dataset filter.")
def list_runs(limit: int = 20, dataset: str = "", actor: str = Depends(auth)):
    m, n = me_of(actor), max(1, min(limit, 200))
    where, args = [], []
    if m: where.append("r.owner=?"); args.append(m)
    if dataset: where.append("r.dataset_id=?"); args.append(dataset)
    rows = db.q("select r.*, d.name dname from runs r left join datasets d on d.id = r.dataset_id" + (" where " + " and ".join(where) if where else "") +
                " order by r.created desc limit ?", (*args, n))
    out = []
    for r in rows:
        p = json.loads(r["payload"])
        out.append({"run_id": r["id"], "sku": r["sku"], "product": (p.get("case") or {}).get("name", r["sku"]), "dataset_id": r["dataset_id"],
                    "dataset": r["dname"] or "(deleted dataset)", "created": r["created"], "briefing": p["briefing"], "modes": p["modes"]})
    return out


def own_run(rid, actor):
    r = db.q("select * from runs where id=?", (rid,))
    if not r or not visible(r[0].get("owner"), actor): raise HTTPException(404, "Unknown run.")
    return r[0]


@app.get("/v1/runs/{rid}")
def get_run(rid: str, actor: str = Depends(auth)):
    r = own_run(rid, actor)
    return {"run_id": rid, "dataset_id": r["dataset_id"], "created": r["created"], **json.loads(r["payload"])}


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
    m, n = me_of(actor), max(1, min(limit, 500))
    rows = db.q("select * from audit where actor=? order by id desc limit ?", (m, n)) if m else db.q("select * from audit order by id desc limit ?", (n,))
    return [{**r, "detail": json.loads(r["detail"])} for r in rows]
