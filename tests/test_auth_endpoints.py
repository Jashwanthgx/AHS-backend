import os
import tempfile
import unittest
import asyncio
from pathlib import Path

os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test-only-secret-key-with-at-least-32-characters",
)

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.main as main
from app.auth import create_access_token, hash_password
from app.database import Base, get_db
from app.models.schemas import User


class AuthEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        main.login_failures.clear()
        self.temp_directory = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self.temp_directory.cleanup)

        database_path = Path(self.temp_directory.name) / "auth.db"
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{database_path}",
            future=True,
        )
        self.addAsyncCleanup(self.engine.dispose)

        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

        async def override_get_db():
            async with self.session_factory() as session:
                yield session

        main.app.dependency_overrides[get_db] = override_get_db
        self.addAsyncCleanup(main.app.dependency_overrides.clear)

        await self.add_user(
            email="recruiter@example.com",
            password="correct-password",
            is_active=True,
        )
        await self.add_user(
            email="inactive@example.com",
            password="correct-password",
            is_active=False,
        )

        transport = ASGITransport(app=main.app)
        self.client = AsyncClient(transport=transport, base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def add_user(self, email, password, is_active):
        async with self.session_factory() as session:
            session.add(
                User(
                    email=email,
                    password_hash=hash_password(password),
                    is_active=is_active,
                )
            )
            await session.commit()

    async def login(self, email, password):
        return await self.client.post(
            "/auth/login",
            data={"username": email, "password": password},
        )

    async def test_successful_login_returns_token(self):
        response = await self.login("recruiter@example.com", "correct-password")

        self.assertEqual(response.status_code, 200)
        self.assertIn("access_token", response.json())
        self.assertEqual(response.json()["token_type"], "bearer")

    async def test_wrong_password_has_generic_error(self):
        response = await self.login("recruiter@example.com", "wrong-password")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Invalid email or password")

    async def test_unknown_user_has_same_error_as_wrong_password(self):
        response = await self.login("unknown@example.com", "wrong-password")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Invalid email or password")

    async def test_inactive_user_is_rejected(self):
        response = await self.login("inactive@example.com", "correct-password")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "Account is inactive")

    async def test_rate_limit_hits_429_and_success_resets_counter(self):
        for _ in range(5):
            response = await self.login("recruiter@example.com", "wrong-password")
            self.assertEqual(response.status_code, 401)

        limited = await self.login("recruiter@example.com", "correct-password")
        self.assertEqual(limited.status_code, 429)
        self.assertIn("Retry-After", limited.headers)

        main.login_failures.clear()
        for _ in range(3):
            await self.login("recruiter@example.com", "wrong-password")

        success = await self.login("recruiter@example.com", "correct-password")
        self.assertEqual(success.status_code, 200)

        again = await self.login("recruiter@example.com", "wrong-password")
        self.assertEqual(again.status_code, 401)

    async def test_auth_me_valid_token(self):
        login_response = await self.login("recruiter@example.com", "correct-password")
        token = login_response.json()["access_token"]

        response = await self.client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["email"], "recruiter@example.com")

    async def test_auth_me_missing_token(self):
        response = await self.client.get("/auth/me")
        self.assertEqual(response.status_code, 401)

    async def test_auth_me_malformed_token(self):
        response = await self.client.get(
            "/auth/me",
            headers={"Authorization": "Bearer not-a-jwt"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_auth_me_expired_token(self):
        token = create_access_token(
            subject="1",
            email="recruiter@example.com",
            expires_minutes=-1,
        )
        response = await self.client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_auth_me_tampered_token(self):
        token = create_access_token(
            subject="1",
            email="recruiter@example.com",
        )
        parts = token.split(".")
        tampered_signature = ("A" if parts[-1][0] != "A" else "B") + parts[-1][1:]
        tampered = ".".join(parts[:-1] + [tampered_signature])

        response = await self.client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {tampered}"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_cors_rejects_unknown_origin(self):
        response = await self.client.options(
            "/auth/login",
            headers={
                "Origin": "https://unknown.example",
                "Access-Control-Request-Method": "POST",
            },
        )

        self.assertNotIn("access-control-allow-origin", response.headers)

    async def test_rate_limiter_cleanup_removes_expired_entries_for_all_keys(self):
        now = main.time.monotonic()
        main.login_failures["expired-one@example.com|127.0.0.1"] = [
            now - main.LOGIN_FAILURE_WINDOW_SECONDS - 1
        ]
        main.login_failures["expired-two@example.com|127.0.0.1"] = [
            now - main.LOGIN_FAILURE_WINDOW_SECONDS - 2
        ]
        main.login_failures["active@example.com|127.0.0.1"] = [now]

        main.cleanup_expired_login_failures(now)

        self.assertNotIn("expired-one@example.com|127.0.0.1", main.login_failures)
        self.assertNotIn("expired-two@example.com|127.0.0.1", main.login_failures)
        self.assertIn("active@example.com|127.0.0.1", main.login_failures)
