# LarpManager - https://larpmanager.com
# Copyright (C) 2025 Scanagatta Mauro
#
# This file is part of LarpManager and is dual-licensed:
#
# 1. Under the terms of the GNU Affero General Public License (AGPL) version 3,
#    as published by the Free Software Foundation. You may use, modify, and
#    distribute this file under those terms.
#
# 2. Under a commercial license, allowing use in closed-source or proprietary
#    environments without the obligations of the AGPL.
#
# If you have obtained this file under the AGPL, and you make it available over
# a network, you must also make the complete source code available under the same license.
#
# For more information or to purchase a commercial license, contact:
# commercial@larpmanager.com
#
# SPDX-License-Identifier: AGPL-3.0-or-later OR Proprietary

"""Pytest configuration and fixtures for LarpManager test suite."""

import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Generator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings, settings as django_settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test.utils import ContextList
from playwright.sync_api import Browser, BrowserContext, Dialog, Page, Response
from pytest_django.fixtures import Settings as SettingsWrapper

from larpmanager.models.access import AssociationRole
from larpmanager.models.association import Association, AssociationSkin

logging.getLogger("faker.factory").setLevel(logging.ERROR)
logging.getLogger("faker.providers").setLevel(logging.ERROR)

# Track database initialization state per worker
_DB_INITIALIZED = {}
_DB_SCHEMA_CHECKED = {}


@pytest.fixture(autouse=True, scope="session")
def _env_for_tests() -> None:
    os.environ.setdefault("PYTHONHASHSEED", "0")
    os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")


@pytest.fixture(autouse=True, scope="session")
def _copy_test_media() -> None:
    """Copy test media fixtures to MEDIA_ROOT so image files resolve during tests."""
    src = Path(__file__).parent / "larpmanager" / "tests" / "media"
    dst = Path(django_settings.MEDIA_ROOT)
    if src.exists():
        shutil.copytree(src, dst, dirs_exist_ok=True)


@pytest.fixture(autouse=True)
def _email_backend(settings: SettingsWrapper) -> None:
    settings.MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}


@pytest.fixture(autouse=True)
def _cache_isolation(settings: SettingsWrapper) -> None:
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "unique-for-pytest",
        }
    }
    cache.clear()


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo) -> Generator[None, Any, None]:  # noqa: ARG001
    """Hook to capture test results and make them available to fixtures."""
    outcome = yield
    rep = outcome.get_result()

    # Store test result in the item for fixture access
    setattr(item, f"rep_{rep.when}", rep)


def _save_screenshot(page: Page, base_filename: str, screenshot_dir: Path) -> None:
    """Save screenshot of the page."""
    screenshot_path = screenshot_dir / f"{base_filename}.png"
    logger = logging.getLogger(__name__)
    try:
        page.screenshot(path=str(screenshot_path))
        logger.info("Screenshot saved: %s", screenshot_path)
    except (OSError, RuntimeError) as e:
        logger.warning("Failed to save screenshot: %s", e)


def _save_html_content(page: Page, base_filename: str, screenshot_dir: Path) -> None:
    """Save HTML content of the page."""
    html_path = screenshot_dir / f"{base_filename}.html"
    logger = logging.getLogger(__name__)
    try:
        html_content = page.content()
        html_path.write_text(html_content, encoding="utf-8")
        logger.info("HTML content saved: %s", html_path)
    except (OSError, RuntimeError) as e:
        logger.warning("Failed to save HTML content: %s", e)


def _save_video(video_obj: Any, base_filename: str, screenshot_dir: Path) -> None:
    """Move and save the video recording."""
    logger = logging.getLogger(__name__)
    try:
        video_path = video_obj.path()
        if video_path and Path(video_path).exists():
            video_dest = screenshot_dir / f"{base_filename}.webm"
            Path(video_path).rename(video_dest)
            logger.info("Video saved: %s", video_dest)
    except (OSError, RuntimeError) as e:
        logger.warning("Failed to save video: %s", e)


def _capture_test_artifacts(
    request: pytest.FixtureRequest,
    page: Page,
    *,
    headed: bool,  # noqa: ARG001
    video_dir: Path | None,
) -> Any:
    """Capture screenshot, HTML and video if test failed.

    Returns video object if available and test failed, None otherwise.
    """
    if not (hasattr(request.node, "rep_call") and request.node.rep_call.failed):
        return None

    screenshot_dir = Path(__file__).parent / "test_screenshots"
    screenshot_dir.mkdir(mode=0o770, exist_ok=True)

    # Generate filename with timestamp and test name
    timestamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    test_name = request.node.name
    base_filename = f"{timestamp}_{test_name}"

    # Save screenshot and HTML
    _save_screenshot(page, base_filename, screenshot_dir)
    _save_html_content(page, base_filename, screenshot_dir)

    # Get video object before closing (only if video was recorded)
    video_obj = None
    if video_dir:
        logger = logging.getLogger(__name__)
        try:
            video_obj = page.video
        except (OSError, RuntimeError) as e:
            logger.warning("Failed to get video object: %s", e)

    return (video_obj, base_filename) if video_obj else None


def _is_headed(pytestconfig: pytest.Config) -> bool:
    """Return True if the browser must be visible (--headed or run from PyCharm)."""
    is_pycharm = os.getenv("PYCHARM_HOSTED") == "1" or any(
        "_jb_pytest_runner" in arg or "pycharm" in arg.lower() for arg in sys.argv
    )
    return bool(pytestconfig.getoption("--headed")) or is_pycharm


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict, pytestconfig: pytest.Config) -> dict:
    """Launch options of the browser shared by all the tests of a worker."""
    return {
        **browser_type_launch_args,
        "headless": not _is_headed(pytestconfig),
        "slow_mo": 0,
        "args": ["--disable-popup-blocking"],
    }


@pytest.fixture
def pw_page(
    request: pytest.FixtureRequest,
    pytestconfig: pytest.Config,
    browser: Browser,
    live_server: ContextList,
) -> Generator[tuple[Page, str, BrowserContext], None, None]:
    """Prepares a fresh context and page on the worker browser, for playwright tests."""
    headed = _is_headed(pytestconfig)
    record = os.getenv("RECORD") == "1"

    # Configure video recording (only in headed mode)
    video_dir = None
    if record:
        video_dir = Path(__file__).parent / "test_videos"
        video_dir.mkdir(mode=0o770, exist_ok=True)

    context = browser.new_context(
        storage_state=None,
        viewport={"width": 1280, "height": 800},
        record_video_dir=str(video_dir) if video_dir else None,
        record_video_size={"width": 1280, "height": 800} if video_dir else None,
    )
    page = context.new_page()
    base_url = live_server.url
    timeout = 60000
    page.set_default_timeout(timeout)

    def on_response(response: Response) -> None:
        error_status = 500
        if response.status == error_status:
            msg = f"HTTP 500 su {response.url}"
            raise AssertionError(msg)

    page.on("response", on_response)

    dialog_errors: list[str] = []

    def on_dialog(dialog: Dialog) -> None:
        msg = f"Unexpected dialog [{dialog.type}]: {dialog.message}"
        dialog_errors.append(msg)
        dialog.dismiss()

    page.on("dialog", on_dialog)

    yield page, base_url, context

    # Capture test artifacts if test failed
    video_info = None
    if record:
        video_info = _capture_test_artifacts(request, page, headed=headed, video_dir=video_dir)

    # Close context (this finalizes the video)
    context.close()

    # Save video after context is closed (only if test failed and not in CI)
    if video_info:
        video_obj, base_filename = video_info
        screenshot_dir = Path(__file__).parent / "test_screenshots"
        _save_video(video_obj, base_filename, screenshot_dir)

    # Fail after cleanup if any dialog appeared during the test
    if dialog_errors:
        pytest.fail("Test failed due to unexpected dialogs:\n" + "\n".join(dialog_errors))


_APP_TABLES_QUERY = r"""
    SELECT c.relname
    FROM pg_class c
    JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public'
      AND c.relkind='r'
      AND c.relname NOT LIKE 'django\_%'
      AND c.relname NOT LIKE 'authtoken\_%'
      AND c.relname NOT LIKE 'sessions\_%'
      AND c.relname NOT LIKE 'admin\_%'
    ORDER BY c.relname"""

# Schema holding a copy of the fixture data, restored before each playwright test
_SNAPSHOT_SCHEMA = "lm_test_snapshot"

# Per worker snapshot: (app tables, tables with rows, sequence values)
_SNAPSHOT: dict[str, tuple[list[str], list[str], list[tuple[str, int, bool]]]] = {}


def _app_tables() -> list[str]:
    """Return the names of the application tables."""
    with connection.cursor() as cur:
        cur.execute(_APP_TABLES_QUERY)
        return [row[0] for row in cur.fetchall()]


def _nonempty_tables(tables: list[str]) -> list[str]:
    """Return the tables having at least a row, checked in a single short statement."""
    if not tables:
        return []
    qn = connection.ops.quote_name
    query = " UNION ALL ".join(
        f"SELECT {index} WHERE EXISTS (SELECT 1 FROM public.{qn(table)})"  # noqa: S608
        for index, table in enumerate(tables)
    )
    with connection.cursor() as cur:
        cur.execute(query)
        return [tables[row[0]] for row in cur.fetchall()]


def _app_sequences(tables: list[str]) -> list[tuple[str, int | None]]:
    """Return the sequences owned by the given tables, with their last value (None if never used)."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT format('public.%%I', s.relname), seq.last_value
            FROM pg_class s
            JOIN pg_depend d ON d.objid = s.oid
              AND d.classid = 'pg_class'::regclass
              AND d.refclassid = 'pg_class'::regclass
              AND d.deptype IN ('a', 'i')
            JOIN pg_class t ON t.oid = d.refobjid
            JOIN pg_namespace n ON n.oid = s.relnamespace
            JOIN pg_sequences seq ON seq.schemaname = n.nspname AND seq.sequencename = s.relname
            WHERE s.relkind = 'S' AND n.nspname = 'public' AND t.relname = ANY(%s)
            """,
            [tables],
        )
        return cur.fetchall()


def _truncate_app_tables() -> None:
    """Empty the application tables holding rows, restarting their sequences.

    Only the non empty tables are truncated: locking every table in a single transaction
    exhausts the postgres lock table when many workers run it at the same time.
    """
    tables = _app_tables()
    nonempty = _nonempty_tables(tables)
    with connection.cursor() as cur:
        if nonempty:
            quoted = ", ".join(f"public.{connection.ops.quote_name(table)}" for table in nonempty)
            cur.execute(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE")
        # Sequences of empty tables may have advanced too
        cur.execute(
            "SELECT setval(seq::regclass, 1, false) FROM unnest(%s::text[]) AS s(seq)",
            [[name for name, _last in _app_sequences(tables)]],
        )


def _take_snapshot(worker_id: str) -> None:
    """Copy the fixture data of the application tables, and their sequence values, in the snapshot schema."""
    qn = connection.ops.quote_name
    tables = _app_tables()
    populated = _nonempty_tables(tables)
    with connection.cursor() as cur:
        cur.execute(f"DROP SCHEMA IF EXISTS {_SNAPSHOT_SCHEMA} CASCADE")
        cur.execute(f"CREATE SCHEMA {_SNAPSHOT_SCHEMA}")
        for table in populated:
            cur.execute(f"CREATE TABLE {_SNAPSHOT_SCHEMA}.{qn(table)} AS TABLE public.{qn(table)}")

    sequences = [(name, last or 1, last is not None) for name, last in _app_sequences(tables)]

    _SNAPSHOT[worker_id] = (tables, populated, sequences)


def _restore_snapshot(worker_id: str) -> None:
    """Replace the content of the application tables with the snapshot.

    Only the tables holding rows are emptied, and in the same transaction the snapshot is
    copied back; foreign keys are deferred, so rows can be deleted and inserted in any order.
    """
    tables, populated, sequences = _SNAPSHOT[worker_id]
    qn = connection.ops.quote_name
    statements = [f"DELETE FROM public.{qn(table)}" for table in _nonempty_tables(tables)]  # noqa: S608
    statements.extend(
        f"INSERT INTO public.{qn(table)} SELECT * FROM {_SNAPSHOT_SCHEMA}.{qn(table)}"  # noqa: S608
        for table in populated
    )
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(";\n".join(statements))

    if sequences:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT setval(seq::regclass, val, called) FROM unnest(%s::text[], %s::bigint[], %s::bool[])"
                " AS s(seq, val, called)",
                [[seq[0] for seq in sequences], [seq[1] for seq in sequences], [seq[2] for seq in sequences]],
            )
    cache.clear()


def psql(params: list[str], env: Mapping[str, str]) -> None:
    """Performs a query on the db, surfacing the psql error output on failure."""
    result = subprocess.run(  # noqa: S603
        params, check=False, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, env=env, text=True
    )
    if result.returncode != 0:
        msg = f"psql failed ({result.returncode}): {result.stderr.strip()}"
        raise RuntimeError(msg)


def clean_db(host: str, env: Mapping[str, str], name: str, user: str) -> None:
    """Empty the public schema, without requiring ownership of the schema itself."""
    psql(
        [
            "psql",
            "-U",
            user,
            "-h",
            host,
            "-d",
            name,
            "-c",
            f"""
        CREATE SCHEMA IF NOT EXISTS public;
        DROP OWNED BY {user} CASCADE;
        CREATE SCHEMA IF NOT EXISTS public;
    """,
        ],
        env,
    )


def _database_has_tables() -> bool:
    """Check if database has application tables populated with fixture data."""
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT COUNT(*)
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind = 'r'
              AND c.relname NOT LIKE 'django_%'
        """)
        count = cursor.fetchone()[0]
        if count == 0:
            return False

    return True


def _get_dump_schema_version() -> str | None:
    """Get schema version from test_db.sql dump file marker.

    Returns the migration name from the LARPMANAGER_SCHEMA_VERSION comment
    at the end of the SQL dump, or None if not found.
    """
    sql_path = Path(__file__).parent / "larpmanager" / "tests" / "test_db.sql"
    if not sql_path.exists():
        return None

    try:
        # Read last 500 bytes to find the version marker
        with sql_path.open("rb") as f:
            f.seek(max(0, sql_path.stat().st_size - 500))
            tail = f.read().decode("utf-8", errors="ignore")

        # Look for version marker
        match = re.search(r"-- LARPMANAGER_SCHEMA_VERSION:\s*(\S+)", tail)
        if match:
            return match.group(1)
    except (OSError, UnicodeDecodeError) as e:
        logger = logging.getLogger(__name__)
        logger.debug("Failed to read schema version from dump: %s", e)

    return None


def _get_latest_migration() -> str | None:
    """Get the name of the latest migration file."""
    migrations_dir = Path(__file__).parent / "larpmanager" / "migrations"
    if not migrations_dir.exists():
        return None

    # Get all numbered migration files and sort them
    migration_files = sorted(migrations_dir.glob("[0-9]*.py"))
    if migration_files:
        return migration_files[-1].stem

    return None


def _get_expected_migrations() -> set[str]:
    """Get list of all migration files that should be applied."""
    migrations_dir = Path(__file__).parent / "larpmanager" / "migrations"
    if not migrations_dir.exists():
        return set()

    # Get all migration files (exclude __init__.py and __pycache__)
    migration_files = set()
    for migration_file in migrations_dir.glob("*.py"):
        if migration_file.name != "__init__.py":
            # Remove .py extension to get migration name
            migration_files.add(migration_file.stem)

    return migration_files


def _get_applied_migrations() -> set[str]:
    """Get list of migrations that have been applied to the database."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                SELECT name
                FROM django_migrations
                WHERE app = 'larpmanager'
            """)
            return {row[0] for row in cursor.fetchall()}
    except (OSError, RuntimeError, DatabaseError) as e:
        # If query fails (e.g. django_migrations table missing), return empty set (schema needs reload)
        logger = logging.getLogger(__name__)
        logger.debug("Failed to get applied migrations: %s", e)
        return set()


def _database_has_correct_schema() -> bool:
    """Check if database has all required migrations applied.

    Uses two-tier check:
    1. Fast check: Compare dump schema version marker with latest migration
    2. Full check: Compare all migration files with django_migrations table

    Returns True if all migration files in larpmanager/migrations/ are present
    in the database's django_migrations table.
    """
    # FAST PATH: Check if dump version marker matches latest migration
    # This avoids DB queries if the dump is already up-to-date
    dump_version = _get_dump_schema_version()
    latest_migration = _get_latest_migration()

    if dump_version and latest_migration and dump_version == latest_migration:
        # Dump is up-to-date, assume DB is correct
        return True

    # FULL CHECK: Query database to verify all migrations are applied
    expected_migrations = _get_expected_migrations()
    applied_migrations = _get_applied_migrations()

    # If we couldn't get applied migrations (error/no table), schema is wrong
    if not applied_migrations and expected_migrations:
        return False

    # Check if all expected migrations have been applied
    missing_migrations = expected_migrations - applied_migrations

    if missing_migrations:
        # Log which migrations are missing for debugging
        logger = logging.getLogger(__name__)
        logger.warning(
            "Missing %d migrations. First 5: %s",
            len(missing_migrations),
            sorted(missing_migrations)[:5],
        )
        return False

    return True


def _load_test_db_sql() -> None:
    """Load test database from SQL file."""
    env = os.environ.copy()
    env["PGPASSWORD"] = settings.DATABASES["default"]["PASSWORD"]
    name = settings.DATABASES["default"]["NAME"]
    host = settings.DATABASES["default"].get("HOST") or "localhost"
    user = settings.DATABASES["default"]["USER"]

    sql_path = Path(__file__).parent / "larpmanager" / "tests" / "test_db.sql"

    if not sql_path.exists():
        msg = f"Test database SQL file not found: {sql_path}"
        raise FileNotFoundError(msg)

    # Release the django connection, so it cannot hold locks on the objects being dropped
    connection.close()

    # Clean the database first
    clean_db(host, env, name, user)

    # Load the SQL dump
    psql(["psql", "-v", "ON_ERROR_STOP=1", "-U", user, "-h", host, "-d", name, "-f", str(sql_path)], env)


def _reload_fixtures(worker_id: str) -> None:
    """Reset the application tables to the fixture data.

    The first call of each worker loads the fixtures and takes a snapshot of them,
    the next ones restore the snapshot, which is much faster than reloading the fixtures.
    """
    if worker_id in _SNAPSHOT:
        _restore_snapshot(worker_id)
        return

    _truncate_app_tables()
    call_command("init_db")
    _take_snapshot(worker_id)


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup: Any, django_db_blocker: Any) -> None:  # noqa: ARG001
    """Start each worker session with empty application tables.

    The worker databases are loaded from the dump by create_dbs.sh: unit tests expect empty
    tables, playwright tests load their fixtures anyway. Done at session scope, outside the
    transaction each test is wrapped in.
    """
    with django_db_blocker.unblock():
        if _database_has_tables():
            _truncate_app_tables()


@pytest.fixture(autouse=True)
def _e2e_db_setup(request: pytest.FixtureRequest, django_db_blocker: Any) -> None:
    """Set up database for e2e tests with single database per worker.

    This fixture runs once per worker to ensure the database schema is correct.
    Uses a global flag to avoid reloading the schema multiple times per worker.
    """
    logger = logging.getLogger(__name__)

    # Get worker ID for xdist parallel execution
    worker_id = getattr(request.config, "workerinput", {}).get("workerid", "master")

    with django_db_blocker.unblock():
        # Only check/load schema once per worker
        if worker_id not in _DB_SCHEMA_CHECKED:
            # Log database name for this worker
            db_name = settings.DATABASES["default"]["NAME"]
            logger.info("Using test database: %s", db_name)

            if not _database_has_tables():
                # No tables - load from SQL dump
                _load_test_db_sql()
            elif not _database_has_correct_schema():
                # Tables exist but schema is outdated (missing UUID columns)
                # This can happen with --reuse-db when schema has changed
                _load_test_db_sql()
            _DB_SCHEMA_CHECKED[worker_id] = True

        # For playwright tests, reload fixtures each time
        if "playwright" in str(request.node.fspath):
            _reload_fixtures(worker_id)


@pytest.fixture(autouse=True)
def _ensure_association_skin(db: Any, _e2e_db_setup: Any) -> None:  # noqa: ARG001
    """Ensure default AssociationSkin and AssociationRole exist for tests.

    Depends on _e2e_db_setup to ensure database schema is loaded first.
    """
    if not AssociationSkin.objects.filter(pk=1).exists():
        AssociationSkin.objects.create(pk=1, name="LarpManager", domain="larpmanager.com")

    # Ensure AssociationRole with number=1 exists for all associations
    for association in Association.objects.all():
        if not AssociationRole.objects.filter(association=association, number=1).exists():
            AssociationRole.objects.create(association=association, number=1, name="Executive")
