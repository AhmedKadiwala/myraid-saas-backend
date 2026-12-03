import os
import sys
from datetime import timedelta
from pathlib import Path

import dj_database_url
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve().parent.parent


def load_project_env():
    if os.getenv("MYRAID_SKIP_ENV") == "1":
        return
    env_path = next(
        (path for path in (BASE_DIR / ".env", BASE_DIR.parent / ".env") if path.exists()),
        None,
    )
    if env_path is None:
        return

    for raw_line in env_path.read_text().splitlines():
        line = raw_line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        os.environ.setdefault(
            key.strip(),
            value.strip().strip('"').strip("'"),
        )


load_project_env()


SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY",
    "unsafe-local-development-key-change-me",
)

DEBUG = os.getenv("DJANGO_DEBUG", "1") == "1"


ALLOWED_HOSTS = [
    h.strip()
    for h in os.getenv(
        "DJANGO_ALLOWED_HOSTS",
        "myraid-saas-backend.onrender.com,localhost,127.0.0.1",
    ).split(",")
    if h.strip()
]

render_hostname = os.getenv("RENDER_EXTERNAL_HOSTNAME")

if render_hostname and render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(render_hostname)


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "django_celery_beat",

    "apps.core",
    "apps.erp",
    "apps.inventory",
    "apps.reference_erp",
    "apps.analytics",
]


MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",

    # Serve Django/static admin assets in production.
    "whitenoise.middleware.WhiteNoiseMiddleware",

    "corsheaders.middleware.CorsMiddleware",
    "apps.core.performance.AdaptiveBackpressureMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.core.middleware.TenantContextMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]


ROOT_URLCONF = "config.urls"


TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]


WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"


DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=int(os.getenv("DATABASE_CONN_MAX_AGE", "0")),
    )
}

# Step 5.1: PgBouncer transaction pooling optimization
if DATABASES["default"].get("ENGINE") == "django.db.backends.postgresql":
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True


AUTH_USER_MODEL = "core.User"


AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "MinimumLengthValidator"
        ),
        "OPTIONS": {
            "min_length": 6,
        },
    },
]


LANGUAGE_CODE = "en-us"

TIME_ZONE = os.getenv(
    "TIME_ZONE",
    "Asia/Kolkata",
)

USE_I18N = True
USE_TZ = True


# -------------------------------------------------------------------
# STATIC FILES
# -------------------------------------------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"


STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "whitenoise.storage."
            "CompressedManifestStaticFilesStorage"
        ),
    },
}


WHITENOISE_AUTOREFRESH = DEBUG


# -------------------------------------------------------------------
# MEDIA
# -------------------------------------------------------------------

MEDIA_URL = "/media/"

MEDIA_ROOT = Path(
    os.getenv(
        "MEDIA_ROOT",
        BASE_DIR.parent / "media",
    )
)


DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# -------------------------------------------------------------------
# CORS / CSRF
# -------------------------------------------------------------------

CORS_ALLOWED_ORIGINS = [
    value.strip()
    for value in os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:5173",
    ).split(",")
    if value.strip()
]


CORS_ALLOW_CREDENTIALS = True


CORS_ALLOW_HEADERS = (
    *default_headers,
    "x-tenant-id",
    "x-branch-id",
    "idempotency-key",
    "if-match",
)


CSRF_TRUSTED_ORIGINS = [
    value.strip()
    for value in os.getenv(
        "CSRF_TRUSTED_ORIGINS",
        ",".join(CORS_ALLOWED_ORIGINS),
    ).split(",")
    if value.strip()
]


for local_origin in (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
):
    if local_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(local_origin)


# -------------------------------------------------------------------
# DJANGO REST FRAMEWORK
# -------------------------------------------------------------------

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.erp.api_keys.ERPApiKeyAuthentication",
        "apps.core.authentication.CookieOrHeaderJWTAuthentication",
    ),

    "DEFAULT_PERMISSION_CLASSES": (
        "apps.core.permissions.TenantRBACPermission",
    ),

    "DEFAULT_RENDERER_CLASSES": (
        "apps.core.performance.OrjsonRenderer",
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ),

    "DEFAULT_SCHEMA_CLASS": (
        "drf_spectacular.openapi.AutoSchema"
    ),

    "DEFAULT_PAGINATION_CLASS": (
        "apps.core.pagination.LegacyPagination"
    ),

    "PAGE_SIZE": 20,

    "EXCEPTION_HANDLER": (
        "apps.core.exceptions."
        "legacy_exception_handler"
    ),
}


# -------------------------------------------------------------------
# JWT
# -------------------------------------------------------------------

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(
        minutes=int(
            os.getenv(
                "JWT_ACCESS_MINUTES",
                "15",
            )
        )
    ),

    "REFRESH_TOKEN_LIFETIME": timedelta(
        days=max(31, int(os.getenv("JWT_REFRESH_DAYS", "31")))
    ),

    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,

    "SIGNING_KEY": SECRET_KEY,
}


# -------------------------------------------------------------------
# OPENAPI / SWAGGER
# -------------------------------------------------------------------

SPECTACULAR_SETTINGS = {
    "TITLE": "Florence API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}


# -------------------------------------------------------------------
# REDIS / CACHE / CELERY
# -------------------------------------------------------------------

REDIS_URL = (
    os.getenv("REDIS_URL")
    or "redis://redis:6379/0"
)


CACHE_BACKEND = os.getenv(
    "CACHE_BACKEND",
    "django.core.cache.backends.locmem.LocMemCache",
)


CACHES = {
    "default": {
        "BACKEND": CACHE_BACKEND,
    }
}


if CACHE_BACKEND == (
    "django.core.cache.backends.redis.RedisCache"
):
    CACHES["default"]["LOCATION"] = REDIS_URL


CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL


CELERY_TASK_ALWAYS_EAGER = (
    os.getenv(
        "CELERY_TASK_ALWAYS_EAGER",
        "0",
    )
    == "1"
)


CELERY_BEAT_SCHEDULER = (
    "django_celery_beat.schedulers:"
    "DatabaseScheduler"
)


# -------------------------------------------------------------------
# EMAIL
# -------------------------------------------------------------------

EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend",
)


EMAIL_HOST = os.getenv(
    "EMAIL_HOST",
    "mailpit",
)


EMAIL_PORT = int(
    os.getenv(
        "EMAIL_PORT",
        "1025",
    )
)


DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL",
    "noreply@myraid.local",
)

EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "0" if DEBUG else "1") == "1"
EMAIL_USE_SSL = os.getenv("EMAIL_USE_SSL", "0") == "1"
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "15"))

# -------------------------------------------------------------------
# CENTRALIZED BRANDING & AUTH VERIFICATION POLICY
# -------------------------------------------------------------------

APP_BRAND_NAME = os.getenv("APP_BRAND_NAME", "Florence")
APP_BRAND_TAGLINE = os.getenv(
    "APP_BRAND_TAGLINE",
    "One connected platform to run your manufacturing business.",
)
APP_BRAND_SUPPORT_EMAIL = os.getenv("APP_BRAND_SUPPORT_EMAIL", "support@florence.local")
APP_BRAND_PRIMARY_COLOR = os.getenv("APP_BRAND_PRIMARY_COLOR", "#0F172A")
APP_BRAND_ACCENT_COLOR = os.getenv("APP_BRAND_ACCENT_COLOR", "#2563EB")

EMAIL_VERIFICATION_EXPIRY_MINUTES = int(os.getenv("EMAIL_VERIFICATION_EXPIRY_MINUTES", "10"))
EMAIL_VERIFICATION_MAX_ATTEMPTS = int(os.getenv("EMAIL_VERIFICATION_MAX_ATTEMPTS", "5"))
EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS = int(
    os.getenv("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", "60")
)
PASSWORD_RESET_EXPIRY_MINUTES = int(os.getenv("PASSWORD_RESET_EXPIRY_MINUTES", "60"))

# -------------------------------------------------------------------
# DEVELOPER CONTROL CENTRE & GOOGLE SHEETS SYNC
# -------------------------------------------------------------------

APP_ENVIRONMENT = os.getenv(
    "APP_ENVIRONMENT", "development" if DEBUG else "production"
).strip().lower()
IS_PRODUCTION = (not DEBUG) or APP_ENVIRONMENT == "production"
DEV_ADMIN_EMAIL = os.getenv("DEV_ADMIN_EMAIL", "kadiwalaahmed7864@gmail.com").strip().lower()
DEV_TOOLS_ENABLED = (
    os.getenv("DEV_TOOLS_ENABLED", "1" if DEBUG else "0") == "1"
) and not IS_PRODUCTION
DEV_VERIFICATION_BYPASS_ALLOWED = (
    os.getenv("DEV_VERIFICATION_BYPASS_ALLOWED", "1" if DEBUG else "0") == "1"
) and not IS_PRODUCTION and DEV_TOOLS_ENABLED

GOOGLE_SHEETS_SYNC_ENABLED = os.getenv("GOOGLE_SHEETS_SYNC_ENABLED", "0") == "1"
GOOGLE_SHEETS_SPREADSHEET_ID = os.getenv("GOOGLE_SHEETS_SPREADSHEET_ID", "")
GOOGLE_SHEETS_CREDENTIALS_FILE = os.getenv("GOOGLE_SHEETS_CREDENTIALS_FILE", "")

# -------------------------------------------------------------------
# GOOGLE SIGN-IN / OAUTH 2.0
# -------------------------------------------------------------------

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
INVITATION_EXPIRY_DAYS = int(os.getenv("INVITATION_EXPIRY_DAYS", "7"))



# -------------------------------------------------------------------
# ERP SETTINGS
# -------------------------------------------------------------------

ERP_EMAIL_ENABLED = (
    os.getenv(
        "ERP_EMAIL_ENABLED",
        "0",
    )
    == "1"
)


ERP_DEV_FIXED_OTP = (
    os.getenv(
        "ERP_DEV_FIXED_OTP",
        "",
    )
    if DEBUG
    else ""
)


# OTP delivery mode:
# - "mock": create a real LoginOTP row, skip the SMS gateway, and return
#           the generated OTP in the API response for development/testing.
# - "sms":  create the same LoginOTP row and deliver the OTP through MSG91.
#
# No phone numbers or OTP values are hardcoded. Mock mode works for any
# active user present in the database.
ERP_TRIAL_DAYS = int(os.getenv("ERP_TRIAL_DAYS", "14"))
ERP_MAX_TRIAL_EXTENSION_DAYS = 30
ERP_PLAN_PER_USER_RATES = {
    "basic": 250,
    "advanced": 300,
    "premium": 350,
}

ERP_OTP_MODE = os.getenv(
    "ERP_OTP_MODE",
    "mock",
).strip().lower()


ERP_SMS_ENABLED = (
    os.getenv(
        "ERP_SMS_ENABLED",
        "0",
    )
    == "1"
)


MSG91_FLOW_URL = os.getenv(
    "MSG91_FLOW_URL",
    "https://api.msg91.com/api/v5/flow/",
)


MSG91_AUTH_KEY = os.getenv(
    "MSG91_AUTH_KEY",
    "",
)


MSG91_OTP_FLOW_ID = os.getenv(
    "MSG91_OTP_FLOW_ID",
    "",
)


MSG91_SENDER_ID = os.getenv(
    "MSG91_SENDER_ID",
    "",
)


MSG91_OTP_VARIABLE = os.getenv(
    "MSG91_OTP_VARIABLE",
    "OTP",
)


WHATSAPP_API_URL = os.getenv(
    "WHATSAPP_API_URL",
    "",
)


WHATSAPP_ACCESS_TOKEN = os.getenv(
    "WHATSAPP_ACCESS_TOKEN",
    "",
)


ERP_ENCRYPTION_KEYS = [
    value.strip()
    for value in os.getenv(
        "ERP_ENCRYPTION_KEYS",
        "",
    ).split(",")
    if value.strip()
]


# -------------------------------------------------------------------
# STORAGE / CLOUDFLARE R2 / S3
# -------------------------------------------------------------------

CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", os.getenv("AWS_ACCESS_KEY_ID", ""))
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", os.getenv("AWS_SECRET_ACCESS_KEY", ""))
R2_BUCKET_NAME = os.getenv("R2_BUCKET_NAME", os.getenv("AWS_STORAGE_BUCKET_NAME", "myraid"))

STORAGE_BACKEND = os.getenv(
    "STORAGE_BACKEND",
    "local",
)

# Public origin used in company invitation links; the existing communications
# outbox sends WhatsApp invitations through the configured provider.
ERP_PUBLIC_APP_URL = os.getenv("ERP_PUBLIC_APP_URL", "http://localhost:5173")


AWS_ACCESS_KEY_ID = os.getenv(
    "AWS_ACCESS_KEY_ID",
    "minioadmin",
)


AWS_SECRET_ACCESS_KEY = os.getenv(
    "AWS_SECRET_ACCESS_KEY",
    "minioadmin",
)


AWS_STORAGE_BUCKET_NAME = os.getenv(
    "AWS_STORAGE_BUCKET_NAME",
    "myraid",
)


AWS_S3_ENDPOINT_URL = os.getenv(
    "AWS_S3_ENDPOINT_URL",
    "http://minio:9000",
)


AWS_S3_PUBLIC_ENDPOINT_URL = os.getenv(
    "AWS_S3_PUBLIC_ENDPOINT_URL",
    AWS_S3_ENDPOINT_URL,
)

AWS_S3_REGION_NAME = os.getenv("AWS_S3_REGION_NAME", "auto")


# -------------------------------------------------------------------
# RAZORPAY
# -------------------------------------------------------------------

RAZORPAY_KEY_ID = os.getenv(
    "RAZORPAY_KEY_ID",
    "",
)


RAZORPAY_KEY_SECRET = os.getenv(
    "RAZORPAY_KEY_SECRET",
    "",
)


RAZORPAY_WEBHOOK_SECRET = os.getenv(
    "RAZORPAY_WEBHOOK_SECRET",
    "",
)


RAZORPAY_MODE = os.getenv(
    "RAZORPAY_MODE",
    "test",
)


# -------------------------------------------------------------------
# PRODUCTION SECURITY
# -------------------------------------------------------------------

SECURE_PROXY_SSL_HEADER = (
    "HTTP_X_FORWARDED_PROTO",
    "https",
)


IS_DEV_RUNSERVER = len(sys.argv) > 1 and sys.argv[1] in ("runserver", "runserver_plus")


SESSION_COOKIE_SECURE = False if IS_DEV_RUNSERVER else (not DEBUG)
CSRF_COOKIE_SECURE = False if IS_DEV_RUNSERVER else (not DEBUG)


SESSION_COOKIE_SAMESITE = os.getenv(
    "SESSION_COOKIE_SAMESITE",
    "Lax",
)


CSRF_COOKIE_SAMESITE = os.getenv(
    "CSRF_COOKIE_SAMESITE",
    SESSION_COOKIE_SAMESITE,
)


SECURE_SSL_REDIRECT = (
    False
    if IS_DEV_RUNSERVER
    else os.getenv(
        "SECURE_SSL_REDIRECT",
        "0" if DEBUG else "1",
    )
    == "1"
)

SILENCED_SYSTEM_CHECKS = ["models.W040"]
