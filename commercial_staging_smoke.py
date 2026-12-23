"""Opt-in two-tenant smoke test on the SEPARATE commercial Neon staging DB.

Never run on the private operator database. This script writes only random dummy
documents into commercial_customer_documents and removes them in a finally block.

Run only after adding restricted COMMERCIAL_DATABASE_URL to your local environment:
  COMMERCIAL_STAGING_SMOKE=YES python commercial_staging_smoke.py
"""
from __future__ import annotations

import os
import uuid

import psycopg
from psycopg.conninfo import conninfo_to_dict

from commercial_preflight import check_staging_database
from commercial_storage import (
    CommercialStorageError,
    _open_connection,
    commercial_database_url,
    load_document,
    save_document,
    tenant_from_claims,
)

EXPECTED_DATABASE = "allegro_saas"
EXPECTED_ROLE = "allegro_saas_app"


def _assert_safe_target():
    if os.getenv("COMMERCIAL_STAGING_SMOKE") != "YES":
        raise RuntimeError("BLOCKED: set COMMERCIAL_STAGING_SMOKE=YES explicitly.")
    # No connections or mutations until target verified.
    settings = conninfo_to_dict(commercial_database_url())
    if settings.get("dbname") != EXPECTED_DATABASE or settings.get("user") != EXPECTED_ROLE:
        raise RuntimeError("BLOCKED: staging database/role must be allegro_saas/allegro_saas_app.")
    if settings.get("host") in (None, "", "localhost", "127.0.0.1"):
        raise RuntimeError("BLOCKED: expected a separate hosted staging Neon database.")
    check_staging_database()
    with _open_connection() as db:
        role, database = db.execute("SELECT current_user, current_database()").fetchone()
        if (role, database) != (EXPECTED_ROLE, EXPECTED_DATABASE):
            raise RuntimeError("BLOCKED: connected identity does not match staging.")


def _cleanup(tenant):
    with _open_connection() as db:
        from commercial_storage import _scoped
        _scoped(db, tenant)
        db.execute(
            "DELETE FROM public.commercial_customer_documents WHERE tenant_key = %s",
            (tenant,),
        )


def run():
    _assert_safe_target()
    suffix = uuid.uuid4().hex
    alice = tenant_from_claims({"iss": "https://staging-test.invalid", "sub": "a-" + suffix})
    bob = tenant_from_claims({"iss": "https://staging-test.invalid", "sub": "b-" + suffix})
    assert alice != bob
    print("Target and RLS preflight: OK")
    try:
        assert load_document(alice) == (None, None)
        assert load_document(bob) == (None, None)
        assert save_document(alice, [{"Товар": "STAGING-A-" + suffix}], None) == 1
        assert load_document(bob) == (None, None), "Tenant B can read A's data!"
        assert save_document(bob, [{"Товар": "STAGING-B-" + suffix}], None) == 1
        assert load_document(alice)[0] == [{"Товар": "STAGING-A-" + suffix}]
        assert load_document(bob)[0] == [{"Товар": "STAGING-B-" + suffix}]
        from commercial_storage import _scoped
        with _open_connection() as db:
            _scoped(db, alice)
            assert db.execute(
                "SELECT count(*) FROM public.commercial_customer_documents"
            ).fetchone()[0] == 1
            assert db.execute(
                "UPDATE public.commercial_customer_documents SET revision = 99 WHERE tenant_key = %s",
                (bob,),
            ).rowcount == 0
            assert db.execute(
                "DELETE FROM public.commercial_customer_documents WHERE tenant_key = %s",
                (bob,),
            ).rowcount == 0
        try:
            with _open_connection() as db:
                _scoped(db, alice)
                db.execute(
                    "INSERT INTO public.commercial_customer_documents "
                    "(tenant_key, document_key, payload) VALUES (%s, 'cross-test', '[]'::jsonb)",
                    (bob,),
                )
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise AssertionError("Cross-tenant INSERT was not rejected!")
        with _open_connection() as db:
            assert db.execute(
                "SELECT count(*) FROM public.commercial_customer_documents"
            ).fetchone()[0] == 0, "Tenantless role can see rows!"
        assert load_document(bob)[0] == [{"Товар": "STAGING-B-" + suffix}]
        print("PASS: A/B read, insert, update, delete isolation and tenantless denial.")
    finally:
        _cleanup(alice)
        _cleanup(bob)
        print("Test rows cleanup attempted for both isolated tenants.")


if __name__ == "__main__":
    try:
        run()
    except (CommercialStorageError, RuntimeError, AssertionError, psycopg.Error) as exc:
        print("BLOCKED/FAIL: " + str(exc))
        raise SystemExit(1) from None
