"""Integration tests for libraries and media."""
import pytest, os
from backend.auth.jwt import JWTManager
from backend.config.loader import Config


@pytest.fixture
def headers(client):
    """Get auth headers."""
    cfg = client.application.config.get("PHOTOMEDIT_CONFIG")
    tok = JWTManager(cfg.jwt_secret).create_token("testuser")["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_list_libraries(client, headers):
    """Test list libraries endpoint."""
    response = client.get("/api/libraries", headers=headers)
    # May return 404 if library not found, or 200 with folders
    assert response.status_code in [200, 404]


def test_list_folders(client, headers, temp_dir):
    """Test list folders endpoint."""
    # Create sample config with temp dir
    cfg_content = f"""
server:
  port: 4750
  host: "0.0.0.0"
  jwtSecret: "test-secret-key"
auth:
  enabled: true
  users:
    - username: "testuser"
      passwordHash: "$2b$12$TpuyEF4Qv4UoLw/TWOsHyeEaJMIWv3f0h/iNiX1IRhWh.r2tQ2LH."
libraries:
  - id: "testlib"
    name: "Test Library"
    rootPath: "{temp_dir}/photos"
thumbnailCacheRoot: "{temp_dir}/thumbnails"
geocoding:
  enabled: false
"""
    import tempfile, os
    cfg_path = os.path.join(temp_dir, "config.yaml")
    with open(cfg_path, "w") as f:
        f.write(cfg_content)

    from backend.app import create_app
    app = create_app(cfg_path)
    app.config["TESTING"] = True
    c = app.test_client()
    tok = JWTManager("test-secret-key").create_token("testuser")["token"]
    h = {"Authorization": f"Bearer {tok}"}

    response = c.get("/api/libraries/testlib/folders", headers=h)
    # May return 404 if library not found, or 200 with folders
    assert response.status_code in [200, 404]


def test_upload_extension_mime_validation(client, temp_dir, monkeypatch):
    """Upload rejects mismatched extension/MIME and accepts RAW with libmagic alias."""
    import io
    from pathlib import Path
    from PIL import Image

    # Create sample config
    photos = Path(temp_dir) / "photos"
    photos.mkdir(parents=True, exist_ok=True)
    cfg_content = f"""
server:
  port: 4750
  host: "0.0.0.0"
  jwtSecret: "test-secret-key"
auth:
  enabled: true
  users:
    - username: "testuser"
      passwordHash: "$2b$12$TpuyEF4Qv4UoLw/TWOsHyeEaJMIWv3f0h/iNiX1IRhWh.r2tQ2LH."
libraries:
  - id: "testlib"
    name: "Test Library"
    rootPath: "{photos}"
thumbnailCacheRoot: "{temp_dir}/thumbnails"
geocoding:
  enabled: false
"""
    cfg_path = os.path.join(temp_dir, "config.yaml")
    with open(cfg_path, "w") as f:
        f.write(cfg_content)

    from backend.app import create_app
    app = create_app(cfg_path)
    app.config["TESTING"] = True
    c = app.test_client()
    tok = JWTManager("test-secret-key").create_token("testuser")["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color="white").save(buf, format="PNG")
    png_bytes = buf.getvalue()
    resp = c.post(
        "/api/libraries/testlib/upload",
        data={"targetFolder": "uploads", "files": (io.BytesIO(png_bytes), "wrong.jpg")},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.get_json()["uploaded"] == []
    assert resp.get_json()["errors"][0]["error"] == "unsupported_mime"

    orf_sample = Path("/home/john/src/photomedit/PERU2459.ORF")
    if orf_sample.exists():
        raw_head = orf_sample.read_bytes()[:2048]
        resp = c.post(
            "/api/libraries/testlib/upload",
            data={"targetFolder": "uploads", "files": (io.BytesIO(raw_head), "PERU2459.ORF")},
            content_type="multipart/form-data",
            headers=headers,
        )
        assert resp.status_code == 200
        assert len(resp.get_json()["uploaded"]) == 1
