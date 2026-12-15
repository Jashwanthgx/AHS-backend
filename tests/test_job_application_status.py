import os
import tempfile
import unittest
import asyncio
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test-only-secret-key-with-at-least-32-characters",
)

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.main as main
from app.database import Base, get_db
from app.models.schemas import Job


class JobApplicationEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.temp_directory = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self.cleanup)

        self.upload_dir = Path(self.temp_directory.name) / "uploads"
        self.upload_dir.mkdir()
        self.database_path = Path(self.temp_directory.name) / "jobs.db"

        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{self.database_path}",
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

        self.original_upload_dir = main.UPLOAD_DIR
        main.UPLOAD_DIR = str(self.upload_dir)
        self.addCleanup(setattr, main, "UPLOAD_DIR", self.original_upload_dir)

        self.original_evaluate_candidate = main.evaluate_candidate
        main.evaluate_candidate = lambda **kwargs: SimpleNamespace(
            score=90,
            reason="Test evaluation",
            matched_skills=["Python"],
            missing_skills=[],
            status="selected",
            flight_risk="low",
        )
        self.addCleanup(setattr, main, "evaluate_candidate", self.original_evaluate_candidate)

        transport = ASGITransport(app=main.app)
        self.client = AsyncClient(transport=transport, base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def cleanup(self):
        self.temp_directory.cleanup()

    async def add_job(self, job_id, status):
        async with self.session_factory() as session:
            session.add(
                Job(
                    id=job_id,
                    title=f"Job {job_id}",
                    description="Test job description",
                    status=status,
                )
            )
            await session.commit()

    async def application_count(self):
        async with self.session_factory() as session:
            from sqlalchemy import select
            from app.models.schemas import Application

            result = await session.execute(select(Application))
            return len(result.scalars().all())

    async def post_application(self, job_id, filename="resume.pdf", content=b"%PDF-1.4\n%%EOF", content_type="application/pdf"):
        return await self.client.post(
            "/api/v1/apply",
            data={
                "job_id": str(job_id),
                "full_name": "Test Applicant",
                "email": "test@example.com",
                "github_url": "https://github.com/test",
                "custom_answers": "{}",
            },
            files={"resume": (filename, content, content_type)},
        )

    async def test_active_job_is_accepted(self):
        await self.add_job(1, "ACTIVE")

        response = await self.post_application(1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(await self.application_count(), 1)
        self.assertEqual(len(list(self.upload_dir.iterdir())), 1)

    async def test_paused_job_returns_409_and_saves_no_file(self):
        await self.add_job(2, "Paused")

        response = await self.post_application(2)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "Applications are paused for this job.")
        self.assertEqual(await self.application_count(), 0)
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    async def test_status_written_in_different_cases_behaves_the_same(self):
        for job_id, status in ((3, "paused"), (4, "PAUSED"), (5, "PaUsEd")):
            await self.add_job(job_id, status)
            response = await self.post_application(job_id)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"], "Applications are paused for this job.")

        self.assertEqual(await self.application_count(), 0)
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    async def test_non_pdf_upload_is_rejected_without_saving_file(self):
        await self.add_job(10, "Active")

        response = await self.post_application(
            10,
            filename="resume.pdf",
            content=b"not a pdf",
            content_type="text/plain",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "Only PDF resume files are allowed.")
        self.assertEqual(await self.application_count(), 0)
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    async def test_oversized_upload_is_rejected_without_saving_file(self):
        await self.add_job(11, "Active")

        response = await self.post_application(
            11,
            content=b"x" * (main.MAX_RESUME_SIZE + 1),
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["detail"], "Resume file must be 5 MB or smaller.")
        self.assertEqual(await self.application_count(), 0)
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    async def test_unknown_job_is_rejected_without_saving_file(self):
        response = await self.post_application(999)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Job not found")
        self.assertEqual(await self.application_count(), 0)
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    async def test_filename_containing_parent_directory_is_rejected(self):
        await self.add_job(12, "Active")

        response = await self.post_application(12, filename="../resume.pdf")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "Invalid resume filename.")
        self.assertEqual(await self.application_count(), 0)
        self.assertEqual(list(self.upload_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
