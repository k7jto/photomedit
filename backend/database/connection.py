"""Database connection - optional DB feature."""
try:
    from backend.database.models import Base, get_engine
    SQLALCHEMY_AVAILABLE = True
except ImportError:
    SQLALCHEMY_AVAILABLE = False

logger = None
def _get_logger():
    global logger
    if logger is None:
        import logging
        logger = logging.getLogger(__name__)
    return logger

def init_db():
    """Initialize database tables - optional."""
    if not SQLALCHEMY_AVAILABLE:
        _get_logger().warning("SQLAlchemy not available; database not initialized")
        return
    try:
        engine = get_engine()
        if engine:
            Base.metadata.create_all(bind=engine)
            _get_logger().info("Database tables initialized")
    except Exception as e:
        _get_logger().error(f"Failed to initialize database: {e}")
        raise

def get_db_session():
    """Get a database session - optional."""
    if not SQLALCHEMY_AVAILABLE:
        return None
    return get_session_local()
