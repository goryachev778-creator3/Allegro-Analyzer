"""Read-only readiness checks for a NEW commercial staging PostgreSQL.

Never run migrations or use the private analysis database here. In deployments,
run with only COMMERCIAL_DATABASE_URL for a restricted application DB role.

Usage:
    python commercial_preflight.py
"""
from __future__ import annotations

from commercial_storage import CommercialStorageError, _open_connection, verify_runtime_permissions


class PreflightError(RuntimeError):
    """Human-readable, sanitized deployment blocker."""


def check_staging_database(connection_factory=_open_connection):
    """Validate tenant storage and app-role permissions, without writing data."""
    try:
        with connection_factory() as db:
            db.execute("SET TRANSACTION READ ONLY")
            verify_runtime_permissions(db)
        return {"database": "OK", "restricted_role": "OK", "tenant_rls": "OK", "permissions": "OK"}
    except CommercialStorageError as exc:
        raise PreflightError(str(exc)) from None
    except PreflightError:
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
