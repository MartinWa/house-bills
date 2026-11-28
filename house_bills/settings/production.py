"""Private HTTPS deployment; require explicit installation configuration."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import DATA_DIR, PARSER_PLUGINS_VALUE, env_list, env_text

SECRET_KEY = env_text("HOUSE_BILLS_SECRET_KEY")
ALLOWED_HOSTS = env_list("HOUSE_BILLS_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env_list("HOUSE_BILLS_CSRF_TRUSTED_ORIGINS")
if len(SECRET_KEY) < 50 or SECRET_KEY.startswith("REPLACE"):
    raise ImproperlyConfigured(
        "Set a random HOUSE_BILLS_SECRET_KEY of at least 50 characters, or point "
        "HOUSE_BILLS_SECRET_KEY_FILE at a Docker or Podman secret."
    )
if not ALLOWED_HOSTS or any("*" in host or "://" in host for host in ALLOWED_HOSTS):
    raise ImproperlyConfigured(
        "Set explicit HOUSE_BILLS_ALLOWED_HOSTS without schemes or wildcards."
    )
if not os.environ.get("HOUSE_BILLS_DATA_DIR") or not DATA_DIR.is_absolute():
    raise ImproperlyConfigured("Set HOUSE_BILLS_DATA_DIR to absolute, private host-local storage.")
if PARSER_PLUGINS_VALUE and not Path(PARSER_PLUGINS_VALUE).is_absolute():
    raise ImproperlyConfigured("Set HOUSE_BILLS_PARSER_PLUGINS to an absolute host path.")
if any(not origin.startswith("https://") or "*" in origin for origin in CSRF_TRUSTED_ORIGINS):
    raise ImproperlyConfigured("HOUSE_BILLS_CSRF_TRUSTED_ORIGINS must contain exact HTTPS origins.")
DEBUG = False
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
HOUSE_BILLS_TRUSTED_PROXY = env_text("HOUSE_BILLS_TRUSTED_PROXY")


def proxy_ssl_header(trusted_proxy: str) -> tuple[str, str] | None:
    return ("HTTP_X_FORWARDED_PROTO", "https") if trusted_proxy.strip() else None


SECURE_PROXY_SSL_HEADER = proxy_ssl_header(HOUSE_BILLS_TRUSTED_PROXY)
