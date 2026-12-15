import unittest
import os

os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test-only-secret-key-with-at-least-32-characters",
)

import jwt

from app.auth import create_access_token, decode_access_token, hash_password, verify_password
from app.config import Settings


class PasswordAndJwtHelpersTests(unittest.TestCase):
    def test_password_hash_verifies_and_does_not_store_plaintext(self):
        password = "test-password-123"

        password_hash = hash_password(password)

        self.assertNotEqual(password_hash, password)
        self.assertTrue(verify_password(password, password_hash))
        self.assertFalse(verify_password("wrong-password", password_hash))
        self.assertFalse(verify_password(password, "not-a-bcrypt-hash"))

    def test_access_token_round_trip(self):
        token = create_access_token(subject="42", email="recruiter@example.com")

        payload = decode_access_token(token)

        self.assertEqual(payload["sub"], "42")
        self.assertEqual(payload["email"], "recruiter@example.com")
        self.assertIn("exp", payload)
        self.assertIn("iat", payload)

    def test_access_token_rejects_tampering(self):
        token = create_access_token(subject="42", email="recruiter@example.com")
        parts = token.split(".")
        tampered_signature = ("A" if parts[-1][0] != "A" else "B") + parts[-1][1:]
        tampered = ".".join(parts[:-1] + [tampered_signature])

        with self.assertRaises(jwt.PyJWTError):
            decode_access_token(tampered)

    def test_expired_access_token_is_rejected(self):
        token = create_access_token(
            subject="42",
            email="recruiter@example.com",
            expires_minutes=-1,
        )

        with self.assertRaises(jwt.ExpiredSignatureError):
            decode_access_token(token)

    def test_jwt_secret_validation_rejects_short_and_placeholder_values(self):
        required_values = {
            "PROJECT_NAME": "Test",
            "DATABASE_URL": "sqlite+aiosqlite:///./test.db",
            "OPENAI_API_KEY": "test",
            "GITHUB_TOKEN": "test",
        }

        for secret in ("", "short", "change-me"):
            with self.subTest(secret=secret):
                with self.assertRaises(ValueError):
                    Settings(JWT_SECRET_KEY=secret, **required_values)
