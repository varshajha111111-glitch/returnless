import json, os, sys, tempfile
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db"); os.environ["API_KEY"] = "k"; os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from fastapi.testclient import TestClient
from app.main import app
from app import agents, main
H = {"X-API-Key": "k"}; c = TestClient(app)
SAMPLE = open(os.path.join(os.path.dirname(__file__), "..", "sample", "returns_sample.csv")).read()

def upload(text, **form): return c.post("/v1/datasets", files={"file": ("r.csv", text)}, data=form, headers=H)

def test_auth(): assert c.get("/v1/audit").status_code == 401 and c.get("/healthz").status_code == 200

def test_end_to_end():
    r = upload(SAMPLE); assert r.status_code == 200, r.text; did = r.json()["dataset_id"]; assert r.json()["products"] == 40
    s = c.get(f"/v1/datasets/{did}/summary", headers=H).json(); assert 0.1 < s["return_rate"] < 0.4 and s["cases"]
    sku = s["cases"][0]["sku"]
    run = c.post(f"/v1/datasets/{did}/cases/{sku}/runs", json={}, headers=H).json()
    assert run["status"] == "pending_approval" and set(run["outputs"]) == {"reason", "listing", "fit", "abuse", "coach"}
    assert all(m == "rules" for m in run["modes"].values())
    assert c.post(f"/v1/runs/{run['run_id']}/decision", json={"decision": "approve", "decided_by": "Priya"}, headers=H).json()["status"] == "approved"
    assert c.post(f"/v1/runs/{run['run_id']}/decision", json={"decision": "approve", "decided_by": "Priya"}, headers=H).status_code == 409
    ev = [a["event"] for a in c.get("/v1/audit", headers=H).json()]; assert {"dataset_created", "run_created", "decision_approve"} <= set(ev)

def test_messy_headers_need_mapping_then_ok():
    csv_ = "Item Code,Order State,Cat\n" + "".join(f"S{i%2},{'RTO_RETURNED' if i%4==0 else 'DELIVERED'},Jeans\n" for i in range(80))
    r = upload(csv_); assert r.status_code == 200  # auto-matched
    bad = "foo,bar\n1,2\n"; r = upload(bad); assert r.status_code == 422 and r.json()["detail"]["error"] == "needs_mapping"
    r = upload("a,b\n" + "".join(f"S1,{'ret' if i%3==0 else 'ok'}\n" for i in range(50)), mapping=json.dumps({"sku": "a", "ret": "b"}), returned_values=json.dumps(["ret"]))
    assert r.status_code == 200, r.text

def test_pii_is_locked():
    csv_ = "sku,returned,customer_id\n" + "".join(f"A1,{i%2},user{i}@mail.com\n" for i in range(40))
    r = upload(csv_); assert r.status_code == 200 and "Personal data" in " ".join(r.json()["data_quality_notes"])
    r = upload(csv_, mapping=json.dumps({"cust": "customer_id"})); assert r.status_code == 422

def test_risk_rejects_protected_attributes():
    ok = c.post("/v1/risk/score", json={"category": "Jeans", "cod": True}, headers=H); assert ok.status_code == 200 and 0 < ok.json()["probability"] < 1
    assert c.post("/v1/risk/score", json={"category": "Jeans", "pincode": "560001"}, headers=H).status_code == 422
    assert c.post("/v1/risk/score", json={"category": "Jeans", "gender": "f"}, headers=H).status_code == 422

def test_impact(): j = c.post("/v1/impact", json={"orders_per_year": 2e7, "aov_inr": 1100, "return_rate": .22, "cost_per_return_inr": 260, "relative_reduction": .08}, headers=H).json(); assert j["savings_inr"]["base"] > 7e7

def test_llm_path_lint_validation_and_fallback(monkeypatch):
    import asyncio; os.environ["ANTHROPIC_API_KEY"] = "x"
    async def fake(prompt):
        if "Seller Coach" in prompt: return '```json\n{"subject":"s","message":"You cheat buyers","next_steps":["a","b","c"]}\n```'
        if "Fit Advisor" in prompt: return "not json at all"   # -> fallback
        if "Orchestrator" in prompt: return '{"briefing":"b fraud","decision":"d"}'
        return '{"headline":"h"}'
    monkeypatch.setattr(agents, "llm_call", fake)
    s = {"id": "X", "name": "N", "cat": "Jeans", "seller": "S", "price": 999, "orders": 100, "returns": 40, "rate": .4, "bench": .17, "excess": 1e4,
         "sh": {"size": .5, "shown": .1, "qual": .1, "wrong": 0, "mind": .2, "abuse": .1}, "cod": .3, "brk": .1, "rep": .1, "late": .1}
    r = asyncio.run(agents.run_agents(s, True)); os.environ.pop("ANTHROPIC_API_KEY")
    assert r["modes"]["coach"] == "ai" and r["modes"]["fit"] == "rules"
    assert "cheat" not in json.dumps(r) and "fraud" not in json.dumps(r) and "review-signal" in json.dumps(r)

def test_webhook_only_on_approval(monkeypatch):
    sent = []
    class R: status_code = 200
    class FakeClient:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, content, headers): sent.append((url, headers["x-returnless-signature"])); return R()
    monkeypatch.setattr(main, "WEBHOOK_URL", "http://example.test/hook"); monkeypatch.setattr(main, "WEBHOOK_SECRET", "s"); monkeypatch.setattr(main.httpx, "AsyncClient", FakeClient)
    did = upload(SAMPLE).json()["dataset_id"]; sku = c.get(f"/v1/datasets/{did}/summary", headers=H).json()["cases"][0]["sku"]
    a = c.post(f"/v1/datasets/{did}/cases/{sku}/runs", json={}, headers=H).json()["run_id"]; b = c.post(f"/v1/datasets/{did}/cases/{sku}/runs", json={}, headers=H).json()["run_id"]
    assert c.post(f"/v1/runs/{a}/decision", json={"decision": "request_changes", "decided_by": "Priya"}, headers=H).json()["webhook"]["sent"] is False and not sent
    assert c.post(f"/v1/runs/{b}/decision", json={"decision": "approve", "decided_by": "Priya"}, headers=H).json()["webhook"]["sent"] is True and len(sent) == 1

def test_page_and_demo_dataset():
    assert "ReturnLess" in c.get("/").text and c.get("/healthz").json()["service"] == "returnless"
    p = c.get("/v1/datasets/demo/products", headers=H).json()["products"]; assert len(p) == 120 and all(x["orders"] for x in p)
    assert c.get("/v1/datasets/demo/products").status_code == 401

def test_stream_run_sends_each_agent_then_saved_run():
    p = c.get("/v1/datasets/demo/products", headers=H).json()["products"][0]["id"]
    ev = [json.loads(l) for l in c.post(f"/v1/datasets/demo/cases/{p}/runs/stream", json={}, headers=H).text.splitlines()]
    assert ev[-1]["type"] == "done"
    assert {e["agent"] for e in ev if e["type"] == "agent"} == set(agents.AGENTS)
    assert c.get(f"/v1/runs/{ev[-1]['run_id']}", headers=H).json()["status"] == "pending_approval"
    assert c.get("/v1/runs", headers=H).json()[0]["run_id"] == ev[-1]["run_id"]

def test_mapping_by_position_and_bad_returned_values():
    body = "a,a\n" + "".join(f"S1,{'ret' if i%3==0 else 'ok'}\n" for i in range(50))
    assert upload(body, mapping=json.dumps({"sku": 0, "ret": 1, "name": -1}), returned_values='["ret"]').status_code == 200
    assert upload(body, mapping=json.dumps({"sku": 0, "ret": 1}), returned_values="oops").status_code == 422

def test_numbers_not_in_data_are_flagged_and_seller_is_pseudonymised():
    s = next(x for x in main.load("demo")[1])
    assert agents.unverified_percentages({"headline": "97.3% of buyers agree"}, s) == [97.3]
    assert agents.unverified_percentages({"headline": f"{s['rate']*100:.1f}% returned"}, s) == []
    assert s["seller"] not in json.dumps(agents.facts(s)); assert agents.restore_name("Hi " + agents.pseudo(s["seller"]), s) == "Hi " + s["seller"]

def test_demo_webhook_needs_signature(): assert c.post("/demo/webhook", json={"x": 1}).status_code == 401

def test_gemini_moves_to_next_model_when_busy(monkeypatch):
    import asyncio, httpx
    monkeypatch.setenv("GEMINI_API_KEY", "g"); monkeypatch.setenv("GEMINI_MODELS", "busy,good"); monkeypatch.setattr(agents, "GEMINI_WAITS", (0, 0, 0)); monkeypatch.setattr(agents, "_gemini_slots", None); seen = []
    def reply(req):
        m = json.loads(req.content)["model"]; seen.append(m); assert req.headers["authorization"] == "Bearer g"
        return httpx.Response(429) if m == "busy" else httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"a":1}'}}]})
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(reply)))
    assert agents.provider() == "gemini" and asyncio.run(agents.llm_call("hi")) == '{"a":1}' and seen == ["busy", "busy", "busy", "good"]

def test_signup_login_logout():
    r = c.post("/v1/auth/signup", json={"name": "Asha Rao", "email": "Asha@Example.com", "password": "short"}); assert r.status_code == 422
    r = c.post("/v1/auth/signup", json={"name": "Asha Rao", "email": "Asha@Example.com", "password": "longenough1"}); assert r.status_code == 200, r.text
    tok = r.json()["token"]; B = {"Authorization": "Bearer " + tok}
    assert r.json()["user"] == {"name": "Asha Rao", "email": "asha@example.com"}
    assert c.post("/v1/auth/signup", json={"name": "Asha", "email": "asha@example.com", "password": "longenough1"}).status_code == 409
    assert c.get("/v1/auth/me", headers=B).json()["name"] == "Asha Rao"
    assert c.get("/v1/datasets/demo/products", headers=B).status_code == 200          # a logged-in person can use the product
    assert c.get("/v1/datasets/demo/products").status_code == 401                      # nobody else can
    assert c.get("/v1/datasets/demo/products", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/v1/datasets/demo/products", headers=H).status_code == 200            # the access key still works
    assert c.post("/v1/auth/login", json={"email": "asha@example.com", "password": "wrongwrong"}).status_code == 401
    r = c.post("/v1/auth/login", json={"email": " ASHA@example.com", "password": "longenough1"}); assert r.status_code == 200
    assert c.post("/v1/auth/logout", headers=B).json()["ok"] and c.get("/v1/auth/me", headers=B).status_code == 401
    ev = [a["event"] for a in c.get("/v1/audit", headers=H).json()]; assert {"account_created", "login"} <= set(ev)
    from app import db
    assert all("longenough1" not in u["pw"] for u in db.q("select pw from users"))      # only hashes are stored
    assert all(s["token"] != tok for s in db.q("select token from sessions"))

def test_login_lockout_after_five_wrong_tries():
    c.post("/v1/auth/signup", json={"name": "Lock Test", "email": "lock@example.com", "password": "rightpass1"})
    for _ in range(5): assert c.post("/v1/auth/login", json={"email": "lock@example.com", "password": "nopenope"}).status_code == 401
    assert c.post("/v1/auth/login", json={"email": "lock@example.com", "password": "rightpass1"}).status_code == 429
