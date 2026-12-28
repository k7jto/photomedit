# PhotoMedit

Self-hosted photo and video metadata editor for family archives.

## Features

- **Metadata Editing**: Edit EXIF, IPTC, and XMP metadata for photos and videos
- **Modern UI**: Clean, dark-themed React frontend
- **Authentication**: JWT-based authentication with configurable users
- **Reject Workflow**: Move unwanted images to `.rejected` folder
- **Review Status**: Track reviewed/unreviewed images with auto-mark option
- **Geocoding**: Automatic location geocoding using Nominatim
- **Thumbnails**: Automatic thumbnail and preview generation
- **RAW Support**: Support for RAW image formats (ORF, NEF, CR2, etc.)
- **Sidecar Files**: Sidecar-first approach for video metadata

## Quick Start

1. **Clone the repository**:
    ```bash
    git clone https://github.com/YOUR_USERNAME/photomedit.git
    cd photomedit
    ```

2. **Configure**:
    - Copy `config.example.yaml` to `config.yaml` (or edit `config.yaml`) and set a strong random `server.jwtSecret`, your `server.corsOrigins`, and library paths.
    - Generate a bcrypt password hash and add your user under `auth.users` (no credentials ship by default):
      `docker-compose exec -T photomedit python -c "import bcrypt; print(bcrypt.hashpw(b'yourpassword', bcrypt.gensalt()).decode('utf-8'))"`

3. **Build and run**:
    ```bash
    docker-compose up -d
    ```

4. **Access**:
    - Open http://localhost:4750 in your browser
    - Login with credentials from `config.yaml`



Edit `config.yaml` to configure:
- Server port and JWT secret
- User accounts and passwords
- Library paths (mount your photo directories)
- Geocoding settings
- Logging level

## API Health and Authentication

- **Health Check**: The endpoint `/api/health` is a simple health status endpoint that returns `{"status": "ok"}` with HTTP 200 and does not require authentication.
- **Authentication**: API requests can be authenticated using either a session cookie (JWT stored in `session` cookie) or a Bearer token in the `Authorization` header (`Bearer <token>`). The token is not passed in the URL.
- **JWT secret guard**: The default JWT secret is refused at startup unless `server.jwtSecret` is set to a strong random value, or for local development `server.allowDefaultJwtSecretForDev: true` / `PHOTOMEDIT_ALLOW_DEFAULT_JWT_SECRET=1` is used. `config.example.yaml` ships only a development admin hash; replace credentials and the JWT secret before production use.

## Docker Volumes

Mount your photo directories in `docker-compose.yml`:
```yaml
volumes:
  - ~/Pictures:/data/pictures:rw
```

## Development

- Backend: Python 3.12, Flask, Gunicorn
- Frontend: React, Vite
- Metadata: exiftool, Pillow, rawpy
- Video: ffmpeg

## Security and performance (1.1)

- **Unauthenticated healthcheck**: `/api/health` provides a simple health status (`{"status": "ok"}`) without authentication, used by Docker. CORS origins are config‑driven with no wildcard; default JWT secret is blocked at startup unless `server.jwtSecret` is set or `server.allowDefaultJwtSecretForDev`/`PHOTOMEDIT_ALLOW_DEFAULT_JWT_SECRET=1` is enabled for dev.

- **Cookie JWT + Bearer auth**: No JWT token in image URLs; CSRF checks require `Origin`/`Referer` for state‑changing requests; configure `server.corsOrigins` to include your frontend origin; HSTS only on HTTPS; CSP without `unsafe-eval`; upload size limit and streamed validation.

- **20MP derivative caching**: Generated via `PreviewGenerator` with cache keys from `mtime_ns+size`; ETag from source `mtime_ns`+size, `Last-Modified` from source mtime; `Cache-Control: private, max-age=86400, must-revalidate`; originals served only via download.

- **Media listing**: Cheap directory scan, SQLite metadata cache (`metadata_index.sqlite`) keyed by path+mtime_ns+size, bounded batch exiftool on ≤20 misses, optional `limit`/`offset` pagination; frontend loads 100‑item pages with “Load more”.

- **Nested directory warning**: If a nested `photomedit/` directory exists, it is not the canonical repository root; do not edit or deploy from it. Quarantine/remove it manually after verifying its contents (it may contain root‑owned data).

## Performance baseline

`python3 scripts/perf_baseline.py <media_dir>` measures folder listing and first‑open thumbnail/preview timings (cold and cached) against your sample 20MP JPEG/RAW files.

