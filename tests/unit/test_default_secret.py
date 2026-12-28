"""Tests for default JWT secret guard."""
import os
import tempfile
import yaml
import pytest
from backend.app import create_app

def test_default_secret_raises_error_if_not_allowed():
    """Default secret is refused unless allow flag or env var is set."""
    config_content = {
        'server': {
            'port': 4750,
            'host': '0.0.0.0',
            'jwtSecret': 'change-me-in-production',
            # No allowDefaultJwtSecretForDev key
        },
        'auth': {
            'enabled': True,
            'users': []
        },
        'libraries': [
            {
                'id': 'test',
                'rootPath': '/tmp/test'
            }
        ],
        'thumbnailCacheRoot': '/tmp/thumbnails'
    }
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
        yaml.dump(config_content, f)
        config_path = f.name

    try:
        # Should raise RuntimeError because default secret is not allowed
        create_app(config_path)
        pytest.fail("RuntimeError was expected but not raised")
    except RuntimeError as e:
        assert "Default JWT secret is not allowed" in str(e)

def test_default_secret_allowed_if_config_or_env_sets(monkeypatch):
    """Default secret is allowed if explicitly permitted via config or env."""
    config_content = {
        'server': {
            'port': 4750,
            'host': '0.0.0.0',
            'jwtSecret': 'change-me-in-production',
            'allowDefaultJwtSecretForDev': True  # Allow override
        },
        'auth': {
            'enabled': True,
            'users': []
        },
        'libraries': [
            {
                'id': 'test',
                'rootPath': '/tmp/test'
            }
        ],
        'thumbnailCacheRoot': '/tmp/thumbnails'
    }
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
        yaml.dump(config_content, f)
        config_path = f.name

    try:
        # Should not raise an exception
        app = create_app(config_path)
        assert app is not None
    finally:
        os.unlink(config_path)