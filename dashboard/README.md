# RingRoute dashboard

A small Next.js (App Router) app for RR-10: lists calls and shows each
call's transcript, qualification score, and status. It is a thin read-only
frontend over the FastAPI backend's `app/dashboard_api.py` endpoints
(`GET /api/calls`, `GET /api/calls/{id}`) — every page is server-rendered
and fetches from the backend server-to-server, never from the browser.

## Running it

Set `RINGROUTE_API_BASE_URL` (see `.env.example`) to wherever the FastAPI
backend is reachable, then:

```bash
npm install
npm run dev
```

Or via the repo root's `docker-compose.yml`, which wires this up as the
`dashboard` service against the `api` service automatically.

No write/edit functionality and no auth, by design — see the repo root
README's Deployment policy and `app/dashboard_api.py`'s module docstring.
