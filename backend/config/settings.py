from pathlib import Path

from config.env import get_bool_env, get_csv_env, get_env, get_int_env

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = get_env(
    "DJANGO_SECRET_KEY",
    "non-production-fallback-secret-key-replace-before-use",
)

DEBUG = get_bool_env("DJANGO_DEBUG", default=False)

ALLOWED_HOSTS = get_csv_env("DJANGO_ALLOWED_HOSTS")

CSRF_TRUSTED_ORIGINS = get_csv_env("DJANGO_CSRF_TRUSTED_ORIGINS")

SECURE_SSL_REDIRECT = get_bool_env("DJANGO_SECURE_SSL_REDIRECT", default=False)
SESSION_COOKIE_SECURE = get_bool_env("DJANGO_SESSION_COOKIE_SECURE", default=False)
CSRF_COOKIE_SECURE = get_bool_env("DJANGO_CSRF_COOKIE_SECURE", default=False)
SECURE_PROXY_SSL_HEADER = (
    ("HTTP_X_FORWARDED_PROTO", "https")
    if get_bool_env("DJANGO_TRUST_X_FORWARDED_PROTO", default=False)
    else None
)
SECURE_HSTS_SECONDS = get_int_env("DJANGO_SECURE_HSTS_SECONDS", default=0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = get_bool_env(
    "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
    default=False,
)
SECURE_HSTS_PRELOAD = get_bool_env("DJANGO_SECURE_HSTS_PRELOAD", default=False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.common.apps.CommonConfig",
    "apps.audit.apps.AuditConfig",
    "apps.inventory.apps.InventoryConfig",
    "apps.reservations.apps.ReservationsConfig",
    "apps.documents.apps.DocumentsConfig",
    "apps.customers.apps.CustomersConfig",
    "apps.hahitantsoa.apps.HahitantsoaConfig",
    "apps.payments.apps.PaymentsConfig",
    "apps.billing.apps.BillingConfig",
    "apps.cashbox.apps.CashboxConfig",
    "apps.finance.apps.FinanceConfig",
    "apps.identity.apps.IdentityConfig",
    "apps.logistics.apps.LogisticsConfig",
    "apps.visits.apps.VisitsConfig",
    "apps.notifications.apps.NotificationsConfig",
    "apps.excel_import.apps.ExcelImportConfig",
    "apps.blacklist.apps.BlacklistConfig",
    "apps.material_package.apps.MaterialPackageConfig",
    "apps.hr_payroll.apps.HrPayrollConfig",
    "apps.procurement.apps.ProcurementConfig",
    "apps.signatures.apps.SignaturesConfig",
    "rest_framework",
    "drf_spectacular",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.identity.middleware.UserDeviceSessionActivityMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": get_env("POSTGRES_DB"),
        "USER": get_env("POSTGRES_USER"),
        "PASSWORD": get_env("POSTGRES_PASSWORD"),
        "HOST": get_env("POSTGRES_HOST", "db"),
        "PORT": get_env("POSTGRES_PORT", "5432"),
    }
}

DATABASE_ROUTERS = ["apps.signatures.db_router.TitanSignSchemaRouter"]

# TitanSign dedicated schema and runtime feature flags (strictly OFF by default).
TITANSIGN_SCHEMA = get_env("TITANSIGN_SCHEMA", "titansign")
# Enable only after STOCK-SYNC integration and restored-data qualification.
INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED = get_bool_env(
    "INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED", default=False
)

TITANSIGN_ENABLED = get_bool_env("TITANSIGN_ENABLED", default=False)
TITANSIGN_EMPLOYEE_CAPTURE_ENABLED = get_bool_env(
    "TITANSIGN_EMPLOYEE_CAPTURE_ENABLED", default=False
)
TITANSIGN_PAPER_SCAN_ENABLED = get_bool_env("TITANSIGN_PAPER_SCAN_ENABLED", default=False)
TITANSIGN_OPERATIONAL_FREEZE_ENABLED = get_bool_env(
    "TITANSIGN_OPERATIONAL_FREEZE_ENABLED", default=False
)
TITANSIGN_SINGLE_TENANT_ID = get_env(
    "TITANSIGN_SINGLE_TENANT_ID", "11111111-1111-4111-8111-111111111111"
)
TITANSIGN_EVIDENCE_WRAPPING_KEY = get_env("TITANSIGN_EVIDENCE_WRAPPING_KEY", "")
TITANSIGN_EVIDENCE_KEYRING_JSON = get_env("TITANSIGN_EVIDENCE_KEYRING_JSON", "")
TITANSIGN_EVIDENCE_ACTIVE_KEY_REF = get_env("TITANSIGN_EVIDENCE_ACTIVE_KEY_REF", "")
# Remote isolated client signature flags (strictly OFF by default; zero real SMTP/SMS).
TITANSIGN_REMOTE_SIGNING_ENABLED = get_bool_env("TITANSIGN_REMOTE_SIGNING_ENABLED", default=False)
# Isolated simulated reception only. Both remain OFF until qualification on private ingress.
TITANSIGN_PRIVATE_COLLECTIVE_UAT = get_bool_env("ERGON_COLLECTIVE_ISOLATED", default=False)
TITANSIGN_REMOTE_ISOLATED_RECEPTION = get_bool_env(
    "TITANSIGN_REMOTE_ISOLATED_RECEPTION", default=False
)
TITANSIGN_REMOTE_RECEPTION_QUALIFIED = get_bool_env(
    "TITANSIGN_REMOTE_RECEPTION_QUALIFIED", default=False
)
TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY = get_env("TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY", "")
TITANSIGN_REMOTE_PUBLIC_ORIGIN = get_env("TITANSIGN_REMOTE_PUBLIC_ORIGIN", "")
TITANSIGN_REMOTE_SIMULATED_OTP_ECHO = get_bool_env(
    "TITANSIGN_REMOTE_SIMULATED_OTP_ECHO", default=False
)

# TitanSign PAdES B-B organizational PDF sealing (strictly separate from evidence wrapping keys;
# OFF by default; test/synthetic PKI only until accredited legal/CA sign-off).
TITANSIGN_PADES_SEAL_ENABLED = get_bool_env("TITANSIGN_PADES_SEAL_ENABLED", default=False)
TITANSIGN_PADES_SEAL_REQUIRED = get_bool_env("TITANSIGN_PADES_SEAL_REQUIRED", default=False)
TITANSIGN_PAPER_PADES_ENABLED = get_bool_env("TITANSIGN_PAPER_PADES_ENABLED", default=False)
TITANSIGN_PADES_IS_TEST_PKI = get_bool_env("TITANSIGN_PADES_IS_TEST_PKI", default=True)
TITANSIGN_PADES_SIGNER_ORG_NAME = get_env("TITANSIGN_PADES_SIGNER_ORG_NAME", "Ergon")
TITANSIGN_PADES_CERT_PEM = get_env("TITANSIGN_PADES_CERT_PEM", "")
TITANSIGN_PADES_KEY_PEM = get_env("TITANSIGN_PADES_KEY_PEM", "")
TITANSIGN_PADES_KEY_PASSPHRASE = get_env("TITANSIGN_PADES_KEY_PASSPHRASE", "")
TITANSIGN_PADES_PKCS12_PATH = get_env("TITANSIGN_PADES_PKCS12_PATH", "")
TITANSIGN_PADES_PKCS12_PASSPHRASE = get_env("TITANSIGN_PADES_PKCS12_PASSPHRASE", "")
TITANSIGN_PADES_TRUST_ROOTS_PEM = get_env("TITANSIGN_PADES_TRUST_ROOTS_PEM", "")

REDIS_HOST = get_env("REDIS_HOST", "redis")
REDIS_PORT = int(get_env("REDIS_PORT", "6379"))
REDIS_PASSWORD = get_env("REDIS_PASSWORD")

# The application runtime may opt into real PDF rendering explicitly. Tests
# leave this unset and continue using the deterministic mock generator.
DOCUMENT_PDF_GENERATOR_CLASS = get_env("DOCUMENT_PDF_GENERATOR_CLASS", "") or None

# Opt-in only; do not activate without the complete signature and browser qualification.
CONTRACT_SCAN_REVIEW_API_ENABLED = get_bool_env("CONTRACT_SCAN_REVIEW_API_ENABLED", default=False)
PRECONFIRMATION_REVISION_ENABLED = get_bool_env("PRECONFIRMATION_REVISION_ENABLED", default=False)
CONTRACT_INITIAL_APPLICATION_API_ENABLED = get_bool_env(
    "CONTRACT_INITIAL_APPLICATION_API_ENABLED", default=False
)
CONTRACT_AMENDMENT_API_ENABLED = get_bool_env("CONTRACT_AMENDMENT_API_ENABLED", default=False)

# New Titan contracts only; existing issued validity remains unchanged.
TITAN_CONTRACT_VALIDITY_DAYS = get_int_env("TITAN_CONTRACT_VALIDITY_DAYS", default=15)
if not 1 <= TITAN_CONTRACT_VALIDITY_DAYS <= 365:
    raise ValueError("TITAN_CONTRACT_VALIDITY_DAYS must be between 1 and 365.")

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = "en-us"

TIME_ZONE = "UTC"

USE_I18N = True

USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = Path(get_env("DJANGO_STATIC_ROOT", str(BASE_DIR / "staticfiles")))
MEDIA_ROOT = Path(get_env("DJANGO_MEDIA_ROOT", str(BASE_DIR / "media")))
MEDIA_URL = "media/"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# Local catalogue images are submitted as base64 data URLs; reserve room for the
# 10 MiB source file plus its encoding and JSON envelope.
DATA_UPLOAD_MAX_MEMORY_SIZE = 15 * 1024 * 1024

APP_VERSION = "0.1.0"

SPECTACULAR_SETTINGS = {
    "TITLE": "Hahitantsoa Titan ERP API",
    "DESCRIPTION": "Foundation API schema for the Hahitantsoa/Titan ERP project.",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# Logging
# ------------------------------------------------------------------------------
# Structured logging: console with simple formatting in DEBUG mode,
# JSON-like key=value formatting in production (DEBUG=False).

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {
            "format": "{levelname} {asctime} {name} {message}",
            "style": "{",
        },
        "jsonlike": {
            "format": (
                'level="{levelname}" time="{asctime}" logger="{name}" '
                'module="{module}" message="{message}"'
            ),
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple" if DEBUG else "jsonlike",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "apps": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
