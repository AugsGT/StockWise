"""Reads configuration from environment variables and the .env file."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Variables already set in the environment take priority over .env.
load_dotenv(BASE_DIR / ".env")


def require(name):
    value = os.environ.get(name, "")
    if not value:
        raise ImproperlyConfigured(f"Set {name} in .env (see .env.example).")
    return value


def optional(name, default):
    return os.environ.get(name, "").strip() or default


def flag(name):
    return os.environ.get(name, "false").strip().lower() == "true"


def comma_list(name):
    value = os.environ.get(name, "")
    return [item.strip() for item in value.split(",") if item.strip()]
