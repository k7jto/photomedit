"""Main Flask application."""
import os
import logging
import urllib.parse
from flask import Flask, jsonify, send_from_directory, request, current_app
from flask_cors import CORS
from backend.config.loader import Config
from backend.security.headers import apply_security_headers
from backend.auth.jwt import JWTManager
from backend.auth.routes import auth_bp
from backend.download.routes import download_bp
from backend.libraries.routes import libraries_bp
from backend.media.routes import media_bp
from backend.publish.routes import publish_bp
from backend.admin.routes import admin_bp
from backend.search.routes import search_bp
from backend.upload.routes import upload_bp

def create_app(config_path: str = None):
    """Create and configure Flask application."""
    # Serve built frontend assets at /static/<path:filename> from frontend/build/static.
    # static_folder is relative to the app root path (backend/), so this resolves to
    # <repo>/frontend/build/static locally and /app/frontend/build/static in Docker.
    app = Flask(__name__, static_folder='../frontend/build/static', static_url_path='/static')

    # Load configuration early
    try:
        config = Config(config_path)
        app.config['PHOTOMEDIT_CONFIG'] = config
        app.config['PHOTOMEDIT_CONFIG_PATH'] = os.path.abspath(config_path)
        app.config["MAX_CONTENT_LENGTH"] = config.max_upload_size
        app.config['LOGIN_ATTEMPTS'] = {}  # Initialize login attempt tracking
    except Exception as e:
        logging.error(f"Failed to load configuration: {e}")
        raise
    # Check for default JWT secret guard
    default_placeholders = {
        "change-me-in-production",
        "change-me-in-production-use-strong-random-secret",
        ""
    }
    if config.jwt_secret in default_placeholders:
        # If default secret is allowed for dev, just log a warning
        if getattr(config, 'allow_default_jwt_secret_for_dev', False):
            logging.warning(
                "Configuration loaded: Default JWT secret is allowed for local development. "
                "Remember to set a secure JWT secret for production."
            )
        else:
            raise RuntimeError(
                "Default JWT secret is not allowed. Set a secure JWT secret with a strong random value, "
                "or set PHOTOMEDIT_ALLOW_DEFAULT_JWT_SECRET=1 to allow the default for local development. "
                "Never use the default secret in production."
            )
    
    # Enable CORS with origins from config
    cors_origins = getattr(config, 'cors_origins', None) or config.raw.get('server',{}).get('corsOrigins')
    if cors_origins is None:
        cors_origins = ["http://localhost:3000", "http://localhost:5173", "http://localhost:4750"]
    CORS(app, origins=cors_origins, supports_credentials=True)

    # Configure logging
    logging.basicConfig(
        level=getattr(config, 'log_level', 'INFO').upper(),
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    # Lightweight startup filesystem diagnostics (paths/mounts only, no secrets)
    _run_startup_diagnostics(config)

    # Apply security headers
    apply_security_headers(app)

    # Initialize database only when a DB is configured (optional feature from 1.1).
    # Avoid attempting a 10s TCP connect on every create_app() when no DB exists.
    db_enabled = bool(getattr(config, 'database', None)) or bool(os.getenv('DB_HOST'))
    if db_enabled:
        try:
            from backend.database.connection import init_db
            init_db()
            logging.info("Database initialized")
        except Exception as e:
            logging.error(f"Failed to initialize database: {e}")

    # JWT manager
    jwt_manager = JWTManager(config.jwt_secret)
    app.config['JWT_MANAGER'] = jwt_manager

    # Authentication middleware
    @app.before_request
    def check_auth():
        """Check JWT authentication for protected routes."""
        # Exempt health, login, logout, static, and serve_frontend routes

        if request.path in ('/health', '/api/health'):
            return
        if request.path.startswith('/static/'):
            return
        if request.endpoint in ['auth.login', 'auth.logout', 'serve_frontend', 'diagnostic_paths', 'favicon']:
            # CSRF check for state-changing requests (login/logout are state-changing)
            if request.method in ['POST', 'PUT', 'PATCH', 'DELETE']:
                origin = request.headers.get('Origin') or request.headers.get('Referer')
                allowed_origins = getattr(config, 'cors_origins', None) or config.raw.get('server', {}).get('corsOrigins')
                if not allowed_origins:
                    allowed_origins = ["http://localhost:3000", "http://localhost:5173", "http://localhost:4750"]
                # Missing origin is not rejected here (only present-but-disallowed origins are).
                if origin:
                    validation_response = _validate_origin(origin, allowed_origins)
                    if validation_response:
                        return validation_response
            return
        if not config.auth_enabled:
            return

        # 1. Try session cookie (JWT) for all protected endpoints
        session_cookie = request.cookies.get('session')
        used_session_cookie = False
        if session_cookie:
            payload = jwt_manager.verify_token(session_cookie)
            if payload:
                request.current_user = payload.get('username')
                used_session_cookie = True
                # CSRF check for state-changing requests when using session cookie
                if request.method in ['POST', 'PUT', 'PATCH', 'DELETE']:
                    # Exempt health route
                    if request.path != '/api/health':
                        # Only enforce CSRF for session cookie auth, not for Bearer token
                        auth_header = request.headers.get('Authorization', '')
                        if not (auth_header.startswith('Bearer ')):
                            origin = request.headers.get('Origin') or request.headers.get('Referer')
                            allowed_origins = getattr(config, 'cors_origins', None) or config.raw.get('server', {}).get('corsOrigins')
                            if not allowed_origins:
                                allowed_origins = ["http://localhost:3000", "http://localhost:5173", "http://localhost:4750"]
                            # Validate origin using helper function
                            validation_response = _validate_origin(origin, allowed_origins)
                            if validation_response:
                                return validation_response
                return  # successful cookie auth

        # 2. Fall back to Bearer token for API clients
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            token = auth_header[7:]
            payload = jwt_manager.verify_token(token)
            if payload:
                request.current_user = payload.get('username')
                return  # successful Bearer token auth (no CSRF check)

        # 3. Token-in-query for image endpoints (thumbnail/preview/download),
        #    e.g.  tags that cannot send a session cookie or Bearer header.
        #    Session cookie and Bearer paths above remain unchanged.
        if any(segment in request.path for segment in ('/thumbnail', '/preview', '/download')):
            token = request.args.get('token')
            if token:
                payload = jwt_manager.verify_token(token)
                if payload:
                    request.current_user = payload.get('username')
                    return  # authenticated via query token

        # 4. If neither works, reject
        return jsonify({'error': 'unauthorized',
                        'message': 'Missing or invalid session cookie or Bearer token'}), 401

    # Diagnostic endpoint: filesystem info for configured library roots.
    # Exempt from authentication (read-only, no secrets logged).
    @app.route('/api/diagnostic/paths', methods=['GET'])
    def diagnostic_paths():
        """JSON diagnostics of configured library roots (existence, mount/device info, resolved paths)."""
        import os

        config = current_app.config.get('PHOTOMEDIT_CONFIG')
        if not config:
            return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500

        diagnostics = {}

        for library in getattr(config, 'libraries', []) or []:
            lib_id = library.get('id', 'unknown')
            root_path = library.get('rootPath', '')

            lib_info = {
                'rootPath': root_path,
                'exists': os.path.exists(root_path),
                'isDir': os.path.isdir(root_path) if os.path.exists(root_path) else False,
                'readable': os.access(root_path, os.R_OK) if os.path.exists(root_path) else False,
                'writable': os.access(root_path, os.W_OK) if os.path.exists(root_path) else False,
            }

            if os.path.exists(root_path):
                try:
                    root_stat = os.stat(root_path)
                    lib_info['device'] = root_stat.st_dev
                    lib_info['inode'] = root_stat.st_ino
                    lib_info['realpath'] = os.path.realpath(root_path)

                    parent = os.path.dirname(root_path)
                    if os.path.exists(parent):
                        parent_stat = os.stat(parent)
                        lib_info['isMountPoint'] = (root_stat.st_dev != parent_stat.st_dev)
                        lib_info['parentDevice'] = parent_stat.st_dev

                    try:
                        items = os.listdir(root_path)
                        lib_info['itemCount'] = len(items)
                        lib_info['sampleItems'] = items[:10]
                    except Exception as e:
                        lib_info['listError'] = str(e)
                except Exception as e:
                    lib_info['statError'] = str(e)

            diagnostics[lib_id] = lib_info

        return jsonify(diagnostics), 200

    # Serve favicon (copied by Vite from frontend/public/favicon.ico to build root)
    @app.route('/favicon.ico')
    def favicon():
        build_dir = os.path.dirname(app.static_folder)
        for candidate in (os.path.join(build_dir, 'favicon.ico'),
                          os.path.join(app.static_folder, 'favicon.ico')):
            if os.path.isfile(candidate):
                return send_from_directory(os.path.dirname(candidate), 'favicon.ico')
        return '', 204

    # Request logging to database (only when DB is configured)
    if db_enabled:
        @app.after_request
        def log_request(response):
            if request.path.startswith('/api/'):
                try:
                    from backend.database.log_service import LogService
                    level = 'ERROR' if response.status_code >= 400 else 'INFO'
                    message = f"{request.method} {request.path} - {response.status_code}"
                    details = None
                    if response.status_code >= 400 and response.is_json:
                        data = response.get_json(silent=True) or {}
                        if data.get('message'):
                            message += f": {data['message']}"
                            details = {'error': data.get('error'), 'message': data.get('message')}
                    LogService.log(
                        level=level,
                        message=message,
                        logger_name='api.request',
                        user=getattr(request, 'current_user', None),
                        ip_address=request.remote_addr,
                        details=details,
                    )
                except Exception as e:
                    logging.debug(f"Database request logging skipped: {e}")
            return response

    # Register blueprints
    app.register_blueprint(auth_bp, url_prefix='/api/auth')
    app.register_blueprint(admin_bp, url_prefix='/api/admin')
    app.register_blueprint(download_bp, url_prefix='/api')
    app.register_blueprint(publish_bp, url_prefix='/api')
    app.register_blueprint(libraries_bp, url_prefix='/api')
    app.register_blueprint(media_bp, url_prefix='/api')
    app.register_blueprint(search_bp, url_prefix='/api')
    app.register_blueprint(upload_bp, url_prefix='/api')



    # Serve frontend SPA - catch-all for non-API, non-static routes
    @app.route('/', defaults={'path': ''})
    @app.route('/<path:path>')
    def serve_frontend(path):
        """Serve React frontend."""
        # API routes return 404 JSON (never index.html)
        if path == 'api' or path.startswith('api/'):
            return jsonify({'error': 'not_found', 'message': 'Resource not found'}), 404
        # Built assets live under /static/<path:filename> and are served by Flask's
        # static handler with the correct MIME type. If a missing static asset
        # reaches this handler, return 404 instead of index.html.
        if path.startswith('static/'):
            return jsonify({'error': 'not_found', 'message': 'Resource not found'}), 404
        # All other routes return index.html for SPA client-side routing
        build_dir = os.path.dirname(app.static_folder)
        return send_from_directory(build_dir, 'index.html')

    # Error handlers
    @app.errorhandler(404)
    def not_found(error):
        return jsonify({'error': 'not_found', 'message': 'Resource not found'}), 404

    @app.errorhandler(500)
    def internal_error(error):
        return jsonify({'error': 'internal_error', 'message': 'Internal server error'}), 500

    @app.errorhandler(413)
    def request_entity_too_large(error):
        return jsonify({'error': 'request_too_large', 'message': 'Request payload exceeds allowed size limit'}), 413

    # Health endpoint (exempt from auth)
    @app.route('/api/health')
    @app.route('/health')
    def health():
        return jsonify({'status': 'ok'}), 200

    return app

def _run_startup_diagnostics(config) -> None:
    """Log lightweight filesystem diagnostics for configured library roots.

    Logs path existence, type, readability, device/mount info and a sample of
    directory contents. No secrets are logged.
    """
    import os

    logger = logging.getLogger(__name__)
    libraries = getattr(config, 'libraries', []) or []
    logger.info("=" * 80)
    logger.info("FILESYSTEM DIAGNOSTICS - STARTUP")
    logger.info("=" * 80)

    for library in libraries:
        lib_id = library.get('id', 'unknown')
        root_path = library.get('rootPath', '')

        logger.info(f"--- Library: {lib_id} ---")
        logger.info(f"  Config rootPath: {root_path}")
        logger.info(f"  Path exists: {os.path.exists(root_path)}")

        if os.path.exists(root_path):
            logger.info(f"  Is directory: {os.path.isdir(root_path)}")
            logger.info(f"  Readable: {os.access(root_path, os.R_OK)}")
            logger.info(f"  Writable: {os.access(root_path, os.W_OK)}")

            try:
                root_stat = os.stat(root_path)
                logger.info(f"  Device ID: {root_stat.st_dev}")
                logger.info(f"  Inode: {root_stat.st_ino}")
                logger.info(f"  Real path (resolved): {os.path.realpath(root_path)}")

                parent = os.path.dirname(root_path)
                if os.path.exists(parent):
                    parent_stat = os.stat(parent)
                    logger.info(
                        f"  Is mount point: {root_stat.st_dev != parent_stat.st_dev} "
                        f"(parent device: {parent_stat.st_dev})"
                    )

                try:
                    items = os.listdir(root_path)
                    logger.info(f"  Item count: {len(items)}")
                    logger.info(f"  Sample items (first 20): {items[:20]}")
                except PermissionError as e:
                    logger.error(f"  Permission denied listing directory: {e}")
                except Exception as e:
                    logger.error(f"  Error listing directory: {e}")
            except Exception as e:
                logger.error(f"  Error getting path info: {e}")
        else:
            parent = os.path.dirname(root_path)
            if os.path.exists(parent):
                logger.info(f"  Parent directory exists: {parent}")
                logger.info(f"  Parent is directory: {os.path.isdir(parent)}")
                logger.info(f"  Parent readable: {os.access(parent, os.R_OK)}")
                logger.info(f"  Parent writable: {os.access(parent, os.W_OK)}")
            else:
                logger.error(f"  Parent directory also does not exist: {parent}")

    logger.info("=" * 80)
    logger.info("END FILESYSTEM DIAGNOSTICS")
    logger.info("=" * 80)


def _validate_origin(origin, allowed_origins):
    """Validate origin against allowed CORS origins for CSRF protection.

    Args:
        origin: The Origin or Referer header value from the request.
        allowed_origins: List of allowed origin strings.

    Returns:
        None if origin is valid, otherwise a 403 JSON response.
    """
    # Require Origin or Referer for CSRF checking; missing => reject
    if not origin:
        return jsonify({'csrf_origin_mismatch': True, 'message': 'Origin missing'}), 403
    
    # Parse Referer to extract scheme and netloc (origin)
    parsed = urllib.parse.urlparse(origin)
    # Use scheme://netloc as normalized origin (no path, trailing slash removed later)
    origin_normalized = f"{parsed.scheme}://{parsed.netloc}"
    origin_normalized = origin_normalized.rstrip('/')
    
    # Normalize allowed origins by stripping trailing slashes
    allowed_set = {o.rstrip('/') for o in allowed_origins}
    
    if origin_normalized in allowed_set:
        return None
    
    # Allow same-origin requests: an Origin that matches the request's own host
    # (scheme + host + port, honoring X-Forwarded-Proto/Host behind a reverse proxy)
    # is always accepted. This lets self-hosted instances (e.g. Synology at
    # http://192.168.x.x:4750) log in even when that host is not listed in
    # server.corsOrigins. Foreign origins are still rejected.
    request_origin = None
    try:
        scheme = request.headers.get('X-Forwarded-Proto', request.scheme)
        host = request.headers.get('X-Forwarded-Host', request.host)
        request_origin = f"{scheme}://{host}".rstrip('/')
    except RuntimeError:
        # No request context (should not happen when called from before_request)
        request_origin = None
    
    if request_origin and origin_normalized == request_origin:
        return None
    
    return jsonify({'csrf_origin_mismatch': True, 'message': 'Origin check failed'}), 403


if __name__ == '__main__':
    config_path = os.getenv('PHOTOMEDIT_CONFIG', 'config.yaml')
    app = create_app(config_path)
    app.run(host='0.0.0.0', port=4750, debug=False)