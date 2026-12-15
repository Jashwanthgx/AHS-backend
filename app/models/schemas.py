from datetime import datetime  
from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey, JSON, Boolean
from app.database import Base

class Company(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, nullable=True)

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(320), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

class Job(Base):
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"))
    title = Column(String, nullable=False)
    description = Column(Text, nullable=False)
    department = Column(String, nullable=True)
    location = Column(String, nullable=True)
    job_type = Column(String, nullable=True)
    experience = Column(String, nullable=True)
    salary = Column(String, nullable=True)
    status = Column(String, default="Active")
    posted_date = Column(String, nullable=True)
    applicant_count = Column(Integer, default=0)
    deadline = Column(String, nullable=True)
    required_skills = Column(JSON, nullable=True)
    nice_to_have = Column(JSON, nullable=True)
    custom_questions = Column(JSON, nullable=True)

class Application(Base):
    __tablename__ = "applications"

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, nullable=False)
    full_name = Column(String, nullable=False)
    email = Column(String, nullable=False)
    resume_path = Column(String, nullable=False)
    ai_score = Column(Integer, default=0)
    ai_reasoning = Column(String, nullable=True)
    matched_skills = Column(JSON, nullable=True)
    missing_skills = Column(JSON, nullable=True)
    status = Column(String, default="Applied")
    notes = Column(Text, nullable=True)
    github_url = Column(String, nullable=True)
    custom_answers = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Interview(Base):
    __tablename__ = "interviews"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(String, nullable=True)
    candidate_name = Column(String, nullable=False)
    job_title = Column(String, nullable=True)
    round = Column(String, nullable=False)
    date = Column(String, nullable=False)
    time = Column(String, nullable=False)
    duration = Column(Integer, default=60)
    mode = Column(String, default="Video Call")
    interviewers = Column(JSON, nullable=True)
    status = Column(String, default="Scheduled")
    meeting_link = Column(String, nullable=True)
    notes = Column(Text, nullable=True)
    