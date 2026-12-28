"""MFA utilities - optional feature."""
try:
    import pyotp
    import qrcode
    import io
    import base64
    PYOTP_AVAILABLE = True
except ImportError:
    PYOTP_AVAILABLE = False

if PYOTP_AVAILABLE:
    class MFAManager:
        @staticmethod
        def generate_secret():
            return pyotp.random_base32()

        @staticmethod
        def get_provisioning_uri(username, secret, issuer="PhotoMedit"):
            totp = pyotp.TOTP(secret)
            return totp.provisioning_uri(name=username, issuer_name=issuer)

        @staticmethod
        def generate_qr_code(uri):
            qr = qrcode.QRCode(version=1, box_size=10, border=5)
            qr.add_data(uri)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buffer = io.BytesIO()
            img.save(buffer, format="PNG")
            buffer.seek(0)
            img_base64 = base64.b64encode(buffer.read()).decode()
            return f"data:image/png;base64,{img_base64}"

        @staticmethod
        def verify_token(secret, token):
            if not secret or not token:
                return False
            try:
                totp = pyotp.TOTP(secret)
                return totp.verify(token, valid_window=1)
            except Exception:
                return False
else:
    class MFAManager:
        @staticmethod
        def generate_secret():
            return "mfa-not-available-no-pyotp"

        @staticmethod
        def get_provisioning_uri(username, secret, issuer="PhotoMedit"):
            return "mfa-not-available-no-pyotp"

        @staticmethod
        def generate_qr_code(uri):
            return ""

        @staticmethod
        def verify_token(secret, token):
            return False
