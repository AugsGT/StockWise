"""Settings for the running application. Uses the restricted database role.

Migrations and tests use config/settings_owner.py instead.
"""

from config.env import BASE_DIR, comma_list, flag, optional, require

SECRET_KEY = require("DJANGO_SECRET_KEY")
DEBUG = flag("DJANGO_DEBUG")
ALLOWED_HOSTS = comma_list("DJANGO_ALLOWED_HOSTS")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "ninja",
    "apps.core",
    "apps.accounts",
    "apps.audit",
    "apps.catalog",
    "apps.suppliers",
    "apps.inventory",
    "apps.sales",
    "apps.expiry",
    "apps.procurement",
    "apps.stocktake",
    "apps.forecasting",
    "apps.analytics",
    "apps.assistant",
    "apps.web",
    "apps.api",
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
    "apps.core.middleware.RequestContextMiddleware",
    "apps.web.middleware.ServiceErrorPages",
]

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
            ]
        },
    }
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": require("DB_NAME"),
        "HOST": require("DB_HOST"),
        "PORT": require("DB_PORT"),
        "USER": require("DB_USER"),
        "PASSWORD": require("DB_PASSWORD"),
        "OPTIONS": {"connect_timeout": 5},
        # Reuse connections: opening one for every request is slow. Not with the
        # development server, which starts a new thread for each request.
        "CONN_MAX_AGE": 0 if DEBUG else 600,
        "CONN_HEALTH_CHECKS": True,
        # UTF-8 test database even if the server default is something else.
        "TEST": {"CHARSET": "UTF8", "TEMPLATE": "template0"},
    }
}
# The role that receives the restricted grants after every migration.
RUNTIME_DB_ROLE = DATABASES["default"]["USER"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["apps.accounts.auth.LockingBackend"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# Sessions end after 8 hours without activity.
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# Set DJANGO_HTTPS=true when the site is served over HTTPS (production).
HTTPS = flag("DJANGO_HTTPS")
SESSION_COOKIE_SECURE = HTTPS
CSRF_COOKIE_SECURE = HTTPS
SECURE_SSL_REDIRECT = HTTPS
SECURE_HSTS_SECONDS = 31536000 if HTTPS else 0
# Trust the proxy's header only when a TLS proxy is configured in front.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if flag("DJANGO_BEHIND_PROXY") else None
CSRF_TRUSTED_ORIGINS = comma_list("DJANGO_CSRF_TRUSTED_ORIGINS")
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024

LANGUAGE_CODE = "en-gb"
USE_TZ = True
TIME_ZONE = require("STORE_TIMEZONE")

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# In production run collectstatic first; in development files are served from the apps.
WHITENOISE_USE_FINDERS = DEBUG
WHITENOISE_AUTOREFRESH = DEBUG

# Printed on receipts.
STORE_NAME = optional("STORE_NAME", "Store")
STORE_ADDRESS = optional("STORE_ADDRESS", "")
STORE_TAX_ID = optional("STORE_TAX_ID", "")
CURRENCY = optional("STORE_CURRENCY", "")

# Assistant: "off", "offline" (keyword matching, no AI), "ollama" (a model on this
# computer) or "anthropic".
ASSISTANT_PROVIDER = optional("ASSISTANT_PROVIDER", "offline")
ASSISTANT_MODEL = optional(
    "ASSISTANT_MODEL", "qwen3.5:4b" if ASSISTANT_PROVIDER == "ollama" else "claude-opus-5-5"
)
# Local model only. Times are in seconds: one model call, and one whole question.
OLLAMA_BASE_URL = optional("OLLAMA_BASE_URL", "http://localhost:11434")
ASSISTANT_TIMEOUT = int(optional("ASSISTANT_TIMEOUT", "90"))
ASSISTANT_DEADLINE = int(optional("ASSISTANT_DEADLINE", "180"))
ASSISTANT_CONTEXT = int(optional("ASSISTANT_CONTEXT", "16384"))
ANTHROPIC_API_KEY = optional("ANTHROPIC_API_KEY", "")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
