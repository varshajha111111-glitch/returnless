# ReturnLess API (backend)

Rules compute. Agents explain and suggest. People decide. No shopper personal data is stored.

## Flow
1. `POST /v1/datasets` upload a returns CSV (auto column matching; if unsure it returns `needs_mapping` with suggestions)
2. `GET /v1/datasets/{id}/summary` KPIs, reason mix, seller leaks, ranked cases
3. `POST /v1/datasets/{id}/cases/{sku}/runs` (or `/runs/stream` for live progress) run the 5-agent team (+ orchestrator briefing). The result is saved
4. `GET /v1/datasets` your saved datasets; `PATCH`/`DELETE /v1/datasets/{id}` rename or delete; `GET /v1/runs?dataset=` and `GET /v1/runs/{id}` saved results
5. `POST /v1/risk/score` checkout return-risk (rejects pincode, gender, name with HTTP 422)
6. `POST /v1/impact` ROI range and holdout sample size
7. `GET /v1/audit` your uploads, runs and logins
8. `POST /v1/auth/signup`, `/login`, `/logout`, `/forgot`, `/reset`, `GET /v1/auth/me` accounts (each person sees only their own workspace)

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
Push the whole repo to GitHub, then Render.com -> New -> Blueprint -> pick the repo (`render.yaml` is at the top level). Visitors sign up on the page; the generated `API_KEY` is an admin key for scripts. Add `BREVO_API_KEY` + `MAIL_FROM` (free) so password-reset emails are sent. Add `GEMINI_API_KEY` (free tier) or `ANTHROPIC_API_KEY` for live model agents.
Storage: set `DATABASE_URL` (Postgres, e.g. free Neon) and data is kept across restarts and redeploys; without it a local SQLite file is used. Free Render instances sleep after 15 idle minutes, so an external ping to `/healthz` every 10 minutes keeps it awake.

## Guardrails (enforced in code, covered by tests)
- Customer IDs are used in memory only; raw rows are never stored
- Columns containing emails or phone numbers are locked out
- Agents receive per-product aggregates only; seller names are pseudonymised in prompts
- Risk endpoint refuses protected/personal fields
- Output validated; any failure falls back to rules; accusatory words are rewritten
- Agent output is a suggestion only: nothing is sent or changed automatically; every step is audited

## Production path
Run agents in a job queue, add per-customer auth (SSO), deploy inside the customer's cloud, add warehouse connectors (BigQuery/Snowflake), train and fairness-audit the risk model on pilot data.
