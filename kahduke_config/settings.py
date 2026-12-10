"""
Django settings for the KahDuke project.

Every value that differs between a laptop and the course VM is read from the
environment with django-environ. A fresh clone needs no .env at all: it runs
on SQLite with an in-memory channel layer. See .env.example.
"""

import warnings
from pathlib import Path

import environ

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, True),
    REDIS_SOCKET_TIMEOUT=(int, 10),
)
if (BASE_DIR / ".env").exists():
    environ.Env.read_env(BASE_DIR / ".env")

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env(
    "SECRET_KEY",
    default="django-insecure-local-only-change-me-in-dot-env",
)

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env("DEBUG")

ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Required behind Caddy (or any TLS-terminating proxy). Without it Django
# believes every request arrived over plain HTTP: CSRF failures on login and
# redirect loops.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")


# Application definition

INSTALLED_APPS = [
    # daphne must come before staticfiles so `runserver` serves ASGI.
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "channels",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.github",
    "allauth.socialaccount.providers.google",
    "accounts.canvasproxy",
    "solid",
    "accounts",
    "kwizzes",
    "kwizlets",
    "games",
    "repos",
    "drive",
    "github_picker",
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
    "allauth.account.middleware.AccountMiddleware",
]

ROOT_URLCONF = "kahduke_config.urls"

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
                "drive.context_processors.drive",
            ],
        },
    },
]

WSGI_APPLICATION = "kahduke_config.wsgi.application"
ASGI_APPLICATION = "kahduke_config.asgi.application"


# Database
# No DATABASE_URL means SQLite on the laptop; Compose sets it on the server.

DATABASES = {"default": env.db(default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# Channels
# With REDIS_URL set (Compose, or a local `docker run redis:7`), use Redis.
# Without it, fall back to the in-memory layer, which is fine for a single
# `runserver` process but cannot span processes.

if env("REDIS_URL", default=""):
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [
                    {
                        "address": env("REDIS_URL"),
                        "socket_timeout": env.int("REDIS_SOCKET_TIMEOUT"),
                    }
                ],
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
    }


# GitHub App (repos app)
# Register an app as README.md describes, then set these. Leave them unset
# and KahDuke can still read public repos, with no app at all.
# GITHUB_APP_PRIVATE_KEY is the PEM, with newlines or with literal \n.

GITHUB_APP = {
    "SLUG": env("GITHUB_APP_SLUG", default=""),
    "CLIENT_ID": env("GITHUB_APP_CLIENT_ID", default=""),
    "CLIENT_SECRET": env("GITHUB_APP_CLIENT_SECRET", default=""),
    "PRIVATE_KEY": env("GITHUB_APP_PRIVATE_KEY", default="").replace("\\n", "\n"),
    "WEBHOOK_SECRET": env("GITHUB_APP_WEBHOOK_SECRET", default=""),
}


# Authentication

AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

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

ACCOUNT_LOGIN_METHODS = {"email", "username"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "username*", "password1*", "password2*"]
ACCOUNT_EMAIL_VERIFICATION = "optional"
ACCOUNT_LOGOUT_ON_GET = False
LOGIN_REDIRECT_URL = "kwizzes:dashboard"
ACCOUNT_LOGOUT_REDIRECT_URL = "home"


# Social sign-in (allauth.socialaccount)
# Each provider appears on the sign-in page only once its client id is set.
# GitHub sign-in reuses the KahDuke GitHub App's OAuth credentials unless
# GITHUB_LOGIN_* names a separate OAuth app. Canvas sign-in goes through the
# Canvas API proxy, where KahDuke is registered on the auth_only tier.

SOCIALACCOUNT_ADAPTER = "accounts.adapters.SocialAccountAdapter"
SOCIALACCOUNT_QUERY_EMAIL = True
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_PROVIDERS = {}

_github_login_id = env("GITHUB_LOGIN_CLIENT_ID", default=GITHUB_APP["CLIENT_ID"])
if _github_login_id:
    SOCIALACCOUNT_PROVIDERS["github"] = {
        "APPS": [
            {
                "client_id": _github_login_id,
                "secret": env(
                    "GITHUB_LOGIN_CLIENT_SECRET", default=GITHUB_APP["CLIENT_SECRET"]
                ),
            }
        ],
        "SCOPE": ["read:user", "user:email"],
    }

if env("CANVAS_PROXY_CLIENT_ID", default=""):
    SOCIALACCOUNT_PROVIDERS["canvasproxy"] = {
        "BASE_URL": env("CANVAS_PROXY_URL", default="https://canvas.mhciael.com"),
        "APPS": [
            {
                "client_id": env("CANVAS_PROXY_CLIENT_ID"),
                "secret": env("CANVAS_PROXY_CLIENT_SECRET", default=""),
            }
        ],
    }

# Google: one OAuth client for both signing in and Drive. Signing in asks
# only for a name and email; Drive access is a separate consent on the
# KahDuke Drive page (drive/google.py). The file picker also needs a browser
# API key and the Cloud project number (its "app id").
GOOGLE_DRIVE = {
    "CLIENT_ID": env("GOOGLE_CLIENT_ID", default=""),
    "CLIENT_SECRET": env("GOOGLE_CLIENT_SECRET", default=""),
    "API_KEY": env("GOOGLE_PICKER_API_KEY", default=""),
    "APP_ID": env("GOOGLE_PROJECT_NUMBER", default=""),
}

if GOOGLE_DRIVE["CLIENT_ID"]:
    SOCIALACCOUNT_PROVIDERS["google"] = {
        "APPS": [
            {
                "client_id": GOOGLE_DRIVE["CLIENT_ID"],
                "secret": GOOGLE_DRIVE["CLIENT_SECRET"],
            }
        ],
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {"access_type": "online"},
    }

# Solid: sign in with any Solid-OIDC provider, and keep kwiz copies in the
# pod. Providers fetch KahDuke's Client ID Document; CLIENT_REGISTRATION
# "auto" uses it on https and dynamic registration elsewhere.
SOLID = {
    "ENABLED": env.bool("SOLID_ENABLED", default=True),
    "DEFAULT_PROVIDER": env("SOLID_DEFAULT_PROVIDER", default="pod.mhciael.com"),
    "CLIENT_REGISTRATION": env("SOLID_CLIENT_REGISTRATION", default="auto"),
}
if SOLID["ENABLED"]:
    # allauth lists a provider only when it has an app; Solid needs no
    # secret, so this one is a placeholder.
    SOCIALACCOUNT_PROVIDERS["solid"] = {
        "APPS": [{"client_id": "solid-oidc", "secret": ""}]
    }


# Internationalization

LANGUAGE_CODE = "en-us"

TIME_ZONE = "America/New_York"

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
# The Dockerfile runs collectstatic into here; WhiteNoise serves it.
STATIC_ROOT = BASE_DIR / "staticfiles"
# Locally there is no collectstatic run, so STATIC_ROOT may not exist yet.
warnings.filterwarnings("ignore", message="No directory at", module="whitenoise.base")


# Email
# Console backend: allauth's verification and reset emails print to the log.

MAILERS = {
    "default": {
        "BACKEND": env(
            "EMAIL_BACKEND",
            default="django.core.mail.backends.console.EmailBackend",
        ),
    },
}


# With DEBUG=False, Django sends 500 tracebacks only to mail_admins, so
# `docker compose logs` shows the request and no error. This prints them.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}

# The repo, branch and folder picker on the "Link a repo" form.
GITHUB_PICKER = {
    "TOKEN": "repos.picker.token_for",
    "REPOS": "repos.picker.repos_for",
    "USER_AGENT": "KahDuke",
}
