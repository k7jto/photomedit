"""Logging service - optional DB feature."""
try:
    from backend.database.models import LogEntry, get_session_local
    from datetime import datetime
    import json
    SQLALCHEMY_AVAILABLE = True
except ImportError:
    SQLALCHEMY_AVAILABLE = False
    LogEntry = None
    get_session_local = None

logger = None
def _get_logger():
    global logger
    if logger is None:
        import logging
        logger = logging.getLogger(__name__)
    return logger

class LogService:
    @staticmethod
    def log(level, message, logger_name=None, user=None, ip_address=None, details=None):
        if not SQLALCHEMY_AVAILABLE:
            _get_logger().warning("SQLAlchemy not available; database logging not possible")
            return
        db = get_session_local()
        try:
            log_entry = LogEntry(
                level=level.upper(),
                logger=logger_name,
                message=message,
                user=user,
                ip_address=ip_address,
                details=json.dumps(details) if details else None
            )
            db.add(log_entry)
            db.commit()
        except Exception as e:
            _get_logger().error(f"Failed to write log entry to database: {e}")
            db.rollback()
        finally:
            db.close()

    @staticmethod
    def get_logs(limit=100, level=None, user=None):
        if not SQLALCHEMY_AVAILABLE:
            _get_logger().warning("SQLAlchemy not available; cannot query logs")
            return []
        db = get_session_local()
        try:
            query = db.query(LogEntry)
            if level:
                query = query.filter(LogEntry.level == level.upper())
            if user:
                query = query.filter(LogEntry.user == user)
            return query.order_by(LogEntry.timestamp.desc()).limit(limit).all()
        except Exception as e:
            _get_logger().error(f"Error getting logs: {e}")
            return []
        finally:
            db.close()
