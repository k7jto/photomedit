# PhotoMedit agent rules

## Scope (who this applies to)
- **Big Pickle (OpenCode agent):** Follow these as safety/verification guardrails. They do **not** limit Big Pickle's ability to use available tools, run shell/diagnostics, spawn subagents, build/test, refactor safely, or make necessary multi-file fixes when required.
- **Local/self-hosted coding agents** (e.g. agents running via `http://homonculus` or `https://msaip.mainstreetaiproject.org`): Treat the rules below as mandatory hard constraints. Prior regressions in this repo came from nested-fork merges, broken SPA/static routing, frontend TDZ/module-load errors, config overwrites, and false-positive "tests pass" claims.

## Structure / safety
- Single source of truth is the repo root (`backend/`, `frontend/`, `config.yaml`). **Never merge/copy a duplicate project tree** (e.g. `photomedit/`).
- Before large changes confirm there is only one git repo: `find . -name .git -type d` should show only `./.git` (nested clones are artifacts, not source).
- **Never overwrite `config.yaml` with test fixtures.** Use temp config files (`pytest` tmp paths / `/tmp`). Preserve admin creds, JWT secret, library paths, CORS, and deployment settings unless intentionally changing them.
- Keep `.dockerignore` excluding `.git`, nested clones, build outputs, `*.ORF`, `*.tar.gz`, `*.zip`, and local data.

## Backend / SPA serving invariants
- Built assets live in `frontend/build/static` and are served at `/static/<file>` with correct MIME type.
- SPA catch-all returns `index.html` only for non-`/api`, non-`/static` routes. Unknown `/api/*` and missing `/static/*` return 404 JSON (never `index.html`).
- Preserve auth invariants: HttpOnly session cookie + CSRF same-origin check (allow configured origins **and** request same-origin, honoring `X-Forwarded-Proto`/`Host`) + Bearer fallback. `?token=` is only for thumbnail/preview/download image endpoints.
- After routing changes verify with real requests: deep SPA route returns HTML; `/static/*.js` is `text/javascript` and JS bytes (not `<!DOCTYPE html>`); `/static/*.css` is `text/css`; unknown API returns JSON 404.

## Frontend invariants
- After `frontend/src` edits run `cd frontend && npm run build` and sanity-check named imports/exports and TDZ aliases (no `export const x = y` before `y` is declared).
- New UI must be routed and reachable from navigation. API helper signatures must match the backend route **and** every component call site; update all three together.
- Do not hardcode Vite hashed asset names in code/tests; discover them from `frontend/build`/`index.html` when needed.

## Verification (required before claiming fixed)
- Tests must assert behavior/data/side effects, not only HTTP 200 status.
- For UI/serving/auth changes, smoke-test the built Docker image end-to-end: `GET /` and deep SPA route, real static JS/CSS content-type+bytes, login, authenticated API call, and the changed feature (including on-disk side effects where relevant).
- Report exact commands run and the observed results. Do not claim a fix based only on build success or status codes.
