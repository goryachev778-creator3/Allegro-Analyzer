"""Read-only readiness checks for a NEW commercial staging PostgreSQL.

Never run migrations or use the private analysis database here. In deployments,
run with only COMMERCIAL_DATABASE_URL for a restricted application DB role.

Usage:
    python commercial_preflight.py
"""
from __future__ import annotations

from commercial_storage import CommercialStorageError, _open_connection


class PreflightError(RuntimeError):
    """Human-readable, sanitized deployment blocker."""


def check_staging_database(connection_factory=_open_connection):
    """Validate tenant storage and app-role permissions, without writing data."""
    try:
        with connection_factory() as db:
            db.execute("SET TRANSACTION READ ONLY")
            row = db.execute(
                """SELECT
                    r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb,
                    r.rolreplication,
                    t.relrowsecurity, t.relforcerowsecurity, t.relowner = r.oid,
                    has_schema_privilege(current_user, 'public', 'USAGE'),
                    has_schema_privilege(current_user, 'public', 'CREATE'),
                    has_table_privilege(current_user,
                        'public.commercial_customer_documents', 'SELECT'),
                    has_table_privilege(current_user,
                        'public.commercial_customer_documents', 'INSERT'),
                    has_table_privilege(current_user,
                        'public.commercial_customer_documents', 'UPDATE'),
                    has_table_privilege(current_user,
                        'public.commercial_customer_documents', 'DELETE'),
                    (SELECT count(*) FROM pg_policies p
                     WHERE p.schemaname = 'public'
                       AND p.tablename = 'commercial_customer_documents'),
                    (SELECT count(*) FROM pg_policies p
                     WHERE p.schemaname = 'public'
                       AND p.tablename = 'commercial_customer_documents'
                       AND p.policyname = 'commercial_documents_tenant_policy'
                       AND p.cmd = 'ALL'
                       AND 'public' = ANY(p.roles)
                       AND p.qual LIKE '%app.commercial_tenant%'
                       AND p.qual LIKE '%tenant_key%'
                       AND p.with_check LIKE '%app.commercial_tenant%'
                       AND p.with_check LIKE '%tenant_key%')
                FROM pg_roles r
                JOIN pg_class t
                  ON t.oid = to_regclass('public.commercial_customer_documents')
                WHERE r.rolname = current_user"""
            ).fetchone()
        if row is None:
            raise PreflightError("Отсутствует коммерческая таблица или роль пользователя базы.")
        (superuser, bypass, create_role, create_db, replication, rls, force_rls,
         owner, schema_usage, schema_create, select, insert, update, delete,
         policy_total, policy_tenant) = row
        if superuser or bypass or create_role or create_db or replication or owner or schema_create:
            raise PreflightError("У приложения избыточные права базы. Нужна отдельная ограниченная роль.")
        if not (rls and force_rls):
            raise PreflightError("Не включены RLS и FORCE RLS для таблицы клиентов.")
        if not all((schema_usage, select, insert, update, delete)):
            raise PreflightError("Недостаточно прав для работы приложения с таблицей клиентов.")
        if policy_total != 1 or policy_tenant != 1:
            raise PreflightError("Политика изоляции клиентов отсутствует, изменена или существуют дополнительные политики.")
        return {"database": "OK", "restricted_role": "OK", "tenant_rls": "OK", "permissions": "OK"}
    except (PreflightError, CommercialStorageError):
        raise
    except Exception:
        raise PreflightError("Не удалось проверить коммерческую базу. Проверьте конфигурацию и доступ.") from None


def main():
    try:
        result = check_staging_database()
    except (PreflightError, CommercialStorageError) as exc:
        print("BLOCKED: " + str(exc))
        return 1
    print("READY: " + ", ".join(f"{key}={value}" for key, value in result.items()))
    print("Следующий шаг: проверить вход двух реальных OIDC-аккаунтов в отдельном staging-приложении.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
