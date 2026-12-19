# ReturnLess API (backend)

Rules compute. Agents explain. Humans approve. No personal data is stored.

## Flow
1. `POST /v1/datasets` upload a returns CSV (auto column matching; if unsure it returns `needs_mapping` with suggestions)
2. `GET /v1/datasets/{id}/summary` KPIs, reason mix, seller leaks, ranked cases
3. `POST /v1/datasets/{id}/cases/{sku}/runs` (or `/runs/stream` for live progress) run the 5-agent team (+ orchestrator briefing). Status: `pending_approval`
4. `POST /v1/runs/{id}/decision` a named human approves or requests changes. **Only approval** triggers the signed webhook
5. `POST /v1/risk/score` checkout return-risk (rejects pincode, gender, name with HTTP 422)
6. `POST /v1/impact` ROI range and holdout sample size
7. `GET /v1/audit` every upload, run and decision; `GET /v1/runs`, `GET /v1/inbox` for the Activity tab

`GET /` serves the web page. Dataset `demo` (synthetic) is always available.

Interactive docs: `/docs`.

## Run locally
```
pip install -r requirements.txt
API_KEY=dev uvicorn app.main:app --reload
curl -H "X-API-Key: dev" -F file=@sample/returns_sample.csv localhost:8000/v1/datasets
```
Tests: `pip install pytest && pytest -q`

## Deploy free
Push the whole repo to GitHub, then Render.com -> New -> Blueprint -> pick the repo (`render.yaml` is at the top level). Copy the generated `API_KEY`; the page asks for it. Add `GEMINI_API_KEY` (free tier) or `ANTHROPIC_API_KEY` for live model agents.
Note: free instances sleep when idle and the SQLite file resets on redeploy; use a managed Postgres for production.

## Guardrails (enforced in code, covered by tests)
- Customer IDs are used in memory only; raw rows are never stored
- Columns containing emails or phone numbers are locked out
- Agents receive per-product aggregates only; seller names are pseudonymised in prompts
- Risk endpoint refuses protected/personal fields
- Output validated; any failure falls back to rules; accusatory words are rewritten
- Human decision required; only an approval can call the webhook; every step audited

## Production path
Swap SQLite for Postgres, run agents in a job queue, add per-customer auth (SSO), deploy inside the customer's cloud, add warehouse connectors (BigQuery/Snowflake), train and fairness-audit the risk model on pilot data.
