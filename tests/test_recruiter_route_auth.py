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
from app.models.schemas import Application, Interview, Job, User


class RecruiterRouteAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.temp_directory = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self.temp_directory.cleanup)

        database_path = Path(self.temp_directory.name) / "recruiter.db"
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

        async with self.session_factory() as session:
            user = User(
                email="recruiter@example.com",
                password_hash=hash_password("correct-password"),
                is_active=True,
            )
            job = Job(
                id=1,
                title="Backend Engineer",
                description="Build APIs",
                status="Active",
            )
            application = Application(
                id=1,
                job_id=1,
                full_name="Test Candidate",
                email="candidate@example.com",
                resume_path="/private/uploads/resume.pdf",
                ai_score=80,
                status="Applied",
            )
            interview = Interview(
                id=1,
                candidate_id="cand-1",
                candidate_name="Test Candidate",
                job_title="Backend Engineer",
                round="Technical",
                date="2026-12-20",
                time="10:00",
                status="Scheduled",
            )
            session.add_all([user, job, application, interview])
            await session.commit()

        self.token = create_access_token(
            subject="1",
            email="recruiter@example.com",
        )
        self.headers = {"Authorization": f"Bearer {self.token}"}
        transport = ASGITransport(app=main.app)
        self.client = AsyncClient(transport=transport, base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def test_every_recruiter_route_returns_401_without_token(self):
        requests = [
            ("POST", "/jobs", {"title": "New Job", "description": "Description"}),
            ("PUT", "/jobs/1", {"title": "Updated Job"}),
            ("PATCH", "/jobs/1/status", {"status": "Paused"}),
            ("DELETE", "/jobs/1", None),
            ("GET", "/jobs/1/applicants", None),
            ("GET", "/candidates", None),
            ("GET", "/candidates/cand-1", None),
            ("PATCH", "/candidates/cand-1/status", {"status": "Selected"}),
            ("PATCH", "/candidates/cand-1/notes", {"notes": "Reviewed"}),
            ("GET", "/interviews", None),
            ("POST", "/interviews", {
                "candidateName": "Candidate",
                "round": "Phone",
                "date": "2026-12-21",
                "time": "11:00",
            }),
            ("PUT", "/interviews/1", {"notes": "Updated"}),
            ("PATCH", "/interviews/1/status", {"status": "Completed"}),
            ("DELETE", "/interviews/1", None),
        ]

        for method, path, payload in requests:
            with self.subTest(method=method, path=path):
                response = await self.client.request(method, path, json=payload)
                self.assertEqual(response.status_code, 401)

    async def test_every_recruiter_route_works_with_valid_token(self):
        requests = [
            ("POST", "/jobs", {"title": "New Job", "description": "Description"}, 200),
            ("GET", "/jobs/1/applicants", None, 200),
            ("GET", "/candidates", None, 200),
            ("GET", "/candidates/cand-1", None, 200),
            ("PATCH", "/candidates/cand-1/status", {"status": "Selected"}, 200),
            ("PATCH", "/candidates/cand-1/notes", {"notes": "Reviewed"}, 200),
            ("GET", "/interviews", None, 200),
            ("POST", "/interviews", {
                "candidateName": "Candidate",
                "round": "Phone",
                "date": "2026-12-21",
                "time": "11:00",
            }, 200),
            ("PUT", "/interviews/1", {"notes": "Updated"}, 200),
            ("PATCH", "/interviews/1/status", {"status": "Completed"}, 200),
            ("DELETE", "/interviews/1", None, 200),
            ("PUT", "/jobs/1", {"title": "Updated Job"}, 200),
            ("PATCH", "/jobs/1/status", {"status": "Paused"}, 200),
        ]

        for method, path, payload, expected in requests:
            with self.subTest(method=method, path=path):
                response = await self.client.request(
                    method,
                    path,
                    json=payload,
                    headers=self.headers,
                )
                self.assertEqual(response.status_code, expected)

        delete_job = await self.client.delete("/jobs/1", headers=self.headers)
        self.assertEqual(delete_job.status_code, 200)

    async def test_public_jobs_and_login_stay_public(self):
        jobs = await self.client.get("/jobs")
        self.assertEqual(jobs.status_code, 200)

        job = await self.client.get("/jobs/1")
        self.assertEqual(job.status_code, 200)

        login = await self.client.post(
            "/auth/login",
            data={
                "username": "recruiter@example.com",
                "password": "correct-password",
            },
        )
        self.assertEqual(login.status_code, 200)

    async def test_resume_path_is_hidden_from_candidate_response(self):
        response = await self.client.get(
            "/candidates/cand-1",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("resumeUrl", response.json())
        self.assertNotIn("/private/uploads/resume.pdf", response.text)
