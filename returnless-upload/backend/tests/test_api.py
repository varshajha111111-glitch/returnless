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
    assert set(run["outputs"]) == {"reason", "listing", "fit", "abuse", "coach"} and run["briefing"]["next_step"]
    assert all(m == "rules" for m in run["modes"].values())
    assert c.post(f"/v1/runs/{run['run_id']}/decision", json={"decision": "approve", "decided_by": "Priya"}, headers=H).status_code in (404, 405)   # no approval step
    assert "suggestions_only" in [g["check"] for g in run["guardrail_log"]]
    ev = [a["event"] for a in c.get("/v1/audit", headers=H).json()]; assert {"dataset_created", "run_created"} <= set(ev)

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
        if "Orchestrator" in prompt: return '{"briefing":"b fraud","next_step":"d"}'
        return '{"headline":"h"}'
    monkeypatch.setattr(agents, "llm_call", fake)
    s = {"id": "X", "name": "N", "cat": "Jeans", "seller": "S", "price": 999, "orders": 100, "returns": 40, "rate": .4, "bench": .17, "excess": 1e4,
         "sh": {"size": .5, "shown": .1, "qual": .1, "wrong": 0, "mind": .2, "abuse": .1}, "cod": .3, "brk": .1, "rep": .1, "late": .1}
    r = asyncio.run(agents.run_agents(s, True)); os.environ.pop("ANTHROPIC_API_KEY")
    assert r["modes"]["coach"] == "ai" and r["modes"]["fit"] == "rules"
    assert "cheat" not in json.dumps(r) and "fraud" not in json.dumps(r) and "review-signal" in json.dumps(r)

def test_page_and_demo_dataset():
    assert "ReturnLess" in c.get("/").text and c.get("/healthz").json()["service"] == "returnless"
    p = c.get("/v1/datasets/demo/products", headers=H).json()["products"]; assert len(p) == 120 and all(x["orders"] for x in p)
    assert c.get("/v1/datasets/demo/products").status_code == 401

def test_stream_run_sends_each_agent_then_saved_run():
    p = c.get("/v1/datasets/demo/products", headers=H).json()["products"][0]["id"]
    ev = [json.loads(l) for l in c.post(f"/v1/datasets/demo/cases/{p}/runs/stream", json={}, headers=H).text.splitlines()]
    assert ev[-1]["type"] == "done"
    assert {e["agent"] for e in ev if e["type"] == "agent"} == set(agents.AGENTS)
    assert c.get(f"/v1/runs/{ev[-1]['run_id']}", headers=H).json()["case"]["sku"] == p
    assert c.get("/v1/runs", headers=H).json()[0]["run_id"] == ev[-1]["run_id"]

def test_mapping_by_position_and_bad_returned_values():
    body = "a,a\n" + "".join(f"S1,{'ret' if i%3==0 else 'ok'}\n" for i in range(50))
    assert upload(body, mapping=json.dumps({"sku": 0, "ret": 1, "name": -1}), returned_values='["ret"]').status_code == 200
    assert upload(body, mapping=json.dumps({"sku": 0, "ret": 1}), returned_values="oops").status_code == 422

def test_numbers_not_in_data_are_flagged_and_seller_is_pseudonymised():
    s = next(x for x in main.load("demo", "api-key")[1])
    assert agents.unverified_percentages({"headline": "97.3% of buyers agree"}, s) == [97.3]
    assert agents.unverified_percentages({"headline": f"{s['rate']*100:.1f}% returned"}, s) == []
    assert s["seller"] not in json.dumps(agents.facts(s)); assert agents.restore_name("Hi " + agents.pseudo(s["seller"]), s) == "Hi " + s["seller"]

def test_no_inbox_or_webhook(): assert c.post("/demo/webhook", json={"x": 1}).status_code in (404, 405) and c.get("/v1/inbox", headers=H).status_code == 404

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

def _user(name, email):
    r = c.post("/v1/auth/signup", json={"name": name, "email": email, "password": "password123"}); assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}

def test_workspaces_are_private_and_datasets_are_saved():
    a, b = _user("Anu Das", "anu@example.com"), _user("Ben Roy", "ben@example.com")
    assert [d["id"] for d in c.get("/v1/datasets", headers=a).json()] == ["demo"]          # new user: only the sample
    r = c.post("/v1/datasets", files={"file": ("r.csv", SAMPLE)}, data={"name": "Oct + Nov", "files": json.dumps(["oct.csv", "nov.csv"])}, headers=a)
    assert r.status_code == 200, r.text; did = r.json()["dataset_id"]
    mine = c.get("/v1/datasets", headers=a).json(); assert [d["id"] for d in mine] == ["demo", did]
    assert mine[1]["name"] == "Oct + Nov" and mine[1]["files"] == ["oct.csv", "nov.csv"] and mine[1]["products"] == 40
    assert [d["id"] for d in c.get("/v1/datasets", headers=b).json()] == ["demo"]           # Ben cannot see Anu's data
    assert c.get(f"/v1/datasets/{did}/products", headers=b).status_code == 404
    assert c.get(f"/v1/datasets/{did}/products", headers=a).json()["name"] == "Oct + Nov"
    sku = c.get(f"/v1/datasets/{did}/summary", headers=a).json()["cases"][0]["sku"]
    run = c.post(f"/v1/datasets/{did}/cases/{sku}/runs", json={}, headers=a).json()
    c.post(f"/v1/datasets/demo/cases/{sku}/runs", json={}, headers=b)
    runs = c.get("/v1/runs", headers=a).json(); assert [x["run_id"] for x in runs] == [run["run_id"]] and runs[0]["dataset"] == "Oct + Nov"
    assert c.get(f"/v1/runs?dataset={did}", headers=a).json()[0]["product"]
    assert c.get(f"/v1/runs/{run['run_id']}", headers=b).status_code == 404                  # nor her results
    saved = c.get(f"/v1/runs/{run['run_id']}", headers=a).json(); assert saved["case"]["sku"] == sku and set(saved["outputs"]) == {"reason", "listing", "fit", "abuse", "coach"}
    assert c.get("/v1/datasets", headers=a).json()[1]["runs"] == 1
    assert all(e["actor"] == "anu@example.com" for e in c.get("/v1/audit", headers=a).json())
    assert c.patch(f"/v1/datasets/{did}", json={"name": "Q4 returns"}, headers=b).status_code == 404
    assert c.patch(f"/v1/datasets/{did}", json={"name": "Q4 returns"}, headers=a).json()["ok"]
    assert c.get("/v1/datasets", headers=a).json()[1]["name"] == "Q4 returns"
    assert c.delete("/v1/datasets/demo", headers=a).status_code == 404                        # the sample cannot be deleted
    assert c.delete(f"/v1/datasets/{did}", headers=b).status_code == 404
    assert c.delete(f"/v1/datasets/{did}", headers=a).json()["ok"]
    assert [d["id"] for d in c.get("/v1/datasets", headers=a).json()] == ["demo"] and c.get("/v1/runs", headers=a).json() == []

def test_forgot_and_reset_password(monkeypatch):
    sent = []
    async def fake_mail(to, subject, text, html): sent.append((to, text))
    monkeypatch.setattr(main, "send_mail", fake_mail)
    old = _user("Reset Me", "reset@example.com")
    r = c.post("/v1/auth/forgot", json={"email": "nobody@example.com"}); assert r.status_code == 200 and not sent   # same answer, no email
    assert c.post("/v1/auth/forgot", json={"email": "Reset@Example.com"}).json()["ok"] and sent[0][0] == "reset@example.com"
    token = sent[0][1].split("#reset=")[1].split()[0]
    assert c.post("/v1/auth/reset", json={"token": "x" * 40, "password": "newpassword1"}).status_code == 400
    assert c.post("/v1/auth/reset", json={"token": token, "password": "short"}).status_code == 422
    r = c.post("/v1/auth/reset", json={"token": token, "password": "newpassword1"}); assert r.status_code == 200 and r.json()["user"]["email"] == "reset@example.com"
    assert c.get("/v1/auth/me", headers=old).status_code == 401                                   # old sessions signed out
    assert c.post("/v1/auth/reset", json={"token": token, "password": "another123"}).status_code == 400   # link works once
    assert c.post("/v1/auth/login", json={"email": "reset@example.com", "password": "password123"}).status_code == 401
    assert c.post("/v1/auth/login", json={"email": "reset@example.com", "password": "newpassword1"}).status_code == 200
    for _ in range(4): c.post("/v1/auth/forgot", json={"email": "reset@example.com"})
    assert len(sent) == 3                                                                         # at most 3 emails an hour
