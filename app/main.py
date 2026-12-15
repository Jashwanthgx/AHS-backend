import os
import uuid
import time
from collections import defaultdict
from fastapi import FastAPI, UploadFile, File, Form, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import engine, Base, get_db
from app.models.schemas import Application, Job, Interview, User
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional, Any
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.security import OAuth2PasswordRequestForm
from app.auth import create_access_token, get_current_user, verify_password
from app.config import settings

# Directly import Member 3's drop-in evaluation module
from app.services.ai_engine import evaluate_candidate

app = FastAPI(title="Automated Hiring System API Pipeline")

LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
login_failures = defaultdict(list)

def login_failure_key(email: str, request: Request) -> str:
    client_ip = request.client.host if request.client else "unknown"
    return f"{email.strip().lower()}|{client_ip}"

def cleanup_expired_login_failures(now: float) -> None:
    for failure_key, timestamps in list(login_failures.items()):
        recent = [
            timestamp
            for timestamp in timestamps
            if now - timestamp < LOGIN_FAILURE_WINDOW_SECONDS
        ]
        if recent:
            login_failures[failure_key] = recent
        else:
            login_failures.pop(failure_key, None)

def is_login_limited(key: str) -> tuple[bool, int]:
    now = time.monotonic()
    cleanup_expired_login_failures(now)
    recent_failures = [
        timestamp
        for timestamp in login_failures[key]
        if now - timestamp < LOGIN_FAILURE_WINDOW_SECONDS
    ]
    login_failures[key] = recent_failures
    if len(recent_failures) >= LOGIN_FAILURE_LIMIT:
        retry_after = max(
            1,
            int(LOGIN_FAILURE_WINDOW_SECONDS - (now - recent_failures[0])),
        )
        return True, retry_after
    return False, 0

def reset_login_failures(key: str) -> None:
    login_failures.pop(key, None)

def record_login_failure(key: str) -> int:
    now = time.monotonic()
    cleanup_expired_login_failures(now)
    login_failures[key].append(now)
    recent_failures = [
        timestamp
        for timestamp in login_failures[key]
        if now - timestamp < LOGIN_FAILURE_WINDOW_SECONDS
    ]
    login_failures[key] = recent_failures
    retry_after = max(
        1,
        int(LOGIN_FAILURE_WINDOW_SECONDS - (now - recent_failures[0])),
    )
    return retry_after

# Setup a local folder to store incoming resume PDFs temporarily
UPLOAD_DIR = "uploaded_resumes"
os.makedirs(UPLOAD_DIR, exist_ok=True)
MAX_RESUME_SIZE = 5 * 1024 * 1024
PDF_SIGNATURE = b"%PDF-"

def normalize_job_status(status: Optional[str]) -> str:
    normalized = (status or "").strip().lower()
    if normalized == "paused":
        return "Paused"
    if normalized == "active":
        return "Active"
    return (status or "Active").strip()

def validate_application_job_status(job: Job) -> None:
    if normalize_job_status(job.status) == "Paused":
        raise HTTPException(
            status_code=409,
            detail="Applications are paused for this job.",
        )

# Enable CORS so Member 1's React application can talk to your server securely
cors_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
cors_origins.extend(
    origin.strip()
    for origin in settings.ALLOWED_ORIGINS.split(",")
    if origin.strip()
)
cors_origins = list(dict.fromkeys(cors_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
)

@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        # Comment out or delete these lines so your data is saved long-term:
        # await conn.execute(text("DROP TABLE IF EXISTS applications CASCADE;"))
        # await conn.execute(text("DROP TABLE IF EXISTS jobs CASCADE;"))
        # await conn.execute(text("DROP TABLE IF EXISTS companies CASCADE;"))
        
        # Keep this line so it safely updates missing tables without deleting data:
        await conn.run_sync(Base.metadata.create_all)

        migrations = {
            "jobs": [
                ("department", "VARCHAR"),
                ("location", "VARCHAR"),
                ("job_type", "VARCHAR"),
                ("experience", "VARCHAR"),
                ("salary", "VARCHAR"),
                ("status", "VARCHAR"),
                ("posted_date", "VARCHAR"),
                ("applicant_count", "INTEGER"),
                ("deadline", "VARCHAR"),
                ("required_skills", "JSON"),
                ("nice_to_have", "JSON"),
                ("custom_questions", "JSON"),
            ],
            "applications": [
                ("matched_skills", "JSON"),
                ("missing_skills", "JSON"),
                ("status", "VARCHAR"),
                ("notes", "TEXT"),
                ("github_url", "VARCHAR"),
                ("custom_answers", "JSON"),
            ],
        }
        for table_name, columns in migrations.items():
            table_info = await conn.execute(text(f"PRAGMA table_info('{table_name}')"))
            existing_columns = {row[1] for row in table_info.fetchall()}
            for column_name, column_type in columns:
                if column_name not in existing_columns:
                    await conn.execute(
                        text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")
                    )
    print("[*] Database pipeline synchronized successfully!")

class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class CurrentUserResponse(BaseModel):
    id: int
    email: str
    is_active: bool

@app.post("/auth/login", response_model=LoginResponse)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    email = form_data.username.strip().lower()
    failure_key = login_failure_key(email, request)
    limited, retry_after = is_login_limited(failure_key)
    if limited:
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts",
            headers={"Retry-After": str(retry_after)},
        )

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None or not verify_password(form_data.password, user.password_hash):
        retry_after = record_login_failure(failure_key)
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        retry_after = record_login_failure(failure_key)
        raise HTTPException(
            status_code=403,
            detail="Account is inactive",
        )

    reset_login_failures(failure_key)
    return LoginResponse(
        access_token=create_access_token(
            subject=str(user.id),
            email=user.email,
        )
    )

@app.get("/auth/me", response_model=CurrentUserResponse)
async def auth_me(current_user: User = Depends(get_current_user)):
    return CurrentUserResponse(
        id=current_user.id,
        email=current_user.email,
        is_active=current_user.is_active,
    )

@app.post("/api/v1/apply")
async def process_new_application(
    job_id: int = Form(...),
    full_name: str = Form(...),
    email: str = Form(...),
    github_url: str = Form(""),
    custom_answers: str = Form(""),
    resume: UploadFile = File(...),
    db: AsyncSession = Depends(get_db)
):
    try:
        job_result = await db.execute(select(Job).where(Job.id == job_id))
        selected_job = job_result.scalar_one_or_none()
        if not selected_job:
            raise HTTPException(status_code=404, detail="Job not found")
        validate_application_job_status(selected_job)

        original_filename = resume.filename or ""
        if ".." in original_filename or "/" in original_filename or "\\" in original_filename:
            raise HTTPException(
                status_code=400,
                detail="Invalid resume filename.",
            )

        if resume.content_type != "application/pdf":
            raise HTTPException(status_code=400, detail="Only PDF resume files are allowed.")

        server_filename = f"{uuid.uuid4().hex}.pdf"
        file_location = os.path.abspath(os.path.join(UPLOAD_DIR, server_filename))
        size = 0
        exceeded_limit = False

        with open(file_location, "xb") as f:
            while True:
                chunk = await resume.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_RESUME_SIZE:
                    exceeded_limit = True
                    break
                f.write(chunk)

        if exceeded_limit:
            os.remove(file_location)
            raise HTTPException(
                status_code=413,
                detail="Resume file must be 5 MB or smaller.",
            )

        if size == 0:
            os.remove(file_location)
            raise HTTPException(status_code=400, detail="The uploaded resume is empty.")

        with open(file_location, "rb") as f:
            header = f.read(len(PDF_SIGNATURE))
            f.seek(0, os.SEEK_END)
            file_size = f.tell()
            f.seek(max(0, file_size - 1024), os.SEEK_SET)
            tail = f.read()

        if not header.startswith(PDF_SIGNATURE) or b"%%EOF" not in tail:
            os.remove(file_location)
            raise HTTPException(status_code=400, detail="The uploaded file is not a valid PDF.")

        # Pass the saved PDF path right into Member 3's AI evaluation script
        ai_result = evaluate_candidate(
            pdf_path=file_location, 
            github_url=github_url, 
            custom_answers=custom_answers,
            job_description=selected_job.description,
        )

        # Create a persistent database row utilizing your SQLAlchemy Application model
        new_application = Application(
            job_id=job_id,
            full_name=full_name,
            email=email,
            resume_path=file_location,
            ai_score=ai_result.score,
            ai_reasoning=ai_result.reason,
            matched_skills=ai_result.matched_skills,
            missing_skills=ai_result.missing_skills,
            github_url=github_url,
            custom_answers=custom_answers,
            status="Hold" if ai_result.status == "manual_review" else (
                "Selected" if ai_result.status == "selected" else "Rejected"
            ),
        )

        # Commit records permanently to your PostgreSQL database
        db.add(new_application)
        await db.commit()
        await db.refresh(new_application)

        # Return a clean JSON response back to Member 1's React UI
        return {
            "status": "success",
            "message": "Candidate application processed and graded successfully!",
            "id": new_application.id,
            "evaluation": {
                "score": ai_result.score,
                "status": ai_result.status,
                "reason": ai_result.reason,
                "matched_skills": ai_result.matched_skills,
                "missing_skills": ai_result.missing_skills,
                "flight_risk": ai_result.flight_risk
            }
        }

    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Pipeline integration error: {str(e)}")


def serialize_job(job: Job) -> dict:
    return {
        "id": job.id,
        "title": job.title,
        "department": job.department,
        "location": job.location,
        "type": job.job_type,
        "experience": job.experience,
        "salary": job.salary,
        "status": normalize_job_status(job.status),
        "description": job.description,
        "requiredSkills": job.required_skills or [],
        "niceToHave": job.nice_to_have or [],
        "postedDate": job.posted_date,
        "applicantCount": job.applicant_count or 0,
        "deadline": job.deadline,
    }


def serialize_candidate(application: Application) -> dict:
    status = application.status or "Applied"
    status_map = {
        "manual_review": "Hold",
        "borderline": "Borderline",
        "selected": "Selected",
        "rejected": "Rejected",
    }
    status = status_map.get(status.lower(), status)
    return {
        "id": f"cand-{application.id}",
        "name": application.full_name,
        "email": application.email,
        "jobId": application.job_id,
        "jobTitle": "Job",
        "status": status,
        "aiScore": application.ai_score or 0,
        "matchedSkills": application.matched_skills or [],
        "missingSkills": application.missing_skills or [],
        "aiReasoning": application.ai_reasoning,
        "appliedDate": application.created_at.strftime("%Y-%m-%d") if application.created_at else None,
        "notes": application.notes or "",
    }


def serialize_interview(interview: Interview) -> dict:
    return {
        "id": interview.id,
        "candidateId": interview.candidate_id,
        "candidateName": interview.candidate_name,
        "jobTitle": interview.job_title,
        "round": interview.round,
        "date": interview.date,
        "time": interview.time,
        "duration": interview.duration,
        "mode": interview.mode,
        "interviewers": interview.interviewers or [],
        "status": interview.status,
        "meetingLink": interview.meeting_link,
        "notes": interview.notes,
    }


@app.get("/jobs")
async def list_jobs(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Job).order_by(Job.id.desc()))
    return [serialize_job(job) for job in result.scalars().all()]


@app.get("/jobs/{job_id}")
async def get_job(job_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return serialize_job(job)


@app.post("/jobs")
async def create_job(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    job = Job(
        title=payload["title"],
        description=payload.get("description") or "",
        department=payload.get("department"),
        location=payload.get("location"),
        job_type=payload.get("type"),
        experience=payload.get("experience"),
        salary=payload.get("salary"),
        status=payload.get("status", "Active"),
        posted_date=payload.get("postedDate"),
        applicant_count=payload.get("applicantCount", 0),
        deadline=payload.get("deadline"),
        required_skills=payload.get("requiredSkills", []),
        nice_to_have=payload.get("niceToHave", []),
        custom_questions=payload.get("customQuestions"),
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return serialize_job(job)


@app.put("/jobs/{job_id}")
async def update_job(
    job_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    field_map = {
        "title": "title", "description": "description", "department": "department",
        "location": "location", "type": "job_type", "experience": "experience",
        "salary": "salary", "status": "status", "postedDate": "posted_date",
        "applicantCount": "applicant_count", "deadline": "deadline",
        "requiredSkills": "required_skills", "niceToHave": "nice_to_have",
        "customQuestions": "custom_questions",
    }
    for key, value in payload.items():
        if key in field_map:
            setattr(job, field_map[key], value)
    await db.commit()
    await db.refresh(job)
    return serialize_job(job)


@app.patch("/jobs/{job_id}/status")
async def set_job_status(
    job_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job.status = normalize_job_status(payload.get("status"))
    await db.commit()
    await db.refresh(job)
    return serialize_job(job)


@app.delete("/jobs/{job_id}")
async def delete_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    await db.delete(job)
    await db.commit()
    return None


@app.get("/jobs/{job_id}/applicants")
async def get_job_applicants(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Application).where(Application.job_id == job_id))
    return [serialize_candidate(application) for application in result.scalars().all()]


@app.get("/candidates")
async def list_candidates(
    job_id: Optional[int] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = select(Application)
    if job_id is not None:
        query = query.where(Application.job_id == job_id)
    if status:
        query = query.where(Application.status == status)
    result = await db.execute(query.order_by(Application.id.desc()))
    return [serialize_candidate(application) for application in result.scalars().all()]


@app.get("/candidates/{candidate_id}")
async def get_candidate(
    candidate_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    numeric_id = int(candidate_id.replace("cand-", "")) if candidate_id.startswith("cand-") else int(candidate_id)
    result = await db.execute(select(Application).where(Application.id == numeric_id))
    application = result.scalar_one_or_none()
    if not application:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return serialize_candidate(application)


@app.patch("/candidates/{candidate_id}/status")
async def set_candidate_status(
    candidate_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    numeric_id = int(candidate_id.replace("cand-", "")) if candidate_id.startswith("cand-") else int(candidate_id)
    result = await db.execute(select(Application).where(Application.id == numeric_id))
    application = result.scalar_one_or_none()
    if not application:
        raise HTTPException(status_code=404, detail="Candidate not found")
    application.status = payload.get("status", "Applied")
    await db.commit()
    await db.refresh(application)
    return serialize_candidate(application)


@app.patch("/candidates/{candidate_id}/notes")
async def set_candidate_notes(
    candidate_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    numeric_id = int(candidate_id.replace("cand-", "")) if candidate_id.startswith("cand-") else int(candidate_id)
    result = await db.execute(select(Application).where(Application.id == numeric_id))
    application = result.scalar_one_or_none()
    if not application:
        raise HTTPException(status_code=404, detail="Candidate not found")
    application.notes = payload.get("notes", "")
    await db.commit()
    await db.refresh(application)
    return serialize_candidate(application)


@app.get("/interviews")
async def list_interviews(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Interview).order_by(Interview.id.desc()))
    return [serialize_interview(interview) for interview in result.scalars().all()]


@app.post("/interviews")
async def create_interview(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    interview = Interview(
        candidate_id=str(payload.get("candidateId")) if payload.get("candidateId") is not None else None,
        candidate_name=payload["candidateName"],
        job_title=payload.get("jobTitle"),
        round=payload["round"],
        date=payload["date"],
        time=payload["time"],
        duration=payload.get("duration", 60),
        mode=payload.get("mode", "Video Call"),
        interviewers=payload.get("interviewers", []),
        status=payload.get("status", "Scheduled"),
        meeting_link=payload.get("meetingLink"),
        notes=payload.get("notes"),
    )
    db.add(interview)
    await db.commit()
    await db.refresh(interview)
    return serialize_interview(interview)


@app.put("/interviews/{interview_id}")
async def update_interview(
    interview_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Interview).where(Interview.id == interview_id))
    interview = result.scalar_one_or_none()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    field_map = {
        "candidateId": "candidate_id", "candidateName": "candidate_name",
        "jobTitle": "job_title", "round": "round", "date": "date", "time": "time",
        "duration": "duration", "mode": "mode", "interviewers": "interviewers",
        "status": "status", "meetingLink": "meeting_link", "notes": "notes",
    }
    for key, value in payload.items():
        if key in field_map:
            setattr(interview, field_map[key], value)
    await db.commit()
    await db.refresh(interview)
    return serialize_interview(interview)


@app.patch("/interviews/{interview_id}/status")
async def set_interview_status(
    interview_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Interview).where(Interview.id == interview_id))
    interview = result.scalar_one_or_none()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    interview.status = payload.get("status", "Scheduled")
    await db.commit()
    await db.refresh(interview)
    return serialize_interview(interview)


@app.delete("/interviews/{interview_id}")
async def delete_interview(
    interview_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(Interview).where(Interview.id == interview_id))
    interview = result.scalar_one_or_none()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    await db.delete(interview)
    await db.commit()
    return None