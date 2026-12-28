"""Integration tests for SPA/static routing and CSRF origin validation.

Covers the production serving regression:
  * built assets are served at /static/<asset> with correct MIME types,
  * SPA routes return index.html for client-side navigation,
  * missing static assets and unknown /api/* paths return 404 (not index.html),
  * same-origin CSRF is accepted while foreign origins are rejected.
"""
import os
import re
import pytest

BUILD_STATIC = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', 'frontend', 'build', 'static')
)


def _find_asset(suffix):
    """Discover the current hashed Vite asset name instead of hardcoding a hash."""
    for name in sorted(os.listdir(BUILD_STATIC)):
        if re.fullmatch(r'index-[A-Za-z0-9_-]+' + re.escape(suffix), name):
            return f'/static/{name}'
    raise AssertionError(f'No built asset matching index-* {suffix} in {BUILD_STATIC}')



def test_spa_direct_navigation_returns_index_html(client):
    """SPA routes return index.html (200, text/html) for direct navigation."""
    for path in ['/', '/login', '/library/library1',
                 '/library/library1/folder/foo', '/media/abc']:
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.content_type == 'text/html; charset=utf-8', path
        assert response.data.startswith(b'<!DOCTYPE html>'), path


def test_static_asset_served_with_correct_mime_type(client):
    """Built CSS/JS assets are served at /static/<asset> with real content types."""
    css = client.get(_find_asset('.css'))
    assert css.status_code == 200
    assert css.content_type == 'text/css; charset=utf-8'
    assert css.data.startswith(b'.logo') or b'display:flex' in css.data[:200]

    js = client.get(_find_asset('.js'))
    assert js.status_code == 200
    assert js.content_type == 'text/javascript; charset=utf-8'
    assert b'function' in js.data[:200] or js.data.strip().startswith(b'(')


def test_static_asset_not_html(client):
    """Static assets must never be served as text/html (the blank-page bug)."""
    css = client.get(_find_asset('.css'))
    assert 'text/html' not in css.content_type
    assert not css.data.startswith(b'<!DOCTYPE html>')


def test_missing_static_asset_returns_404(client):
    """Missing /static/* files return 404, never index.html."""
    response = client.get('/static/does-not-exist.css')
    assert response.status_code == 404
    assert response.content_type == 'application/json'
    assert response.get_json()['error'] == 'not_found'


def test_unknown_api_returns_json_404(client):
    """Unknown /api/* paths return JSON 404, never index.html."""
    response = client.get('/api/no-such-endpoint')
    assert response.status_code == 404
    assert response.content_type == 'application/json'
    assert response.get_json()['error'] == 'not_found'


def test_csrf_same_origin_accepted_foreign_rejected(client):
    """Same-origin login POST is accepted; foreign origin is rejected with 403."""
    # Foreign origin must be rejected (corsOrigins does not list it).
    foreign = client.post('/api/auth/login', json={},
                          headers={'Origin': 'http://evil.com'})
    assert foreign.status_code == 403
    assert foreign.get_json()['csrf_origin_mismatch'] is True

    # Same origin (Origin matches the request host, not listed in corsOrigins)
    # must pass CSRF and reach credential validation (200 with valid creds).
    same_origin = client.post('/api/auth/login', json={
        'username': 'testuser',
        'password': 'testpass',
    }, headers={'Origin': 'http://localhost'})
    assert same_origin.status_code == 200, same_origin.data

    # Configured CORS origin still works.
    cors = client.post('/api/auth/login', json={
        'username': 'testuser',
        'password': 'testpass',
    }, headers={'Origin': 'http://localhost:3000'})
    assert cors.status_code == 200, cors.data
