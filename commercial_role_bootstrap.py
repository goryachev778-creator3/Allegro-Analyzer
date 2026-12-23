"""Configure ONLY the isolated commercial staging database role (local administrator helper).

No psql required. Uses psycopg from requirements.txt.
Never puts credentials in GitHub or browser SQL Editor history.
Only connects after the operator enters a *new staging project* admin URL
in a hidden terminal prompt. The command --apply is required to change a role.

Usage:
    python commercial_role_bootstrap.py            # read-only checks
    python commercial_role_bootstrap.py --apply    # generate, set and test app password

Before using --apply, make sure your Mac is private. The newly generated
password is displayed only once in Terminal; store it in Passwords/Keychain.
Do not paste any passwords, connection URLs, or output containing credentials
into chat, GitHub, screenshots or shell history.
"""
from __future__ import annotations

import argparse
import getpass
import secrets
from urllib.parse import urlsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from commercial_preflight import check_staging_database

EXPECTED_DB = "allegro_saas"
EXPECTED_OWNER = "neondb_owner"
APP_ROLE = "allegro_saas_app"
TABLE = "public.commercial_customer_documents"


class BootstrapBlocked(RuntimeError):
    """Sanitized operator-facing failure."""


def parse_staging_dsn(dsn: str):
    """Fail closed before opening a network connection."""
    try:
        # Keep the entire private owner DSN out of logs/errors.
        options = conninfo_to_dict(dsn)
        parsed = urlsplit(dsn)
        host = (options.get("host") or parsed.hostname or "").lower().rstrip(".")
        name = options.get("dbname") or options.get("database")
        username = options.get("user")
        ssl = options.get("sslmode") or "require"
        if not host.endswith(".neon.tech") or name != EXPECTED_DB or username != EXPECTED_OWNER:
            raise BootstrapBlocked(
                "Только отдельная Neon-база allegro_saas с ролью neondb_owner."
            )
        if ssl in {"disable", "allow", "prefer"}:
            raise BootstrapBlocked("Требуется защищённое соединение TLS.")
        if "password" not in options or not options["password"]:
            raise BootstrapBlocked("Не найден пароль администратора staging.")
        options["sslmode"] = "verify-full"
        options["connect_timeout"] = 8
        return options
    except BootstrapBlocked:
        raise
    except Exception:
        raise BootstrapBlocked("Недопустимый адрес подключения к новой Neon-базе.") from None


def verify_staging_admin(db):
    identity = db.execute("SELECT current_database(), current_user").fetchone()
    if identity != (EXPECTED_DB, EXPECTED_OWNER):
        raise BootstrapBlocked("Подключились не к администратору новой staging-базы.")
    role = db.execute(
        """SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                  rolreplication, rolbypassrls FROM pg_roles WHERE rolname = %s""",
        (APP_ROLE,),
    ).fetchone()
    if role != (True, False, False, False, False, False):
        raise BootstrapBlocked("Роль приложения отсутствует или имеет опасные права.")
    status = db.execute(
        """SELECT t.relrowsecurity, t.relforcerowsecurity, t.relowner = a.oid,
                  has_schema_privilege(%s, 'public', 'CREATE'),
                  has_schema_privilege(%s, 'public', 'USAGE'),
                  has_table_privilege(%s, %s, 'SELECT'),
                  has_table_privilege(%s, %s, 'INSERT'),
                  has_table_privilege(%s, %s, 'UPDATE'),
                  has_table_privilege(%s, %s, 'DELETE')
           FROM pg_class t JOIN pg_roles a ON a.rolname = %s
           WHERE t.oid = to_regclass(%s)""",
        (APP_ROLE, APP_ROLE, APP_ROLE, TABLE, APP_ROLE, TABLE,
         APP_ROLE, TABLE, APP_ROLE, TABLE, APP_ROLE, TABLE),
    ).fetchone()
    if status != (True, True, False, False, True, True, True, True, True):
        raise BootstrapBlocked("Не подтверждены FORCE RLS и минимальные права таблицы.")
    policies = db.execute(
        """SELECT policyname, cmd, roles, qual, with_check
           FROM pg_policies
           WHERE schemaname = 'public' AND tablename = 'commercial_customer_documents'"""
    ).fetchall()
    if len(policies) != 1:
        raise BootstrapBlocked("Политика клиентов отсутствует или найдены дополнительные политики.")
    name, command, roles, predicate, check = policies[0]
    if (name != "commercial_documents_tenant_policy" or command != "ALL"
            or "public" not in roles
            or not predicate or not check
            or any(t not in predicate or t not in check for t in
                   ("tenant_key", "app.commercial_tenant"))):
        raise BootstrapBlocked("Политика изоляции клиентов не соответствует staging.")


def configure(admin_options, apply=False):
    with psycopg.connect(**admin_options) as db:
        verify_staging_admin(db)
        print("OK: отдельная база, ограниченная роль, FORCE RLS, политика и права.")
        if not apply:
            print("Режим проверки. Для установки пароля запусти с --apply.")
            return
        password = secrets.token_urlsafe(36)
        query = sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(APP_ROLE), sql.Literal(password)
        )
        db.execute(query)
        db.commit()

    # Real connection as app role, with fresh credentials; no writes of client data.
    options = dict(admin_options, user=APP_ROLE, password=password)
    try:
        result = check_staging_database(lambda: psycopg.connect(**options))
        if not result or any(v != "OK" for v in result.values()):
            raise BootstrapBlocked("Предварительная проверка приложения не пройдена.")
    except Exception:
        # Do not print the generated secret on a failed check.
        raise BootstrapBlocked(
            "Пароль установлен, но роль не прошла проверку подключения. "
            "Требуется повторная диагностика, не публикуй приложение."
        ) from None
    print("READY: ограниченный пользователь подключается и прошёл проверку.")
    print("Сохрани этот пароль локально в приложении Пароли (Mac):")
    print("Логин: " + APP_ROLE)
    print("Пароль: " + password)
    print("ПАРОЛЬ ВЫВЕДЕН ОДИН РАЗ. НЕ ДЕЛАЙ СКРИНШОТ ЭТОГО ЭКРАНА.")


def main():
    parser = argparse.ArgumentParser(description="Restricted Neon staging role bootstrap")
    parser.add_argument("--apply", action="store_true", help="Generate/set/test application password")
    args = parser.parse_args()
    print("Только новый проект Neon: allegro-saas-test / allegro_saas.")
    print("Адрес подключения будет введён скрыто и не сохранится.")
    dsn = getpass.getpass("Вставь admin DATABASE URL из Neon (ввод скрыт): ")
    try:
        settings = parse_staging_dsn(dsn)
        configure(settings, apply=args.apply)
    except (BootstrapBlocked, psycopg.Error):
        print("BLOCKED: проверка не пройдена. Никаких личных баз не изменяли.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
