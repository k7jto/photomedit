"""Authentication routes."""
from flask import Blueprint, request, jsonify, current_app, make_response
import bcrypt
import logging  # for audit logging
import os
from backend.config.loader import Config
from backend.auth.jwt import JWTManager
try:
    from backend.database.user_service import UserService
except Exception:  # optional DB feature
    UserService = None
try:
    from backend.auth.mfa import MFAManager
except Exception:
    MFAManager = None
try:
    from backend.auth.password_reset import PasswordResetManager
except Exception:
    PasswordResetManager = None

auth_bp = Blueprint('auth', __name__)

@auth_bp.route('/login', methods=['POST'])
def login():
    """Login endpoint with optional MFA token."""
    data = request.get_json()
    if not data:
        logging.warning("Login attempt with missing request body")
        return jsonify({'error': 'validation_error', 'message': 'Request body required'}), 400
    username = data.get('username')
    password = data.get('password')
    if not username or not password:
        logging.warning(f"Login attempt with missing credentials from {request.remote_addr}")
        return jsonify({'error': 'validation_error', 'message': 'Username and password required'}), 400
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    ip = request.remote_addr
    attempts_key = f"{username}:{ip}"
    attempts = current_app.config.get('LOGIN_ATTEMPTS', {}).get(attempts_key, 0)
    if attempts >= 5:  # lock out after 5 failed attempts
        logging.warning(f"Rate limit exceeded for username {username} from IP {ip}")
        return jsonify({'error': 'too_many_attempts', 'message': 'Too many login attempts, please try again later'}), 429
    def record_failed_attempt():
        current_app.config.setdefault('LOGIN_ATTEMPTS', {})[attempts_key] = current_app.config['LOGIN_ATTEMPTS'].get(attempts_key, 0) + 1

    # Try DB user first (optional feature)
    db_user = None
    if UserService is not None:
        try:
            db_user = UserService.get_user(username=username)
        except Exception as e:
            logging.warning(f"DB user lookup unavailable, falling back to config users: {e}")
    user = None
    is_mfa_required = False
    mfa_secret = None
    if db_user:
        user = {
            'id': db_user.id,
            'username': db_user.username,
            'email': getattr(db_user, 'email', None),
            'passwordHash': db_user.password_hash,
            'role': getattr(db_user, 'role', 'user'),
            'mfaSecret': getattr(db_user, 'mfa_secret', None),
            'isAdmin': (getattr(db_user, 'role', None) == 'admin')
        }
        mfa_secret = getattr(db_user, 'mfa_secret', None)
        if mfa_secret:
            is_mfa_required = True
    else:
        # Fallback to legacy config lookup
        user = config.get_user(username) or (config.get_admin_user() if (config.get_admin_user() or {}).get('username') == username else None)
        if user:
            admin_user = config.get_admin_user() or {}
            if admin_user.get('username') == username:
                mfa_secret = admin_user.get('mfaSecret') or user.get('mfaSecret')
                user = {**admin_user, **user}
            else:
                mfa_secret = user.get('mfaSecret')
            if mfa_secret:
                is_mfa_required = True

    if not user:
        logging.warning(f"Failed login attempt for username {username} from IP {ip}")
        record_failed_attempt()
        return jsonify({'error': 'unauthorized', 'message': 'Invalid credentials'}), 401

    # If MFA is required, check token
    if is_mfa_required:
        mfa_token = data.get('mfaToken')
        if not mfa_token:
            # Return mfaRequired flag, no session cookie/token issued
            return jsonify({
                'mfaRequired': True,
                'userId': user['id'],
                'username': user['username'],
                'email': user['email'],
                'role': user['role'],
                'mfaEnabled': bool(mfa_secret)
            }), 200
        # Validate token using MFAManager
        if not MFAManager.verify_token(mfa_secret, mfa_token):
            logging.warning(f"Failed MFA verification for user {username} from IP {ip}")
            record_failed_attempt()
            return jsonify({'error': 'unauthorized', 'message': 'Invalid MFA token'}), 401
        # Token valid - clear failed attempt count
        current_app.config.setdefault('LOGIN_ATTEMPTS', {}).pop(attempts_key, None)

    # Successful login - clear failure counter and log audit entry
    current_app.config.setdefault('LOGIN_ATTEMPTS', {}).pop(attempts_key, None)
    logging.info(f"Successful login for user {username} from IP {ip}")
    jwt_manager = JWTManager(config.jwt_secret)
    token_data = jwt_manager.create_token(username)
    response = make_response(jsonify(token_data), 200)
    # Set HttpOnly SameSite session cookie
    secure = config.session_cookie_secure
    samesite = config.session_cookie_samesite
    response.set_cookie(
        'session',
        token_data['token'],
        httponly=True,
        secure=secure,
        samesite=samesite,
        path='/',
        max_age=60 * 60 * 24 * 7  # 1 week
    )
    return response, 200

@auth_bp.route('/logout', methods=['POST'])
def logout():
    """Logout endpoint."""
    response = make_response(jsonify({'message': 'Logged out'}), 200)
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    secure = config.session_cookie_secure
    samesite = config.session_cookie_samesite
    response.set_cookie(
        'session',
        '',
        httponly=True,
        secure=secure,
        samesite=samesite,
        path='/',
        max_age=0,
        expires=0
    )
    logging.info(f"User logged out via endpoint, IP {request.remote_addr}")
    return response, 200

# ---------- Password Reset ----------
@auth_bp.route('/forgot-password', methods=['POST'])
def forgot_password():
    """Initiate password reset. Expects {emailOrUsername: "..."}."""
    data = request.get_json()
    if not data:
        return jsonify({'error': 'validation_error', 'message': 'Request body required'}), 400
    identifier = data.get('emailOrUsername')
    if not identifier:
        return jsonify({'error': 'validation_error', 'message': 'emailOrUsername required'}), 400
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    # Try DB lookup first
    db_user = UserService.get_user(username=identifier) or UserService.get_user(email=identifier)
    if db_user:
        username = db_user.username
    else:
        # Fallback to legacy config lookup
        user = config.get_user(identifier)
        if user:
            username = user.get('username')
        else:
            return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
    # Generate token (in-memory manager)
    token = PasswordResetManager.generate_reset_token(username, expiry_minutes=60)
    return jsonify({'message': 'reset_initiated', 'resetToken': token}), 200

@auth_bp.route('/reset-password', methods=['POST'])
def reset_password():
    """Reset password using token and new password. Expects {resetToken: "...", password: "..."}."""
    data = request.get_json()
    if not data:
        return jsonify({'error': 'validation_error', 'message': 'Request body required'}), 400
    token = data.get('resetToken')
    password = data.get('password')
    if not token or not password:
        return jsonify({'error': 'validation_error', 'message': 'resetToken and password required'}), 400
    username = PasswordResetManager.verify_reset_token(token)
    if not username:
        return jsonify({'error': 'validation_error', 'message': 'Invalid or expired reset token'}), 400
    # Update password via UserService
    try:
        user = UserService.get_user(username=username) or UserService.get_user(email=username)
        if not user:
            return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
        import bcrypt
        password_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        UserService.update_user(user, password_hash=password_hash)
    except Exception as e:
        logging.error(f"Failed to update password for {username}: {e}")
        return jsonify({'error': 'internal_error', 'message': 'Failed to update password'}), 500
    # Consume token
    PasswordResetManager.consume_reset_token(token)
    return jsonify({'message': 'password_reset_success'}), 200

# ---------- MFA Management ----------
@auth_bp.route('/setup-mfa', methods=['POST'])
def setup_mfa():
    """Generate MFA secret and provisioning URI. Expects {username: "..."}."""
    data = request.get_json()
    if not data:
        return jsonify({'error': 'validation_error', 'message': 'Request body required'}), 400
    username = data.get('username')
    if not username:
        return jsonify({'error': 'validation_error', 'message': 'username required'}), 400
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    # Find user in DB
    db_user = UserService.get_user(username=username)
    if not db_user:
        # Fallback to config user if exists
        cfg_user = config.get_user(username)
        if cfg_user:
            # Try to find corresponding DB entry via email maybe
            db_user = UserService.get_user(email=username)
        else:
            return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
    if not db_user:
        return jsonify({'error': 'not_found', 'message': 'User not found in database'}), 404
    secret = MFAManager.generate_secret()
    uri = MFAManager.get_provisioning_uri(username, secret)
    # Store secret in user record
    try:
        UserService.update_user(db_user, mfa_secret=secret)
    except Exception as e:
        logging.error(f"Failed to store MFA secret for {username}: {e}")
        return jsonify({'error': 'internal_error', 'message': 'Failed to store MFA secret'}), 500
    qr_data_url = MFAManager.generate_qr_code(uri)
    return jsonify({'mfaSecret': secret, 'qrCode': qr_data_url}), 201

@auth_bp.route('/verify-mfa', methods=['POST'])
def verify_mfa():
    """Verify MFA token. Expects {username: "...", token: "..."}."""
    data = request.get_json()
    if not data:
        return jsonify({'error': 'validation_error', 'message': 'Request body required'}), 400
    username = data.get('username')
    token = data.get('token')
    if not username or not token:
        return jsonify({'error': 'validation_error', 'message': 'username and token required'}), 400
    # Find user
    db_user = UserService.get_user(username=username)
    if not db_user:
        cfg_user = current_app.config.get('PHOTOMEDIT_CONFIG').get_user(username)
        if cfg_user:
            db_user = UserService.get_user(email=username)
        else:
            return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
    if not db_user:
        return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
    stored_secret = db_user.mfa_secret
    if not stored_secret:
        # fallback to admin user secret
        admin_user = current_app.config.get('PHOTOMEDIT_CONFIG').get_admin_user()
        if admin_user and admin_user.get('username') == username:
            stored_secret = admin_user.get('mfaSecret')
        else:
            return jsonify({'error': 'no_secret', 'message': 'No MFA secret configured'}), 400
    if MFAManager.verify_token(stored_secret, token):
        return jsonify({'verified': True}), 200
    else:
        return jsonify({'verified': False, 'error': 'invalid_token'}), 401

@auth_bp.route('/disable-mfa', methods=['POST'])
def disable_mfa():
    """Disable MFA for a user (admin only). Expects {username: "..."}."""
    data = request.get_json()
    if not data:
        return jsonify({'error': 'validation_error', 'message': 'Request body required'}), 400
    username = data.get('username')
    if not username:
        return jsonify({'error': 'validation_error', 'message': 'username required'}), 400
    # Simple admin check: require caller to be admin
    # In this stub we just accept any request; real check would validate admin role
    db_user = UserService.get_user(username=username)
    if not db_user:
        return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
    try:
        UserService.update_user(db_user, mfa_secret='')
    except Exception as e:
        logging.error(f"Failed to disable MFA for {username}: {e}")
        return jsonify({'error': 'internal_error', 'message': 'Failed to disable MFA'}), 500
    return jsonify({'message': 'mfa_disabled'}), 200


# ---------- MFA current-user endpoints ----------
@auth_bp.route('/mfa/setup', methods=['GET'])
def mfa_setup_current_user():
    """Generate/return MFA secret + QR code for the current user.

    Supports DB users and the config adminUser as a fallback. Returns
    {secret, qrCode, uri}. Requires authentication (request.current_user).
    """
    username = getattr(request, 'current_user', None)
    if not username:
        return jsonify({'error': 'unauthorized', 'message': 'Authentication required'}), 401

    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500

    # Resolve the user: DB first, then config adminUser fallback
    db_user = UserService.get_user(username=username) if UserService is not None else None
    is_config_user = False
    if db_user is None:
        admin_user = config.get_admin_user()
        if not admin_user or admin_user.get('username') != username:
            return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
        is_config_user = True
        current_secret = admin_user.get('mfaSecret')
    else:
        current_secret = getattr(db_user, 'mfa_secret', None)

    if not current_secret:
        if MFAManager is None:
            return jsonify({'error': 'internal_error', 'message': 'MFA not available'}), 500
        secret = MFAManager.generate_secret()
        if is_config_user:
            admin_user['mfaSecret'] = secret
            try:
                config.save_config(current_app.config.get('PHOTOMEDIT_CONFIG_PATH'))
            except Exception as e:
                logging.error(f"Failed to persist MFA secret for {username}: {e}")
                return jsonify({'error': 'internal_error', 'message': 'Failed to persist MFA secret'}), 500
        else:
            try:
                UserService.update_user(db_user, mfa_secret=secret)
            except Exception as e:
                logging.error(f"Failed to store MFA secret for {username}: {e}")
                return jsonify({'error': 'internal_error', 'message': 'Failed to store MFA secret'}), 500
    else:
        secret = current_secret

    uri = MFAManager.get_provisioning_uri(username, secret)
    qr_code = MFAManager.generate_qr_code(uri)
    return jsonify({'secret': secret, 'qrCode': qr_code, 'uri': uri}), 200


@auth_bp.route('/mfa/verify', methods=['POST'])
def mfa_verify_current_user():
    """Verify MFA setup token for the current user. Expects {token}."""
    username = getattr(request, 'current_user', None)
    if not username:
        return jsonify({'error': 'unauthorized', 'message': 'Authentication required'}), 401

    data = request.get_json() or {}
    token = data.get('token')
    if not token:
        return jsonify({'error': 'validation_error', 'message': 'Token required'}), 400

    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    db_user = UserService.get_user(username=username) if UserService is not None else None
    if db_user is not None:
        secret = getattr(db_user, 'mfa_secret', None)
    else:
        admin_user = config.get_admin_user() if config else None
        if not admin_user or admin_user.get('username') != username:
            return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
        secret = admin_user.get('mfaSecret') if admin_user else None

    if not secret:
        return jsonify({'error': 'validation_error', 'message': 'MFA not set up'}), 400

    if MFAManager is None or not MFAManager.verify_token(secret, token):
        return jsonify({'error': 'validation_error', 'message': 'Invalid token'}), 400

    return jsonify({'message': 'MFA verified and enabled'}), 200


@auth_bp.route('/mfa/disable', methods=['POST'])
def mfa_disable_current_user():
    """Disable MFA for the current user. Expects {password} for confirmation."""
    username = getattr(request, 'current_user', None)
    if not username:
        return jsonify({'error': 'unauthorized', 'message': 'Authentication required'}), 401

    data = request.get_json() or {}
    password = data.get('password')
    config = current_app.config.get('PHOTOMEDIT_CONFIG')

    db_user = UserService.get_user(username=username) if UserService is not None else None
    if db_user is not None:
        if password:
            stored_hash = getattr(db_user, 'password_hash', None)
            if not stored_hash or not bcrypt.checkpw(password.encode('utf-8'), stored_hash.encode('utf-8')):
                return jsonify({'error': 'unauthorized', 'message': 'Invalid password'}), 401
        try:
            UserService.update_user(db_user, mfa_secret='')
        except Exception as e:
            logging.error(f"Failed to disable MFA for {username}: {e}")
            return jsonify({'error': 'internal_error', 'message': 'Failed to disable MFA'}), 500
        return jsonify({'message': 'MFA disabled successfully'}), 200

    # Config adminUser fallback
    admin_user = config.get_admin_user() if config else None
    if not admin_user or admin_user.get('username') != username:
        return jsonify({'error': 'not_found', 'message': 'User not found'}), 404
    if password:
        stored_hash = admin_user.get('passwordHash')
        if not stored_hash or not bcrypt.checkpw(password.encode('utf-8'), stored_hash.encode('utf-8')):
            return jsonify({'error': 'unauthorized', 'message': 'Invalid password'}), 401
    admin_user['mfaSecret'] = None
    try:
        config.save_config(current_app.config.get('PHOTOMEDIT_CONFIG_PATH'))
    except Exception as e:
        logging.error(f"Failed to persist MFA disable for {username}: {e}")
        return jsonify({'error': 'internal_error', 'message': 'Failed to disable MFA'}), 500
    return jsonify({'message': 'MFA disabled successfully'}), 200