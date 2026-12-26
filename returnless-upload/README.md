# ReturnLess

Returns intelligence for online marketplaces. An AI agent team finds why products come back, separates honest returns from abuse *signals*, nudges shoppers before checkout, and proves the rupee impact with a holdout test.

| Folder | What it is |
|---|---|
| `web/` | Animated product UI (served by the backend; also works alone in rules-only mode, or inside Claude) |
| `backend/` | Real API: CSV ingest + column mapping, rules engine, 5 agents + orchestrator, accounts with private workspaces, saved datasets and results, audit log, tests |

## Start it on a Mac
Double-click `start.command`. The first start installs what it needs (internet required); then your browser opens `http://127.0.0.1:8765`. Keep the Terminal window open while you use it.

Live agents use `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` from `backend/.env` if there is one, otherwise the Claude Code login on this computer (this counts towards that plan's usage). With neither, agents run on plain rules.

## Put it online (free, always on, data kept)
| Piece | Free service | Setting |
|---|---|---|
| Page + API | Render web service (`render.yaml` + `Dockerfile`) | Visitors sign up and log in; Render also generates an admin `API_KEY` |
| Database | Neon Postgres (neon.tech) | `DATABASE_URL`: data survives restarts and redeploys |
| Live agents | Google Gemini (aistudio.google.com) | `GEMINI_API_KEY`. Google may use free-tier content to improve its products, so use synthetic data only |
| Stay awake | cron-job.org pings `https://<your-app>.onrender.com/healthz` every 10 minutes | Render's free plan sleeps after 15 idle minutes; the ping prevents that |

Visitors **sign up / log in** with name, email and password (passwords stored only as salted scrypt hashes; sessions last 7 days; 5 wrong tries lock that email for 15 minutes). The `API_KEY` still works for admins and scripts. Set `SIGNUP_CODE` to make sign-up invite-only.

`/healthz` shows `"database": "postgres"` and `"ai_provider": "gemini"` when everything is connected.

API details: `backend/README.md`. See `ETHICS.md` for guardrails. All sample data is synthetic. License: MIT.
