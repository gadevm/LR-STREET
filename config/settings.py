import os
from pathlib import Path
from urllib.parse import urlparse

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env(key, default=""):
    return os.environ.get(key, default).strip()


def enabled(key, default=False):
    return env(key, "1" if default else "0").lower() in {"1", "true", "yes"}


ENVIRONMENT = env("SHOP_ENV", "local")
if ENVIRONMENT not in {"local", "staging", "production"}:
    raise ImproperlyConfigured("Invalid SHOP_ENV")
PRODUCTION = ENVIRONMENT == "production"
DEBUG = ENVIRONMENT == "local" and enabled("DJANGO_DEBUG", True)
SECRET_KEY = env("DJANGO_SECRET_KEY") or ("local-only-Silver-django-development-key-2026" if ENVIRONMENT == "local" else "")
if not SECRET_KEY:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY is required")
ALLOWED_HOSTS = (env("ALLOWED_HOSTS") or ("localhost,127.0.0.1,[::1]" if ENVIRONMENT == "local" else "")).split(",")
PUBLIC_BASE_URL = (env("PUBLIC_BASE_URL") or ("http://localhost:3000" if ENVIRONMENT == "local" else "")).rstrip("/")
if ENVIRONMENT != "local" and (
    urlparse(PUBLIC_BASE_URL).scheme != "https" or not urlparse(PUBLIC_BASE_URL).hostname or not all(ALLOWED_HOSTS)
):
    raise ImproperlyConfigured("Set HTTPS PUBLIC_BASE_URL and ALLOWED_HOSTS")

DATABASE_URL = env("DATABASE_URL") or (f"sqlite:///{BASE_DIR / 'db.sqlite3'}" if ENVIRONMENT == "local" else "")
if ENVIRONMENT != "local" and not DATABASE_URL.startswith(("postgres://", "postgresql://")):
    raise ImproperlyConfigured("PostgreSQL is required outside local development")
DATABASES = {"default": dj_database_url.parse(DATABASE_URL, conn_max_age=60 if ENVIRONMENT != "local" else 0)}

INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "shop.apps.ShopConfig",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "shop.middleware.PrivatePages",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "shop.context.storefront",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "ru"
TIME_ZONE = "Europe/Moscow"
USE_TZ = True
AUTH_PASSWORD_VALIDATORS = [{"NAME": f"django.contrib.auth.password_validation.{name}"} for name in (
    "UserAttributeSimilarityValidator", "MinimumLengthValidator", "CommonPasswordValidator", "NumericPasswordValidator",
)]

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", str(BASE_DIR / "media")))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": (
        "whitenoise.storage.CompressedManifestStaticFilesStorage" if ENVIRONMENT != "local"
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    )},
}
DATA_UPLOAD_MAX_MEMORY_SIZE = 512 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
FILE_UPLOAD_TEMP_DIR = env("FILE_UPLOAD_TEMP_DIR") or None
FILE_UPLOAD_PERMISSIONS = 0o644
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if ENVIRONMENT != "local" else None
SECURE_SSL_REDIRECT = ENVIRONMENT != "local"
SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = ENVIRONMENT != "local"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 21
SECURE_HSTS_SECONDS = 31536000 if ENVIRONMENT != "local" else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = ENVIRONMENT != "local"
SECURE_HSTS_PRELOAD = ENVIRONMENT != "local"
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
CSRF_TRUSTED_ORIGINS = [PUBLIC_BASE_URL] if PUBLIC_BASE_URL else []

ADAPTERS = env("SHOP_ADAPTERS", "local" if ENVIRONMENT == "local" else "provider")
if ADAPTERS not in {"local", "provider"} or (PRODUCTION and ADAPTERS != "provider"):
    raise ImproperlyConfigured("Production requires provider adapters")
YOOKASSA_TEST = enabled("YOOKASSA_TEST", not PRODUCTION)
if PRODUCTION and YOOKASSA_TEST:
    raise ImproperlyConfigured("Production requires a live YooKassa shop")
if not PRODUCTION and ADAPTERS == "provider" and not YOOKASSA_TEST:
    raise ImproperlyConfigured("A test YooKassa shop is required outside production")
YOOKASSA_SHOP_ID = env("YOOKASSA_SHOP_ID")
YOOKASSA_SECRET_KEY = env("YOOKASSA_SECRET_KEY")
CDEK_CLIENT_ID = env("CDEK_CLIENT_ID")
CDEK_CLIENT_SECRET = env("CDEK_CLIENT_SECRET")
CDEK_TEST = enabled("CDEK_TEST", not PRODUCTION)
if PRODUCTION and CDEK_TEST:
    raise ImproperlyConfigured("Production requires live CDEK credentials")
MAPS_BROWSER_KEY = env("MAPS_BROWSER_KEY")
TELEGRAM_BOT_TOKEN = env("TELEGRAM_BOT_TOKEN")
TELEGRAM_BOT_USERNAME = env("TELEGRAM_BOT_USERNAME").lstrip("@")
TELEGRAM_GROUP_CHAT_ID = env("TELEGRAM_GROUP_CHAT_ID") or ("-100001" if ADAPTERS == "local" else "")
TELEGRAM_OWNER_CHAT_ID = env("TELEGRAM_OWNER_CHAT_ID") or ("100001" if ADAPTERS == "local" else "")
TELEGRAM_WEBHOOK_SECRET = env("TELEGRAM_WEBHOOK_SECRET")
EMAIL_HOST = env("EMAIL_HOST")
EMAIL_HOST_USER = env("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD")
EMAIL_PORT = int(env("EMAIL_PORT", "587"))
EMAIL_USE_TLS = enabled("EMAIL_USE_TLS", True)
EMAIL_TIMEOUT = 12
EMAIL_BACKEND = (
    "django.core.mail.backends.filebased.EmailBackend" if ADAPTERS == "local"
    else "django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_FILE_PATH = BASE_DIR / "mail"
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL") or ("lr-street@example.invalid" if ADAPTERS == "local" else "")
ADMIN_REQUIRE_OTP = ENVIRONMENT != "local" or enabled("ADMIN_REQUIRE_OTP")
RESERVATION_MINUTES = int(env("RESERVATION_MINUTES", "30"))

if PRODUCTION and not all((YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY, CDEK_CLIENT_ID, CDEK_CLIENT_SECRET,
                           MAPS_BROWSER_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_BOT_USERNAME,
                           TELEGRAM_GROUP_CHAT_ID, TELEGRAM_OWNER_CHAT_ID, TELEGRAM_WEBHOOK_SECRET,
                           EMAIL_HOST, DEFAULT_FROM_EMAIL)):
    raise ImproperlyConfigured("Configure YooKassa, CDEK, maps, Telegram and SMTP for production")

TRUST_EDGE_CLIENT_IP = enabled("TRUST_EDGE_CLIENT_IP", ENVIRONMENT != "local")
