import sqlite3
import subprocess
import sys

import pytest
from django.core.exceptions import ImproperlyConfigured

from bills.checks import sqlite_runtime_check
from bills.db.backends.sqlite3.base import DatabaseWrapper
from house_bills import server
from house_bills.runtime import wal_runtime_is_fixed
from tools import check_runtime, runtime_pins


@pytest.mark.parametrize("mismatch", [None, "python", "pdfplumber"])
def test_runtime_pins_follow_dependency_updates_and_reject_mismatches(
    monkeypatch, tmp_path, mismatch
):
    lockfile = tmp_path / "uv.lock"
    lockfile.write_text('[[package]]\nname = "pdfplumber"\nversion = "0.11.11"\n', encoding="utf-8")
    pins_path = tmp_path / "runtime-pins.json"
    monkeypatch.setattr(runtime_pins.platform, "python_version", lambda: "3.14.11")
    runtime_pins.write_runtime_pins(lockfile, pins_path)
    monkeypatch.setattr(check_runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(check_runtime.pdfplumber, "__version__", "0.11.11")
    if mismatch == "python":
        monkeypatch.setattr(check_runtime.platform, "python_version", lambda: "3.14.10")
    elif mismatch == "pdfplumber":
        monkeypatch.setattr(check_runtime.pdfplumber, "__version__", "0.11.10")
    if mismatch:
        with pytest.raises(AssertionError):
            check_runtime.check_runtime(pins_path)
    else:
        check_runtime.check_runtime(pins_path)


@pytest.mark.parametrize(
    ("version", "fixed"),
    [
        ((3, 44, 5), False),
        ((3, 44, 6), True),
        ((3, 45, 0), False),
        ((3, 50, 6), False),
        ((3, 50, 7), True),
        ((3, 51, 0), False),
        ((3, 51, 2), False),
        ((3, 51, 3), True),
        ((3, 52, 0), True),
    ],
)
def test_wal_runtime_policy_includes_only_fixed_backports(version, fixed):
    assert wal_runtime_is_fixed(version) is fixed


def test_unsafe_linked_sqlite_is_reported_and_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 51, 2))
    assert [issue.id for issue in sqlite_runtime_check(None)] == ["bills.E001"]
    backend = DatabaseWrapper({"NAME": tmp_path / "unsafe.sqlite3"})
    with pytest.raises(ImproperlyConfigured, match="WAL-reset fix"):
        backend.get_new_connection({"database": str(tmp_path / "unsafe.sqlite3")})
    assert not (tmp_path / "unsafe.sqlite3").exists()


def test_proxy_trust_names_the_proxy_and_accepts_forwarded_scheme_and_address(settings):
    options = server.server_options()
    assert options["threads"] == 2
    assert options["clear_untrusted_proxy_headers"] is True
    assert "trusted_proxy" not in options
    settings.HOUSE_BILLS_TRUSTED_PROXY = "*"
    options = server.server_options()
    assert options["trusted_proxy"] == "*"
    assert options["trusted_proxy_headers"] == {"x-forwarded-for", "x-forwarded-proto"}
    settings.HOUSE_BILLS_TRUSTED_PROXY = "172.20.0.4"
    options = server.server_options()
    assert options["trusted_proxy"] == "172.20.0.4"


@pytest.mark.parametrize("upload_limit", [64 * 1024, 20 * 1024 * 1024])
def test_server_request_limit_covers_reviews_and_pdf_uploads(settings, upload_limit):
    settings.MAX_UPLOAD_REQUEST_BYTES = upload_limit
    assert server.server_options()["max_request_body_size"] == max(
        upload_limit, settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    )


@pytest.mark.django_db(transaction=True)
def test_startup_guard_detects_current_missing_and_pending_schema(monkeypatch, tmp_path):
    from django.db import connection

    server.assert_current_schema()
    connection.close()
    monkeypatch.setitem(connection.settings_dict, "NAME", tmp_path / "fresh.sqlite3")
    with pytest.raises(ImproperlyConfigured, match="does not exist"):
        server.assert_current_schema()
    assert not (tmp_path / "fresh.sqlite3").exists()
    (tmp_path / "fresh.sqlite3").touch()
    try:
        with pytest.raises(ImproperlyConfigured, match="pending migrations"):
            server.assert_current_schema()
    finally:
        connection.close()


def test_startup_migration_lock_timeout_prevents_serving(monkeypatch, tmp_path, settings):
    from django.db import connection
    from filelock import FileLock

    monkeypatch.setitem(connection.settings_dict, "NAME", tmp_path / "locked.sqlite3")
    settings.MIGRATION_LOCK_TIMEOUT = 0
    with FileLock(tmp_path / ".migrate.lock"):
        with pytest.raises(ImproperlyConfigured, match="Timed out"):
            server.migrate_on_start()
    assert not (tmp_path / "locked.sqlite3").exists()


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("HOUSE_BILLS_SECRET_KEY", "short", "random HOUSE_BILLS_SECRET_KEY"),
        ("HOUSE_BILLS_SECRET_KEY", "REPLACE" + "x" * 60, "random HOUSE_BILLS_SECRET_KEY"),
        ("HOUSE_BILLS_ALLOWED_HOSTS", "", "explicit HOUSE_BILLS_ALLOWED_HOSTS"),
        ("HOUSE_BILLS_ALLOWED_HOSTS", "*.invalid", "explicit HOUSE_BILLS_ALLOWED_HOSTS"),
        ("HOUSE_BILLS_ALLOWED_HOSTS", "https://bills.invalid", "without schemes"),
        ("HOUSE_BILLS_DATA_DIR", "", "absolute, private host-local"),
        ("HOUSE_BILLS_DATA_DIR", "relative", "absolute, private host-local"),
        ("HOUSE_BILLS_CSRF_TRUSTED_ORIGINS", "http://bills.invalid", "exact HTTPS"),
    ],
)
def test_production_refuses_invalid_installation_configuration(
    monkeypatch, tmp_path, name, value, message
):
    monkeypatch.delenv("HOUSE_BILLS_PARSER_PLUGINS", raising=False)
    monkeypatch.delenv("HOUSE_BILLS_PARSER_PLUGINS_FILE", raising=False)
    monkeypatch.setenv("HOUSE_BILLS_SECRET_KEY", "synthetic-production-test-key-" * 3)
    monkeypatch.setenv("HOUSE_BILLS_ALLOWED_HOSTS", "bills.invalid")
    monkeypatch.setenv("HOUSE_BILLS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HOUSE_BILLS_CSRF_TRUSTED_ORIGINS", "https://bills.invalid")
    monkeypatch.setenv("HOUSE_BILLS_TRUSTED_PROXY", "")
    monkeypatch.setenv(name, value)
    result = subprocess.run(
        [sys.executable, "-c", "import house_bills.settings.production"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert message in result.stderr


def production_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("HOUSE_BILLS_PARSER_PLUGINS", raising=False)
    monkeypatch.delenv("HOUSE_BILLS_PARSER_PLUGINS_FILE", raising=False)
    monkeypatch.delenv("HOUSE_BILLS_SECRET_KEY", raising=False)
    monkeypatch.delenv("HOUSE_BILLS_SECRET_KEY_FILE", raising=False)
    monkeypatch.setenv("HOUSE_BILLS_ALLOWED_HOSTS", "bills.invalid")
    monkeypatch.setenv("HOUSE_BILLS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HOUSE_BILLS_CSRF_TRUSTED_ORIGINS", "https://bills.invalid")
    monkeypatch.setenv("HOUSE_BILLS_TRUSTED_PROXY", "")
    monkeypatch.delenv("HOUSE_BILLS_TRUSTED_PROXY_FILE", raising=False)


def import_production_settings():
    return subprocess.run(
        [sys.executable, "-c", "import house_bills.settings.production"],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_production_reads_the_secret_key_from_a_file(monkeypatch, tmp_path):
    secret = tmp_path / "secret-key"
    secret.write_text("synthetic-production-file-key-" * 3, encoding="utf-8")
    production_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("HOUSE_BILLS_SECRET_KEY_FILE", str(secret))

    result = import_production_settings()

    assert result.returncode == 0, result.stderr


def test_production_reports_an_unreadable_secret_file(monkeypatch, tmp_path):
    production_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("HOUSE_BILLS_SECRET_KEY_FILE", str(tmp_path / "missing-key"))

    result = import_production_settings()

    assert result.returncode != 0
    assert "Read HOUSE_BILLS_SECRET_KEY_FILE" in result.stderr


@pytest.mark.parametrize("proxy_source", [None, "environment", "file"])
def test_production_shares_resolved_proxy_with_waitress(monkeypatch, tmp_path, proxy_source):
    production_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "house_bills.settings.production")
    monkeypatch.setenv("HOUSE_BILLS_SECRET_KEY", "synthetic-production-test-key-" * 3)
    proxy = "172.20.0.4"
    if proxy_source == "file":
        proxy_file = tmp_path / "trusted-proxy"
        proxy_file.write_text(f"{proxy}\n", encoding="utf-8")
        monkeypatch.setenv("HOUSE_BILLS_TRUSTED_PROXY_FILE", str(proxy_file))
    elif proxy_source == "environment":
        monkeypatch.setenv("HOUSE_BILLS_TRUSTED_PROXY", proxy)

    snippet = (
        "from django.conf import settings\n"
        "from house_bills.server import server_options\n"
        "print(settings.SECURE_PROXY_SSL_HEADER)\n"
        "print(server_options().get('trusted_proxy'))"
    )
    result = subprocess.run(
        [sys.executable, "-c", snippet], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    expected = ["('HTTP_X_FORWARDED_PROTO', 'https')", proxy] if proxy_source else ["None", "None"]
    assert result.stdout.splitlines() == expected
