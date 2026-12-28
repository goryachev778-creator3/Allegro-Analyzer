"""Isolated commercial storage. No access to operator/legacy analysis.

Identity is derived from Streamlit-verified OIDC claims, never from form input.
The deployment must use a separate database and a restricted Postgres role.
This module is not intended for direct client access.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re

from analyzer import INPUTS, NUMERIC

MAX_DOCUMENT_BYTES = 2_000_000
DOC_KEY = "default"


class CommercialStorageError(RuntimeError):
    """Sanitized failure; do not reveal DB credentials or raw SQL errors."""


def tenant_from_claims(claims) -> str:
    """OIDC issuer and stable subject. No email (can change or be unverified)."""
    issuer = str(claims.get("iss") or "").strip()
    subject = str(claims.get("sub") or "").strip()
    if not issuer.startswith("https://") or not subject or len(subject) > 1024:
        raise CommercialStorageError("Проверенная учётная запись недоступна.")
    return hashlib.sha256((issuer + "\x00" + subject).encode("utf-8")).hexdigest()


def commercial_database_url() -> str:
    value = os.getenv("COMMERCIAL_DATABASE_URL")
    if not value:
        try:
            import streamlit as st
            value = st.secrets.get("COMMERCIAL_DATABASE_URL")
        except (FileNotFoundError, KeyError):
            value = None
    if not value:
        raise CommercialStorageError("Коммерческая база ещё не настроена.")
    # An explicitly present legacy URL can never be reused.
    old = os.getenv("ALLEGRO_DATABASE_URL")
    try:
        import streamlit as st
        old = old or st.secrets.get("ALLEGRO_DATABASE_URL")
    except (FileNotFoundError, KeyError, ImportError):
        pass
    if old:
        # Distinct credentials/query parameters can still point to the SAME physical DB.
        # Compare host/port/database, not passwords or raw URL equality.
        try:
            from psycopg.conninfo import conninfo_to_dict
            commercial = conninfo_to_dict(value)
            private = conninfo_to_dict(str(old))
            def target(config):
                return (
                    (config.get("host") or "").lower().rstrip("."),
                    str(config.get("port") or "5432"),
                    str(config.get("dbname") or config.get("database") or ""),
                )
            if target(commercial) == target(private):
                raise CommercialStorageError("Коммерческая база должна быть отдельной от личной.")
        except CommercialStorageError:
            raise
        except Exception:
            raise CommercialStorageError("Невозможно подтвердить разделение баз данных.") from None
    return value


EXPECTED_DATABASE = "allegro_saas"
EXPECTED_ROLE = "allegro_saas_app"
NEON_HOST = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+\.neon\.tech\Z")
# Existing PostgreSQL 16/18 catalog deparsers render the migration expression
# with text casts and surrounding parentheses. Accept only the exact policy.
TENANT_EXPRESSIONS = frozenset({
    "(tenant_key = NULLIF(current_setting('app.commercial_tenant'::text, true), ''::text))",
    "tenant_key = NULLIF(current_setting('app.commercial_tenant', true), '')",
    "(tenant_key = NULLIF(current_setting('app.commercial_tenant', true), ''))",
    "tenant_key = NULLIF(current_setting('app.commercial_tenant'::text, true), ''::text)",
})


def expected_commercial_host():
    value = os.getenv("COMMERCIAL_EXPECTED_HOST")
    if not value:
        try:
            import streamlit as st
            value = st.secrets.get("COMMERCIAL_EXPECTED_HOST")
        except (FileNotFoundError, KeyError, ImportError):
            value = None
    if not isinstance(value, str) or not NEON_HOST.fullmatch(value):
        raise CommercialStorageError("Nie skonfigurowano zatwierdzonego hosta bazy komercyjnej.")
    return value


def deployment_connection_settings(dsn, expected_host):
    """Fail closed before sending credentials or connecting to any host."""
    from psycopg.conninfo import conninfo_to_dict
    try:
        # Reject inherited libpq settings rather than allow them to override
        # routing, role, TLS or authentication. CI uses explicit local fixtures.
        if any(name.startswith("PG") for name in os.environ):
            raise CommercialStorageError("Usuń dodatkowe zmienne PG* z konfiguracji wdrożenia.")
        settings = conninfo_to_dict(dsn)
        allowed = {"host", "port", "dbname", "user", "password",
                   "sslmode", "sslrootcert", "channel_binding"}
        if (not isinstance(expected_host, str) or not NEON_HOST.fullmatch(expected_host)
                or set(settings) - allowed
                or settings.get("host") != expected_host
                or settings.get("port", "5432") != "5432"
                or settings.get("dbname") != EXPECTED_DATABASE
                or settings.get("user") != EXPECTED_ROLE
                or not settings.get("password")):
            raise CommercialStorageError("Nieprawidłowy cel połączenia z bazą komercyjną.")
        if settings.get("sslmode") != "verify-full" or settings.get("channel_binding") != "require":
            raise CommercialStorageError("Wymagane są verify-full i channel_binding=require.")
        # libpq system trust uses the platform public CA store. An explicit
        # root file can be configured when a trusted deployment requires it.
        settings.setdefault("sslrootcert", "system")
        return dict(settings, connect_timeout=8)
    except CommercialStorageError:
        raise
    except Exception:
        raise CommercialStorageError("Nieprawidłowa konfiguracja bazy komercyjnej.") from None


def _open_connection():
    import psycopg
    try:
        settings = deployment_connection_settings(commercial_database_url(), expected_commercial_host())
        return psycopg.connect(**settings)
    except CommercialStorageError:
        raise
    except Exception:
        raise CommercialStorageError("Nie udało się połączyć z bazą komercyjną.") from None


def verify_runtime_permissions(db):
    """Fail closed before ANY tenant read/write, in the same transaction."""
    row = db.execute(
        """SELECT r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb,
                  r.rolreplication, r.rolcanlogin,
                  (SELECT count(*) FROM pg_auth_members m WHERE m.member=r.oid),
                  t.relrowsecurity, t.relforcerowsecurity, t.relowner = r.oid,
                  has_schema_privilege(current_user, 'public', 'USAGE'),
                  has_schema_privilege(current_user, 'public', 'CREATE'),
                  has_table_privilege(r.oid,t.oid,'SELECT'),
                  has_table_privilege(r.oid,t.oid,'INSERT'),
                  has_table_privilege(r.oid,t.oid,'UPDATE'),
                  has_table_privilege(r.oid,t.oid,'DELETE'),
                  has_table_privilege(r.oid,t.oid,'TRUNCATE'),
                  has_table_privilege(r.oid,t.oid,'TRIGGER'),
                  has_table_privilege(r.oid,t.oid,'REFERENCES')
           FROM pg_roles r
           JOIN pg_class t ON t.oid=to_regclass('public.commercial_customer_documents')
           WHERE r.rolname=current_user"""
    ).fetchone()
    if row != (False, False, False, False, False, True, 0,
               True, True, False, True, False,
               True, True, True, True, False, False, False):
        raise CommercialStorageError("Niepotwierdzone uprawnienia roli lub RLS. Dostęp wstrzymany.")
    policies = db.execute(
        """SELECT policyname, permissive, cmd, roles::text[], qual, with_check
           FROM pg_policies
           WHERE schemaname='public' AND tablename='commercial_customer_documents'"""
    ).fetchall()
    if len(policies) != 1:
        raise CommercialStorageError("Niepotwierdzona polityka izolacji. Dostęp wstrzymany.")
    name, permissive, command, roles, predicate, check = policies[0]
    if ((name, permissive, command, list(roles or ()))
            != ("commercial_documents_tenant_policy", "PERMISSIVE", "ALL", ["public"])
            or predicate not in TENANT_EXPRESSIONS or check not in TENANT_EXPRESSIONS):
        raise CommercialStorageError("Niepotwierdzona polityka izolacji. Dostęp wstrzymany.")


def _scoped(db, tenant_key):
    """Must run inside the SAME transaction as subsequent SQL."""
    if len(tenant_key) != 64 or any(c not in "0123456789abcdef" for c in tenant_key):
        raise CommercialStorageError("Nieprawidłowy identyfikator klienta.")
    verify_runtime_permissions(db)
    db.execute("SELECT set_config('app.commercial_tenant', %s, true)", (tenant_key,))


def load_document(tenant_key: str):
    try:
        with _open_connection() as db:
            _scoped(db, tenant_key)
            row = db.execute(
                """SELECT payload, revision FROM public.commercial_customer_documents
                   WHERE tenant_key = %s AND document_key = %s""",
                (tenant_key, DOC_KEY),
            ).fetchone()
            return (row[0], row[1]) if row else (None, None)
    except CommercialStorageError:
        raise
    except Exception:
        raise CommercialStorageError("Данные клиента не удалось загрузить.") from None


def validate_customer_rows(rows):
    """Reject malformed/oversized customer data BEFORE opening a connection.

    Partial records from old snapshots are accepted, but unknown fields and
    unsafe values are rejected. This is a server-side boundary, not just UI.
    """
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5000:
        raise CommercialStorageError("Некорректная таблица товаров.")
    allowed = set(INPUTS)
    for record in rows:
        if not isinstance(record, dict) or set(record) - allowed:
            raise CommercialStorageError("Некорректные поля таблицы товаров.")
        product = record.get("Товар")
        if not isinstance(product, str) or not product.strip() or len(product) > 500:
            raise CommercialStorageError("Некорректное название товара.")
        sku = record.get("SKU", "")
        if sku is not None and (not isinstance(sku, str) or len(sku) > 200):
            raise CommercialStorageError("Некорректный SKU.")
        for col in NUMERIC:
            value = record.get(col, 0)
            if value is None or value == "":
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise CommercialStorageError("Некорректная сумма или комиссия.")
            amount = float(value)
            if not math.isfinite(amount) or amount < 0 or amount > 1_000_000_000:
                raise CommercialStorageError("Недопустимая сумма в таблице.")
            if col in ("Комиссия %", "Пошлина %") and amount > 100:
                raise CommercialStorageError("Процент выходит за допустимые пределы.")
    return rows


def save_document(tenant_key: str, rows: list[dict], expected_revision):
    """Optimistic CAS: first save requires None, subsequent writes exact revision."""
    validate_customer_rows(rows)
    payload = json.dumps(rows, ensure_ascii=False, allow_nan=False)
    if len(payload.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise CommercialStorageError("Слишком большой объём данных.")
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 1):
        raise CommercialStorageError("Неверная версия документа.")
    try:
        with _open_connection() as db:
            _scoped(db, tenant_key)
            if expected_revision is None:
                result = db.execute(
                    """INSERT INTO public.commercial_customer_documents
                        (tenant_key, document_key, payload)
                       VALUES (%s, %s, %s::jsonb)
                       ON CONFLICT DO NOTHING RETURNING revision""",
                    (tenant_key, DOC_KEY, payload),
                ).fetchone()
            else:
                result = db.execute(
                    """UPDATE public.commercial_customer_documents
                       SET payload = %s::jsonb, revision = revision + 1,
                           updated_at = now()
                       WHERE tenant_key = %s AND document_key = %s
                         AND revision = %s
                       RETURNING revision""",
                    (payload, tenant_key, DOC_KEY, expected_revision),
                ).fetchone()
            if result is None:
                raise CommercialStorageError("Данные изменились в другой сессии. Обновите страницу.")
            return result[0]
    except CommercialStorageError:
        raise
    except (TypeError, ValueError):
        raise CommercialStorageError("Недопустимые значения таблицы.") from None
    except Exception:
        raise CommercialStorageError("Не удалось сохранить данные клиента.") from None


def clear_document(tenant_key: str, expected_revision: int) -> int:
    """Empty only the current customer's catalog, preserving its revision chain.

    Keep an empty document rather than deleting the row: a later first save must
    not reuse revision 1 and accidentally accept a stale pre-clear writer.
    This does not delete the OIDC account or historic database backups.
    """
    if type(expected_revision) is not int or expected_revision < 1:
        raise CommercialStorageError("Nieprawidłowa wersja katalogu.")
    try:
        with _open_connection() as db:
            _scoped(db, tenant_key)
            result = db.execute(
                """UPDATE public.commercial_customer_documents
                   SET payload = '[]'::jsonb, revision = revision + 1,
                       updated_at = now()
                   WHERE tenant_key = %s AND document_key = %s
                     AND revision = %s
                   RETURNING revision""",
                (tenant_key, DOC_KEY, expected_revision),
            ).fetchone()
            if result is None:
                raise CommercialStorageError("Katalog został zmieniony w innej sesji.")
            return result[0]
    except CommercialStorageError:
        raise
    except Exception:
        raise CommercialStorageError("Nie udało się wyczyścić katalogu.") from None
