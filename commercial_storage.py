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


def _open_connection():
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    try:
        settings = conninfo_to_dict(commercial_database_url())
        if settings.get("sslmode") in ("disable", "allow", "prefer"):
            raise CommercialStorageError("Небезопасное подключение запрещено.")
        settings.setdefault("sslmode", "verify-full")
        if settings["sslmode"] not in ("require", "verify-ca", "verify-full"):
            raise CommercialStorageError("Для подключения требуется TLS.")
        return psycopg.connect(**settings, connect_timeout=8)
    except CommercialStorageError:
        raise
    except Exception:
        raise CommercialStorageError("Не удалось подключиться к коммерческой базе.") from None


def _scoped(db, tenant_key):
    """Must run inside the SAME transaction as subsequent SQL."""
    if len(tenant_key) != 64 or any(c not in "0123456789abcdef" for c in tenant_key):
        raise CommercialStorageError("Недействительный идентификатор клиента.")
    # Owners with BYPASSRLS must NEVER be used in a customer app.
    role = db.execute(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    if not role or role[0] or role[1]:
        raise CommercialStorageError("Роль базы не имеет нужной изоляции.")
    # The table must have forced RLS: fail closed if migration was not applied.
    policy = db.execute(
        """SELECT relrowsecurity, relforcerowsecurity
           FROM pg_class WHERE oid = to_regclass('public.commercial_customer_documents')"""
    ).fetchone()
    if not policy or not all(policy):
        raise CommercialStorageError("Защита таблицы клиентов не настроена.")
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
