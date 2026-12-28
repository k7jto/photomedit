"""User service - optional DB feature."""
try:
    from sqlalchemy.exc import IntegrityError
    from backend.database.models import User, get_session_local
    from datetime import datetime
    SQLALCHEMY_AVAILABLE = True
except ImportError:
    SQLALCHEMY_AVAILABLE = False
    User = None
    get_session_local = None

logger = None
def _get_logger():
    global logger
    if logger is None:
        import logging
        logger = logging.getLogger(__name__)
    return logger

if SQLALCHEMY_AVAILABLE:
    def get_db():
        return get_session_local()()

    class UserService:
        @staticmethod
        def get_user(username=None, email=None):
            db = get_db()
            try:
                if username:
                    return db.query(User).filter(User.username == username).first()
                elif email:
                    return db.query(User).filter(User.email == email).first()
                return None
            except Exception as e:
                _get_logger().error(f"Error getting user: {e}")
                return None
            finally:
                db.close()

        @staticmethod
        def list_users():
            db = get_db()
            try:
                return db.query(User).order_by(User.username).all()
            except Exception as e:
                _get_logger().error(f"Error listing users: {e}")
                return []
            finally:
                db.close()

        @staticmethod
        def create_user(username, email, password_hash, role='user', mfa_secret=None):
            db = get_db()
            try:
                user = User(username=username, email=email, password_hash=password_hash, role=role, mfa_secret=mfa_secret)
                db.add(user)
                db.commit()
                db.refresh(user)
                _get_logger().info(f"Created user: {username}")
                return user
            except IntegrityError:
                db.rollback()
                _get_logger().warning(f"User {username} or email {email} already exists")
                return None
            except Exception as e:
                db.rollback()
                _get_logger().error(f"Error creating user {username}: {e}")
                return None
            finally:
                db.close()

        @staticmethod
        def update_user(user, email=None, password_hash=None, role=None, mfa_secret=None):
            db = get_db()
            try:
                db_user = db.query(User).filter(User.id == user.id).first()
                if not db_user:
                    return None
                if email is not None:
                    db_user.email = email
                if password_hash is not None:
                    db_user.password_hash = password_hash
                if role is not None:
                    db_user.role = role
                if mfa_secret is not None:
                    db_user.mfa_secret = mfa_secret if mfa_secret != '' else None
                db.commit()
                db.refresh(db_user)
                _get_logger().info(f"Updated user: {db_user.username}")
                return db_user
            except Exception as e:
                db.rollback()
                _get_logger().error(f"Error updating user {user.username}: {e}")
                return None
            finally:
                db.close()

        @staticmethod
        def delete_user(user):
            db = get_db()
            try:
                username = user.username
                db_user = db.query(User).filter(User.id == user.id).first()
                if db_user:
                    db.delete(db_user)
                    db.commit()
                    _get_logger().info(f"Deleted user: {username}")
                    return True
                return False
            except Exception as e:
                db.rollback()
                _get_logger().error(f"Error deleting user {user.username}: {e}")
                return False
            finally:
                db.close()

        @staticmethod
        def update_last_login(username):
            db = get_db()
            try:
                user = db.query(User).filter(User.username == username).first()
                if user:
                    user.last_login = datetime.utcnow()
                    db.commit()
                    return True
                return False
            except Exception as e:
                db.rollback()
                _get_logger().error(f"Error updating last login for {username}: {e}")
                return False
            finally:
                db.close()
else:
    class UserService:
        @staticmethod
        def get_user(username=None, email=None):
            return None

        @staticmethod
        def list_users():
            return []

        @staticmethod
        def create_user(username, email, password_hash, role='user', mfa_secret=None):
            return None

        @staticmethod
        def update_user(user, email=None, password_hash=None, role=None, mfa_secret=None):
            return None

        @staticmethod
        def delete_user(user):
            return False

        @staticmethod
        def update_last_login(username):
            return False
