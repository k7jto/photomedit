"""Configuration loader for PhotoMedit."""
import yaml
import os
from typing import Dict, Any, Optional
from pathlib import Path

class Config:
    """Application configuration."""

    def __init__(self, config_path: Optional[str] = None):
        """Load configuration from YAML file."""
        if config_path is None:
            config_path = os.getenv("PHOTOMEDIT_CONFIG", "config.yaml")

        with open(config_path, 'r') as f:
            raw_config = yaml.safe_load(f)

        # Store raw config for backwards compatibility
        self.raw = raw_config

        # Server settings
        server = raw_config.get('server', {})
        self.port = server.get('port', 4750)
        self.host = server.get('host', '0.0.0.0')
        self.jwt_secret = server.get('jwtSecret', 'change-me-in-production')
        # Allow default JWT secret for dev (config or env)
        self.allow_default_jwt_secret_for_dev = bool(server.get('allowDefaultJwtSecretForDev', False)) or os.getenv('PHOTOMEDIT_ALLOW_DEFAULT_JWT_SECRET') == '1'
        self.cors_origins = server.get('corsOrigins',
                                      ["http://localhost:3000",
                                       "http://localhost:5173",
                                       "http://localhost:4750"])
        self.session_cookie_secure = server.get('session_cookie_secure', False)
        self.session_cookie_samesite = server.get('session_cookie_samesite', 'Lax')
        self.max_upload_size = server.get('maxUploadSize', 500 * 1024 * 1024)  # 500 MiB default

        # Auth settings
        auth = raw_config.get('auth', {})
        self.auth_enabled = auth.get('enabled', True)
        # Backward-compatible: legacy users list and/or single adminUser (nested fork)
        self.users = auth.get('users', [])
        self.admin_user = auth.get('adminUser')

        # Libraries
        self.libraries = raw_config.get('libraries', [])

        # Resolve host paths to container mount points (Synology/NAS Docker mappings)
        self._resolve_library_paths()

        # Upload/download limits and roots (nested fork compatibility)
        self.upload_root = raw_config.get('uploadRoot', '/data/uploads')
        limits = raw_config.get('limits', {})
        upload_limits = limits.get('upload', {})
        download_limits = limits.get('download', {})
        self.max_upload_files = upload_limits.get('maxFiles', 500)
        self.max_upload_bytes_per_file = upload_limits.get('maxBytesPerFile', self.max_upload_size)
        self.max_upload_bytes_total = upload_limits.get('maxBytesTotal', 10 * 1024 * 1024 * 1024)
        self.max_download_files = download_limits.get('maxFiles', 10000)
        self.max_download_bytes = download_limits.get('maxBytes', 20 * 1024 * 1024 * 1024)

        # DAM publishing (nested fork compatibility)
        dam = raw_config.get('dam', {})
        self.dam_enabled = dam.get('enabled', False)
        self.dam_name = dam.get('name', 'DAM')
        self.dam_url = dam.get('url', '')
        self.dam_folder_path = dam.get('folderPath', '')

        # Database (nested fork compatibility; optional)
        db = raw_config.get('database', {})
        self.database = db
        self.db_host = db.get('host') or os.getenv('DB_HOST')
        self.db_port = db.get('port') or os.getenv('DB_PORT')
        self.db_name = db.get('name') or os.getenv('DB_NAME')
        self.db_user = db.get('user') or os.getenv('DB_USER')
        self.db_password = db.get('password') or os.getenv('DB_PASSWORD')

        # Thumbnail cache
        self.thumbnail_cache_root = raw_config.get('thumbnailCacheRoot', '/data/thumbnails')
        # Safe creation of thumbnail cache dir
        try:
            os.makedirs(self.thumbnail_cache_root, exist_ok=True)
        except Exception:
            pass  # ignore if not possible; tests may run without this dir

        # Geocoding
        geocoding = raw_config.get('geocoding', {})
        self.geocoding_provider = geocoding.get('provider', 'nominatim')
        self.geocoding_enabled = geocoding.get('enabled', True)
        self.geocoding_user_agent = geocoding.get('userAgent', 'PhotoMedit/1.0')
        self.geocoding_rate_limit = geocoding.get('rateLimit', 1.0)

        # Logging
        logging = raw_config.get('logging', {})
        self.log_level = logging.get('level', 'INFO')

        # Validate required fields
        if not self.libraries:
            raise ValueError("At least one library must be configured")
        for lib in self.libraries:
            if not lib.get('id') or not lib.get('rootPath'):
                raise ValueError("Each library must have 'id' and 'rootPath'")

    def get_user(self, username: str) -> Optional[Dict[str, Any]]:
        """Retrieve user config by username (legacy users list)."""
        for user in self.users:
            if user.get('username') == username:
                return user
        return None

    def get_admin_user(self) -> Optional[Dict[str, Any]]:
        """Retrieve admin user (nested fork config compatibility)."""
        if self.admin_user and self.admin_user.get('username'):
            return self.admin_user
        # Backward compat: treat a configured admin in users list as adminUser
        for user in self.users:
            if user.get('isAdmin') or user.get('role') == 'admin' or user.get('username') == 'admin':
                admin = dict(user)
                admin.setdefault('isAdmin', True)
                return admin
        return None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        """Retrieve user config by email (config-backed users only)."""
        for user in self.users:
            if user.get('email') == email:
                return user
        admin = self.get_admin_user()
        if admin and admin.get('email') == email:
            return admin
        return None

    def get_library(self, library_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve library config by ID."""
        for lib in self.libraries:
            if lib.get('id') == library_id:
                return lib
        return None

    def _resolve_library_paths(self):
        """
        Resolve library paths from host paths to container mount points.

        Allows the config to use host paths (e.g. /volume1/Memories on a
        Synology) which are automatically mapped to container mount points
        (e.g. /data/pictures) matching typical Docker volume mounts.
        """
        import logging
        logger = logging.getLogger(__name__)

        # Common path mappings: host_path -> container_path
        path_mappings = {
            '/volume1/Memories': '/data/pictures',
            '/volume1/photos': '/data/pictures',
            '/volume1/pictures': '/data/pictures',
        }

        for library in self.libraries:
            root_path = library.get('rootPath', '')
            if not root_path:
                continue

            original_path = root_path

            for host_path, container_path in path_mappings.items():
                if root_path == host_path or root_path.startswith(host_path + '/'):
                    if root_path == host_path:
                        library['rootPath'] = container_path
                    else:
                        # Handle subdirectories: /volume1/Memories/subdir -> /data/pictures/subdir
                        relative = root_path[len(host_path):]
                        library['rootPath'] = container_path + relative

                    logger.info(
                        f"Path resolution: '{original_path}' -> '{library['rootPath']}' "
                        f"(host path resolved to container mount point)"
                    )
                    break

    def save_config(self, config_path: Optional[str] = None):
        """Save configuration back to YAML file."""
        if config_path is None:
            config_path = os.getenv("PHOTOMEDIT_CONFIG", "config.yaml")

        config_dict = {
            'server': {
                'port': self.port,
                'host': self.host,
                'jwtSecret': self.jwt_secret,
                'allowDefaultJwtSecretForDev': self.allow_default_jwt_secret_for_dev,
                'corsOrigins': self.cors_origins,
                'session_cookie_secure': self.session_cookie_secure,
                'session_cookie_samesite': self.session_cookie_samesite,
                'maxUploadSize': self.max_upload_size,
            },
            'auth': {
                'enabled': self.auth_enabled,
                'users': self.users,
                'adminUser': self.admin_user,
            },
            'libraries': self.libraries,
            'thumbnailCacheRoot': self.thumbnail_cache_root,
            'uploadRoot': self.upload_root,
            'limits': {
                'upload': {
                    'maxFiles': self.max_upload_files,
                    'maxBytesPerFile': self.max_upload_bytes_per_file,
                    'maxBytesTotal': self.max_upload_bytes_total,
                },
                'download': {
                    'maxFiles': self.max_download_files,
                    'maxBytes': self.max_download_bytes,
                },
            },
            'geocoding': {
                'provider': self.geocoding_provider,
                'enabled': self.geocoding_enabled,
                'userAgent': self.geocoding_user_agent,
                'rateLimit': self.geocoding_rate_limit,
            },
            'logging': {
                'level': self.log_level,
            },
            'dam': {
                'enabled': self.dam_enabled,
                'name': self.dam_name,
                'url': self.dam_url,
                'folderPath': self.dam_folder_path,
            },
        }

        with open(config_path, 'w') as f:
            yaml.dump(config_dict, f, default_flow_style=False, sort_keys=False)