## Upgrade/migration checklist:
1. Set strong `server.jwtSecret` and add your users under `auth.users` (shipped `config.yaml` has no credentials) (default now refuses to start unless dev override).
2. Set `server.corsOrigins` to your frontend origin(s); CSRF requires Origin/Referer for cookie-auth writes.
3. Configure `server.session_cookie_secure: true` and HTTPS reverse proxy in production (HSTS sends only on HTTPS).
4. Ensure `thumbnailCacheRoot` is writable and persistent; metadata index is `metadata_index.sqlite` there.
5. Confirm `exiftool`, `ffmpeg`/`ffprobe`, and `libmagic1` installed (Dockerfile includes them).
6. Docker healthcheck uses `/api/health`; rebuild image (Node 20 / Python 3.12 base).

## Synology deployment tooling ported from retired `photomedit/` fork:
- `scripts/build-synology.sh` — builds and saves a Docker image tar.gz, produces `build-synology/config.yaml` and `build-synology/docker-compose.synology.yml` for Synology Container Manager.
- `docker-compose.with-db.yml` — documented MariaDB-backed compose file for deployments needing persistent users/libraries in DB (defaults `docker-compose.yml` remain database-less).
- `docs/upload-download.md` — comprehensive upload/download specification ported from `photomedit/upload-download.md`.

## Config example additions:
- `config.example.yaml` now documents `uploadRoot`, `limits.upload`/`limits.download`, `dam` (with `enabled: false` default), and `database` (commented, optional).
- Core `config.yaml` includes commented `uploadRoot`, `limits`, `dam` (disabled by default), and `database` sections — see `config.example.yaml` for safe defaults that do NOT break startup or login.

## Validation summary (verified on this checkout):
- `python3 -m compileall backend`, `python3 -m pytest -q` (35 passed), `cd frontend && npm run build` pass.
- Real 20MP RAW smoke with `PERU2459.ORF` (17,766,262 bytes): media list ~9ms cold / ~1ms warm; thumbnail 19,741 bytes ~646ms cold / 0ms cached; preview 329,618 bytes ~710ms cold / 0ms cached; detail ~8ms; download 17,766,262 bytes original preserved. Derivative responses include ETag, Last-Modified, `Cache-Control: private, max-age=86400, must-revalidate`, and return 304 on `If-None-Match`.

## Known risks / follow-ups:
- `npm audit --omit=dev` reports existing `react-router` advisory; not force-upgraded (would require React Router 7 major bump). `pip-audit` not installed locally; CI runs pip-audit. `exiftool` is not installed on the local dev host, so metadata write/read smoke used mocked subprocess calls; the Docker image installs exiftool/ffmpeg/libmagic1.
- Login attempt tracking is in-memory per process (fine for single worker; use shared store for multi-worker deployments).
- Nested `photomedit/` is non-canonical and left untouched pending manual quarantine.
- DAM: `dam.enabled` defaults to `False`; do not point `folderPath: "/data/dam"` unless a DAM container is mounted at that path.