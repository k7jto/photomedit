"""Integration tests for authentication."""
import pytest

def test_login_success(client):
    """Test successful login."""
    response = client.post('/api/auth/login', json={
        'username': 'testuser',
        'password': 'testpass'
    })
    assert response.status_code == 200


def test_login_missing_fields(client):
    """Test login with missing fields."""
    response = client.post('/api/auth/login', json={})
    assert response.status_code == 400


def test_login_invalid_credentials(client):
    """Test login with invalid credentials."""
    response = client.post('/api/auth/login', json={
        'username': 'nonexistent',
        'password': 'wrongpass'
    })
    assert response.status_code == 401


def test_health_endpoint_unauthenticated(client):
    """Test that /api/health is unauthenticated and returns 200."""
    response = client.get('/api/health')
    assert response.status_code == 200


def test_health_endpoint_unauthenticated_v2(client):
    """Test that /health is unauthenticated and returns 200."""
    response = client.get('/health')
    assert response.status_code == 200


def test_protected_endpoint_requires_auth(client):
    """Test that protected endpoints reject unauthenticated requests."""
    response = client.get('/api/libraries')
    assert response.status_code == 401


def test_login_rate_limit(client):
    """Test login rate limiting returns 429 after multiple failures."""
    # Use a unique username for this test to avoid rate limit collisions
    unique_user = "ratelimit_test_user"
    for i in range(6):
        response = client.post('/api/auth/login', json={
            'username': unique_user,
            'password': 'wrongpass'
        })
        if i < 5:
            # First 5 attempts should fail with 401
            assert response.status_code == 401
        else:
            # 6th attempt should trigger rate limit
            assert response.status_code == 429


def test_login_disallowed_origin(client):
    """Test login with disallowed Origin returns 403."""
    response = client.post('/api/auth/login', json={}, headers={'Origin': 'http://evil.com'})
    assert response.status_code == 403


def test_successful_login_then_cookie_auth_missing_origin(client):
    """Test cookie-auth POST CSRF behavior."""
    # Login with allowed Origin
    response = client.post('/api/auth/login', json={'username': 'testuser', 'password': 'testpass'}, headers={'Origin': 'http://localhost:3000'})
    assert response.status_code == 200
    # Extract session cookie
    cookie_header = response.headers['Set-Cookie']
    cookie_part = cookie_header.split(';', 1)[0]  # e.g. 'session=abcd1234'
    session_value = cookie_part.split('=', 1)[1]
    # CSRF check: missing Origin should fail with 403
    resp_missing = client.post('/api/libraries/testlib/upload', data={'targetFolder': 'uploads'}, headers={'Cookie': 'session=' + session_value})
    assert resp_missing.status_code == 403
    # With allowed Origin present, CSRF should NOT fail (expect 400/404)
    resp_allowed = client.post('/api/libraries/testlib/upload', data={'targetFolder': 'uploads'}, headers={'Origin': 'http://localhost:3000', 'Cookie': 'session=' + session_value})
    assert resp_allowed.status_code != 403  # may be 400 or 404


def test_bearer_token_without_origin_passes_csrf(client):
    """Test Bearer POST without Origin passes CSRF (no 403/401)."""
    from backend.auth.jwt import JWTManager
    cfg = client.application.config.get("PHOTOMEDIT_CONFIG")
    token_dict = JWTManager(cfg.jwt_secret).create_token('testuser')
    token = token_dict['token']
    # POST to a protected endpoint with Bearer token but no Origin header
    response = client.post('/api/libraries/testlib/upload', headers={'Authorization': 'Bearer ' + token}, data={'targetFolder': 'uploads'})
    assert response.status_code not in [401, 403]  # may be 400 or 404, that's acceptable


def test_unknown_origin_on_get_with_bearer(client):
    """Test unknown Origin on GET with Bearer does not get Access-Control-Allow-Origin."""
    from backend.auth.jwt import JWTManager
    cfg = client.application.config.get("PHOTOMEDIT_CONFIG")
    token_dict = JWTManager(cfg.jwt_secret).create_token('testuser')
    token = token_dict['token']
    headers = {'Authorization': 'Bearer ' + token, 'Origin': 'http://evil.com'}
    response = client.get('/api/libraries', headers=headers)
    assert response.status_code == 200
    assert 'Access-Control-Allow-Origin' not in response.headers


def test_default_jwt_secret_guard(client):
    """Test default JWT secret is refused at startup unless allowed for dev."""
    from backend.app import create_app
    import tempfile, yaml
    # Create a config with default secret and no dev override
    cfg = {
        'server': {'port': 4750, 'host': '0.0.0.0', 'jwtSecret': 'change-me-in-production'},
        'auth': {'enabled': True, 'users': []},
        'libraries': [{'id': 'test', 'rootPath': '/tmp/test'}],
        'thumbnailCacheRoot': '/tmp/test_thumbnails'
    }
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
        yaml.dump(cfg, f)
        config_path = f.name

    try:
        # Should raise RuntimeError because default secret is not allowed
        create_app(config_path)
        pytest.fail("RuntimeError was expected but not raised")
    except RuntimeError as e:
        assert "Default JWT secret is not allowed" in str(e)
    finally:
        import os
        os.unlink(config_path)
