from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BASE = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Core
    PROJECT_NAME: str = "Bhaktijyot"
    API_V1_STR: str = "/api"

    # Database
    DATABASE_URL: str

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def fix_postgres_scheme(cls, v: str) -> str:
        # Railway injects postgresql:// but psycopg2 needs postgresql+psycopg2://
        if v and v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+psycopg2://", 1)
        return v

    # Auth
    JWT_SECRET_KEY: str = "change-me-in-prod"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin123"

    # Razorpay
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    # Secret configured on the Razorpay Dashboard → Webhooks. Required for
    # POST /api/orders/razorpay-webhook (payment.captured / order.paid events).
    RAZORPAY_WEBHOOK_SECRET: str = ""

    # Stock is reserved when checkout starts. If payment isn't completed within
    # this window the order becomes "abandoned" and the stock is released.
    ORDER_RESERVATION_MINUTES: int = 30
    # How often the background job looks for expired reservations
    RESERVATION_SWEEP_SECONDS: int = 300

    # Instagram Graph API
    INSTAGRAM_ACCESS_TOKEN: str = ""
    INSTAGRAM_CACHE_TTL: int = 1800  # 30 minutes

    # CORS — extra allowed frontend origins (JSON array). The production Vercel
    # domain is always allowed (see main.py). Never use "*" in production.
    CORS_ORIGINS: list[str] = []

    # Admin login brute-force protection
    LOGIN_MAX_FAILURES: int = 10
    LOGIN_WINDOW_SECONDS: int = 900

    # Storage paths — override via env vars to point at a Railway volume
    # e.g. UPLOAD_DIR=/app/data/uploads  GENERATED_DIR=/app/data/generated
    BASE_DIR: Path = _BASE
    UPLOAD_DIR: Path = _BASE / "uploads"
    GENERATED_DIR: Path = _BASE / "generated"
    BACKGROUND_SUBDIR: str = "backgrounds"
    PRODUCT_SUBDIR: str = "products"
    # Default to folders inside UPLOAD_DIR: templates are served from
    # static/uploads/cert_templates/, so they must live under UPLOAD_DIR, and a
    # volume set via UPLOAD_DIR then keeps them across deploys too.
    CERT_TEMPLATES_DIR: Optional[Path] = None
    TERMS_TEMPLATE_PATH: Optional[Path] = None

    @model_validator(mode="after")
    def _paths_follow_upload_dir(self) -> "Settings":
        if self.CERT_TEMPLATES_DIR is None:
            self.CERT_TEMPLATES_DIR = self.UPLOAD_DIR / "cert_templates"
        if self.TERMS_TEMPLATE_PATH is None:
            self.TERMS_TEMPLATE_PATH = self.UPLOAD_DIR / "templates" / "terms.png"
        return self


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    s.GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    (s.UPLOAD_DIR / s.BACKGROUND_SUBDIR).mkdir(parents=True, exist_ok=True)
    (s.UPLOAD_DIR / s.PRODUCT_SUBDIR).mkdir(parents=True, exist_ok=True)
    s.CERT_TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    s.TERMS_TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    return s


settings = get_settings()
