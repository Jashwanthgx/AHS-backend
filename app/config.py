from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator

# Automatically finds the absolute path of your main root folder (AHS-backend)
BASE_DIR = Path(__file__).resolve().parent.parent

class Settings(BaseSettings):
    PROJECT_NAME: str
    DATABASE_URL: str
    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    ALLOWED_ORIGINS: str = ""
    
    # Define the new expected variables so Pydantic accepts them smoothly
    OPENAI_API_KEY: str
    GITHUB_TOKEN: str

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        secret = value.strip()
        placeholder_values = {
            "change-me",
            "changeme",
            "replace-me",
            "replace-with-a-secure-random-value",
            "secret",
            "your-secret-key",
            "placeholder",
        }
        if len(secret) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters")
        if secret.lower() in placeholder_values:
            raise ValueError("JWT_SECRET_KEY must not use a placeholder value")
        return secret

    # Explicitly look exactly in the root directory for your .env file
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore"  # Tells Pydantic not to crash if extra variables exist
    )

settings = Settings()