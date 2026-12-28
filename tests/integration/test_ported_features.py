"""Regression tests for features ported from the nested fork.

Covers:
  * GET /api/diagnostic/paths
  * POST /api/upload (standalone batch upload)
  * PATCH /api/media/<id> correction flag (+ exposure in detail/list)
  * /api/media/<id>/thumbnail|preview|download with ?token=<jwt>
  * GET /api/auth/mfa/setup, POST /mfa/verify, POST /mfa/disable (current user)
"""
import io
import os
import bcrypt
import pyotp
from pathlib import Path
from PIL import Image

from backend.app import create_app
from backend.config.loader import Config
from backend.auth.jwt import JWTManager
from backend.utils.corrections import read_corrections

TESTUSER_PASSWORD_HASH = (
    "$2b$12$TpuyEF4Qv4UoLw/TWOsHyeEaJMIWv3f0h/iNiX1IRhWh.r2tQ2LH."  # = 'testpass'
)


def jpeg_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color="white").save(buf, format="JPEG")
    return buf.getvalue()


def base_config(temp_dir, extra=None):
    content = f"""
server:
  port: 4750
  host: "0.0.0.0"
  jwtSecret: "test-secret-key"
  allowDefaultJwtSecretForDev: true
auth:
  enabled: true
  users:
    - username: "testuser"
      passwordHash: "{TESTUSER_PASSWORD_HASH}"
libraries:
  - id: "testlib"
    name: "Test Library"
    rootPath: "{temp_dir}/photos"
thumbnailCacheRoot: "{temp_dir}/thumbnails"
logging:
  level: "INFO"
"""
    if extra:
        content = content.rstrip() + "\n" + extra + "\n"
    config_path = os.path.join(temp_dir, "config.yaml")
    with open(config_path, "w") as f:
        f.write(content)
    return config_path


def make_app(temp_dir, extra=None):
    config_path = base_config(temp_dir, extra)
    app = create_app(config_path)
    app.config["TESTING"] = True
    return app


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Config helpers: _resolve_library_paths() + save_config()
# ---------------------------------------------------------------------------

def test_config_resolve_library_paths(temp_dir):
    """Host paths like /volume1/photos are mapped to container mount points."""
    config_path = os.path.join(temp_dir, "config.yaml")
    with open(config_path, "w") as f:
        f.write(f"""
server:
  port: 4750
  jwtSecret: "test-secret-key"
auth:
  enabled: true
  users: []
libraries:
  - id: "naslib"
    rootPath: "/volume1/photos/nas/lib"
thumbnailCacheRoot: "{temp_dir}/thumbnails"
logging:
  level: "INFO"
""")
    config = Config(config_path)
    assert config.get_library("naslib")["rootPath"] == "/data/pictures/nas/lib"


def test_config_save_config_roundtrip(temp_dir):
    """save_config() preserves all core Config attributes."""
    config_path = base_config(temp_dir)
    config = Config(config_path)
    # Sanitize a resolved path so save/reload is stable
    config.libraries[0]["rootPath"] = "/data/pictures"
    out = os.path.join(temp_dir, "saved.yaml")
    config.save_config(out)
    reloaded = Config(out)
    assert reloaded.port == 4750
    assert reloaded.jwt_secret == "test-secret-key"
    assert reloaded.auth_enabled is True
    assert reloaded.upload_root == "/data/uploads"
    assert reloaded.max_upload_files == 500
    assert reloaded.max_upload_bytes_per_file == config.max_upload_bytes_per_file
    assert reloaded.get_library("testlib")["rootPath"] == "/data/pictures"
    # base config has no adminUser
    assert reloaded.get_admin_user() is None


# ---------------------------------------------------------------------------
# GET /api/diagnostic/paths
# ---------------------------------------------------------------------------

def test_diagnostic_paths_endpoint(client):
    """Diagnostic endpoint returns JSON for configured libraries (no auth required)."""
    response = client.get("/api/diagnostic/paths")
    assert response.status_code == 200
    data = response.get_json()
    assert "testlib" in data
    info = data["testlib"]
    assert info["rootPath"].endswith("/photos")
    assert "exists" in info and "isDir" in info


def test_diagnostic_paths_existing_library(temp_dir):
    photos = Path(temp_dir) / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"fake-image")
    app = make_app(temp_dir)
    client = app.test_client()
    response = client.get("/api/diagnostic/paths")
    assert response.status_code == 200
    info = response.get_json()["testlib"]
    assert info["exists"] is True
    assert info["isDir"] is True
    assert info["readable"] is True
    assert "device" in info
    assert "inode" in info
    assert "realpath" in info
    assert info["itemCount"] >= 1


# ---------------------------------------------------------------------------
# POST /api/upload (standalone batch upload)
# ---------------------------------------------------------------------------

def test_standalone_upload(temp_dir):
    upload_root = Path(temp_dir) / "uploads"
    photos = Path(temp_dir) / "photos"
    photos.mkdir()
    app = make_app(temp_dir, extra=f'uploadRoot: "{upload_root}"\nlimits:\n  upload:\n    maxFiles: 10\n    maxBytesPerFile: 1048576\n    maxBytesTotal: 10485760')
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("testuser")["token"]
    headers = bearer(token)

    data = {
        "uploadName": "Batch One",
        "files": [
            (io.BytesIO(jpeg_bytes()), "one.jpg"),
            (io.BytesIO(jpeg_bytes()), "two.jpg"),
        ],
    }
    response = client.post(
        "/api/upload", data=data, content_type="multipart/form-data", headers=headers
    )
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body["uploadName"] == "Batch One"
    assert body["uploadId"]
    assert body["targetDirectory"]
    assert "files" in body
    ok = [f for f in body["files"] if f.get("status") == "ok"]
    assert len(ok) == 2
    errors = [f for f in body["files"] if f.get("status") != "ok"]
    assert errors == []
    batch_dir = upload_root / body["targetDirectory"]
    for f in ok:
        assert (batch_dir / f["storedName"]).exists()
        assert f["sizeBytes"] > 0
        assert f["relativePath"] == f"{body['targetDirectory']}/{f['storedName']}"


def test_standalone_upload_requires_upload_name(temp_dir):
    photos = Path(temp_dir) / "photos"
    photos.mkdir()
    app = make_app(temp_dir)
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("testuser")["token"]
    headers = bearer(token)

    response = client.post(
        "/api/upload",
        data={"files": [(io.BytesIO(jpeg_bytes()), "one.jpg")]},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert response.status_code == 400


def test_standalone_upload_enforces_per_file_limit(temp_dir):
    upload_root = Path(temp_dir) / "uploads"
    app = make_app(temp_dir, extra=f'uploadRoot: "{upload_root}"\nlimits:\n  upload:\n    maxBytesPerFile: 100')
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("testuser")["token"]
    headers = bearer(token)

    response = client.post(
        "/api/upload",
        data={"uploadName": "Big", "files": [(io.BytesIO(b"x" * 200), "big.jpg")]},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert response.status_code == 200
    body = response.get_json()
    errors = [f for f in body["files"] if f.get("status") != "ok"]
    assert len(errors) == 1
    assert errors[0]["errorCode"] == "FILE_TOO_LARGE"


def test_standalone_upload_to_library_folder(temp_dir):
    photos = Path(temp_dir) / "photos"
    photos.mkdir()
    app = make_app(temp_dir)
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("testuser")["token"]
    headers = bearer(token)

    response = client.post(
        "/api/upload",
        data={
            "uploadName": "direct",
            "libraryId": "testlib",
            "folder": "incoming",
            "files": [(io.BytesIO(jpeg_bytes()), "one.jpg")],
        },
        content_type="multipart/form-data",
        headers=headers,
    )
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body["libraryId"] == "testlib"
    assert body["targetDirectory"] == "incoming"
    ok = [f for f in body["files"] if f.get("status") == "ok"]
    assert len(ok) == 1
    assert (photos / "incoming" / ok[0]["storedName"]).exists()


# ---------------------------------------------------------------------------
# Correction flag on PATCH /api/media/<id> + exposure in GET detail/list
# ---------------------------------------------------------------------------

def test_correction_flag_detail_and_list(temp_dir, monkeypatch):
    photos = Path(temp_dir) / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(jpeg_bytes())
    app = make_app(temp_dir)
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("testuser")["token"]
    headers = bearer(token)

    # exiftool is not installed in this environment; stub the metadata writer
    monkeypatch.setattr(
        "backend.media.routes.MetadataWriter.write_metadata", lambda *a, **k: True
    )
    media_id_url = "testlib%7Ca.jpg"

    # Flag for correction
    response = client.patch(
        f"/api/media/{media_id_url}",
        json={"correctionNeeded": True, "correctionNotes": "check exposure"},
        headers=headers,
    )
    assert response.status_code == 200, response.data

    # corrections.csv now holds an active correction
    corr = read_corrections(str(photos))
    assert "a.jpg" in corr
    assert corr["a.jpg"]["correctionNotes"] == "check exposure"

    # Detail response exposes correction (object + flattened fields)
    response = client.get(f"/api/media/{media_id_url}", headers=headers)
    assert response.status_code == 200
    detail = response.get_json()
    assert detail["correctionNeeded"] is True
    assert detail["correctionNotes"] == "check exposure"
    assert detail["flaggedAt"]
    assert detail["correction"]["active"] is True

    # List response exposes correction too
    response = client.get(
        "/api/libraries/testlib/folders/testlib|/media?reviewStatus=all", headers=headers
    )
    assert response.status_code == 200
    entry = [e for e in response.get_json() if e["filename"] == "a.jpg"][0]
    assert entry["correctionNeeded"] is True
    assert entry["correctionNotes"] == "check exposure"
    assert entry["flaggedAt"]

    # Notes-only update also flags
    client.patch(
        f"/api/media/{media_id_url}",
        json={"correctionNotes": "notes only"},
        headers=headers,
    )
    detail = client.get(f"/api/media/{media_id_url}", headers=headers).get_json()
    assert detail["correctionNeeded"] is True
    assert detail["correctionNotes"] == "notes only"

    # Clear the flag
    response = client.patch(
        f"/api/media/{media_id_url}", json={"correctionNeeded": False}, headers=headers
    )
    assert response.status_code == 200
    detail = client.get(f"/api/media/{media_id_url}", headers=headers).get_json()
    assert detail.get("correctionNeeded") is not True
    assert read_corrections(str(photos)) == {}


# ---------------------------------------------------------------------------
# Token-in-query auth for image endpoints
# ---------------------------------------------------------------------------

def test_token_query_auth_for_image_endpoints(temp_dir):
    photos = Path(temp_dir) / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(jpeg_bytes())
    app = make_app(temp_dir)
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("testuser")["token"]
    media_id_url = "testlib%7Ca.jpg"

    # No token -> 401
    assert client.get(f"/api/media/{media_id_url}/thumbnail").status_code == 401
    # Invalid token -> 401
    assert client.get(f"/api/media/{media_id_url}/thumbnail?token=nope").status_code == 401
    # Valid query token -> 200
    response = client.get(f"/api/media/{media_id_url}/thumbnail?token={token}")
    assert response.status_code == 200, response.data
    assert response.content_type == "image/jpeg"
    # Also works for preview and download
    assert client.get(f"/api/media/{media_id_url}/preview?token={token}").status_code == 200
    assert client.get(f"/api/media/{media_id_url}/download?token={token}").status_code == 200


# ---------------------------------------------------------------------------
# MFA current-user endpoints (config admin fallback)
# ---------------------------------------------------------------------------

def _admin_config(temp_dir):
    admin_hash = bcrypt.hashpw(b"adminpass", bcrypt.gensalt()).decode()
    return f"""
auth:
  enabled: true
  users:
    - username: "testuser"
      passwordHash: "{TESTUSER_PASSWORD_HASH}"
  adminUser:
    username: "admin"
    passwordHash: "{admin_hash}"
"""


def test_mfa_current_user_config_admin(temp_dir):
    app = make_app(temp_dir, extra=_admin_config(temp_dir))
    client = app.test_client()
    token = JWTManager("test-secret-key").create_token("admin")["token"]
    headers = bearer(token)

    # Auth required
    anon = app.test_client()
    assert anon.get("/api/auth/mfa/setup").status_code == 401

    # Setup: secret + QR + URI
    response = client.get("/api/auth/mfa/setup", headers=headers)
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert "secret" in body and "qrCode" in body and "uri" in body
    assert body["uri"].startswith("otpauth://totp/")
    secret = body["secret"]

    # Secret persisted to config adminUser via save_config()
    reloaded = Config(os.path.join(temp_dir, "config.yaml"))
    assert reloaded.get_admin_user()["mfaSecret"] == secret

    # Verify with a valid TOTP code
    code = pyotp.TOTP(secret).now()
    response = client.post("/api/auth/mfa/verify", json={"token": code}, headers=headers)
    assert response.status_code == 200
    assert "message" in response.get_json()

    # Invalid token rejected
    response = client.post("/api/auth/mfa/verify", json={"token": "000000"}, headers=headers)
    assert response.status_code == 400

    # Disable with wrong password -> 401
    response = client.post(
        "/api/auth/mfa/disable", json={"password": "wrong"}, headers=headers
    )
    assert response.status_code == 401

    # Disable with correct password
    response = client.post(
        "/api/auth/mfa/disable", json={"password": "adminpass"}, headers=headers
    )
    assert response.status_code == 200
    assert "message" in response.get_json()
    # Persisted to the config file (fresh Config read from disk)
    reloaded_after = Config(os.path.join(temp_dir, "config.yaml"))
    assert reloaded_after.get_admin_user().get("mfaSecret") in (None, "")

    # Setup works again after disable
    response = client.get("/api/auth/mfa/setup", headers=headers)
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# MFA current-user endpoints (DB user path)
# ---------------------------------------------------------------------------

def test_mfa_current_user_db_user(temp_dir, monkeypatch):
    app = make_app(temp_dir)
    client = app.test_client()

    fake_password_hash = bcrypt.hashpw(b"pw", bcrypt.gensalt()).decode()

    class FakeUser:
        def __init__(self):
            self.username = "dbuser"
            self.password_hash = fake_password_hash
            self.mfa_secret = None

    fake = FakeUser()

    class FakeUserService:
        @staticmethod
        def get_user(username=None, email=None):
            return fake if username == "dbuser" else None

        @staticmethod
        def update_user(user, **kwargs):
            for key, value in kwargs.items():
                setattr(user, key, value)
            return user

    monkeypatch.setattr("backend.auth.routes.UserService", FakeUserService)

    token = JWTManager("test-secret-key").create_token("dbuser")["token"]
    headers = bearer(token)

    response = client.get("/api/auth/mfa/setup", headers=headers)
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert "secret" in body and "qrCode" in body and "uri" in body
    assert fake.mfa_secret is not None
    secret = body["secret"]

    code = pyotp.TOTP(secret).now()
    response = client.post("/api/auth/mfa/verify", json={"token": code}, headers=headers)
    assert response.status_code == 200

    response = client.post(
        "/api/auth/mfa/disable", json={"password": "bad"}, headers=headers
    )
    assert response.status_code == 401

    response = client.post(
        "/api/auth/mfa/disable", json={"password": "pw"}, headers=headers
    )
    assert response.status_code == 200
    assert fake.mfa_secret == ""
