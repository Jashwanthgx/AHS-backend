import asyncio
import getpass
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import hash_password
from app.database import async_session, engine
from app.database import Base
from app.models.schemas import User


async def create_recruiter() -> None:
    email = input("Recruiter email: ").strip().lower()

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async with async_session() as session:
        session: AsyncSession
        existing = await session.execute(select(User).where(User.email == email))
        if existing.scalar_one_or_none() is not None:
            print("A user with that email already exists.", file=sys.stderr)
            raise SystemExit(1)

        password = getpass.getpass("Recruiter password: ")
        if len(password) < 12:
            print("Password must be at least 12 characters.", file=sys.stderr)
            raise SystemExit(1)

        password_hash = hash_password(password)
        session.add(
            User(
                email=email,
                password_hash=password_hash,
                is_active=True,
            )
        )
        await session.commit()

    print("Recruiter created.")


if __name__ == "__main__":
    asyncio.run(create_recruiter())
