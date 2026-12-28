"""Real PostgreSQL RLS isolation checks on GitHub Actions' disposable database.

Never run against Neon or any remotely hosted database. Connections are loopback-only.
These tests create roles and a table ONLY in a disposable CI Postgres service.
"""
from pathlib import Path
import os

import psycopg
import pytest

import commercial_storage as store


@pytest.fixture(scope="module")
def ci_postgres():
    admin_dsn = os.getenv("CI_EPHEMERAL_POSTGRES_DSN")
    if not admin_dsn:
        pytest.skip("Disposable CI Postgres not configured")
    from psycopg.conninfo import conninfo_to_dict
    config = conninfo_to_dict(admin_dsn)
    if config.get("host") not in {"127.0.0.1", "localhost"}:
        pytest.fail("Only a local disposable CI Postgres database may be used")
    with psycopg.connect(admin_dsn, autocommit=True) as db:
        db.execute("""CREATE ROLE commercial_test_app LOGIN PASSWORD 'test-only-ci-credential'
                       NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT""")
        schema = (Path(__file__).resolve().parents[1] /
                  "migrations/20261222_commercial_tenants.sql").read_text(encoding="utf-8")
        db.execute(schema)
        db.execute("GRANT USAGE ON SCHEMA public TO commercial_test_app")
        db.execute("REVOKE ALL ON public.commercial_customer_documents FROM PUBLIC")
        db.execute("""GRANT SELECT, INSERT, UPDATE, DELETE
                      ON public.commercial_customer_documents TO commercial_test_app""")
        flags = db.execute("""SELECT rolsuper, rolbypassrls FROM pg_roles
                              WHERE rolname = 'commercial_test_app'""").fetchone()
        assert flags == (False, False)
    return "postgresql://commercial_test_app:test-only-ci-credential@127.0.0.1:5432/commercial_test?sslmode=disable"


@pytest.fixture
def app_storage(monkeypatch, ci_postgres):
    # Local-only CI: test transaction/RLS logic; do not lower production SSL requirements.
    monkeypatch.setattr(store, "_open_connection", lambda: psycopg.connect(ci_postgres))
    return store


def test_two_accounts_cannot_read_each_others_documents(app_storage):
    alice = store.tenant_from_claims({"iss": "https://id.example", "sub": "alice"})
    bob = store.tenant_from_claims({"iss": "https://id.example", "sub": "bob"})
    assert alice != bob
    assert store.load_document(alice) == (None, None)
    assert store.save_document(alice, [{"Товар": "ALICE-SECRET"}], None) == 1
    assert store.load_document(bob) == (None, None)
    assert store.save_document(bob, [{"Товар": "BOB-SECRET"}], None) == 1
    a, a_revision = store.load_document(alice)
    b, b_revision = store.load_document(bob)
    assert a == [{"Товар": "ALICE-SECRET"}] and a_revision == 1
    assert b == [{"Товар": "BOB-SECRET"}] and b_revision == 1


def test_rls_denies_cross_tenant_select_update_delete_insert(app_storage):
    alice = store.tenant_from_claims({"iss": "https://id.example", "sub": "alice"})
    bob = store.tenant_from_claims({"iss": "https://id.example", "sub": "bob"})
    with store._open_connection() as db:
        store._scoped(db, alice)
        rows = db.execute("SELECT tenant_key FROM public.commercial_customer_documents").fetchall()
        assert rows == [(alice,)]
        updated = db.execute(
            "UPDATE public.commercial_customer_documents SET revision = 99 WHERE tenant_key = %s",
            (bob,),
        )
        assert updated.rowcount == 0
        deleted = db.execute(
            "DELETE FROM public.commercial_customer_documents WHERE tenant_key = %s", (bob,)
        )
        assert deleted.rowcount == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with store._open_connection() as db:
            store._scoped(db, alice)
            db.execute(
                """INSERT INTO public.commercial_customer_documents
                   (tenant_key, document_key, payload) VALUES (%s, 'evil', '[]'::jsonb)""",
                (bob,),
            )
    assert store.load_document(bob) == ([{"Товар": "BOB-SECRET"}], 1)


def test_revision_conflict_does_not_overwrite(app_storage):
    alice = store.tenant_from_claims({"iss": "https://id.example", "sub": "alice"})
    assert store.save_document(alice, [{"Товар": "ALICE-V2"}], 1) == 2
    with pytest.raises(store.CommercialStorageError):
        store.save_document(alice, [{"Товар": "OLD-WRITER"}], 1)
    assert store.load_document(alice) == ([{"Товар": "ALICE-V2"}], 2)


def test_transaction_scoping_is_not_leaked_to_next_transaction(app_storage):
    alice = store.tenant_from_claims({"iss": "https://id.example", "sub": "alice"})
    with store._open_connection() as db:
        store._scoped(db, alice)
        assert db.execute("SELECT current_setting('app.commercial_tenant', true)").fetchone()[0] == alice
    with store._open_connection() as db:
        value = db.execute("SELECT current_setting('app.commercial_tenant', true)").fetchone()[0]
        assert value in ("", None)
        assert db.execute("SELECT count(*) FROM public.commercial_customer_documents").fetchone()[0] == 0


def test_admin_role_must_not_be_used_for_customer_access(app_storage, ci_postgres):
    admin_dsn = os.environ["CI_EPHEMERAL_POSTGRES_DSN"]
    with psycopg.connect(admin_dsn) as db:
        with pytest.raises(store.CommercialStorageError):
            store._scoped(db, "a" * 64)


def test_staging_preflight_on_real_restricted_postgres(app_storage):
    """Read-only preflight accepts the actual CI app role and its forced RLS."""
    from commercial_preflight import check_staging_database
    result = check_staging_database(app_storage._open_connection)
    assert result["restricted_role"] == "OK"
    assert result["tenant_rls"] == "OK"


def test_staging_preflight_rejects_admin_role(ci_postgres):
    """Admin credentials must never be accepted for the customer application."""
    from commercial_preflight import PreflightError, check_staging_database
    with pytest.raises(PreflightError, match="uprawnienia roli"):
        check_staging_database(lambda: psycopg.connect(os.environ["CI_EPHEMERAL_POSTGRES_DSN"]))


def test_runtime_rejects_weakened_policy_in_disposable_transaction(ci_postgres):
    # This fixture is loopback-only; roll back altered policy regardless of result.
    admin_dsn = os.environ["CI_EPHEMERAL_POSTGRES_DSN"]
    with psycopg.connect(admin_dsn) as db:
        try:
            db.execute("ALTER POLICY commercial_documents_tenant_policy ON public.commercial_customer_documents USING (true)")
            db.execute("SET LOCAL ROLE commercial_test_app")
            with pytest.raises(store.CommercialStorageError, match="polityka izolacji"):
                store._scoped(db, "a" * 64)
        finally:
            db.rollback()


def test_clear_catalog_preserves_revision_and_other_tenant(app_storage):
    """Real disposable PostgreSQL proves a stale tab cannot resurrect cleared data."""
    a = store.tenant_from_claims({"iss": "https://id.example", "sub": "clear-alice"})
    b = store.tenant_from_claims({"iss": "https://id.example", "sub": "clear-bob"})
    assert store.save_document(a, [{"Товар": "A1"}], None) == 1
    assert store.save_document(b, [{"Товар": "B1"}], None) == 1
    assert store.save_document(a, [{"Товар": "A2"}], 1) == 2
    with pytest.raises(store.CommercialStorageError):
        store.clear_document(a, 1)
    assert store.load_document(a) == ([{"Товар": "A2"}], 2)
    assert store.clear_document(a, 2) == 3
    assert store.load_document(a) == ([], 3)
    assert store.load_document(b) == ([{"Товар": "B1"}], 1)
    for stale in (None, 1, 2):
        with pytest.raises(store.CommercialStorageError):
            store.save_document(a, [{"Товар": "STALE"}], stale)
    assert store.save_document(a, [{"Товар": "NEW"}], 3) == 4
    with pytest.raises(store.CommercialStorageError):
        store.clear_document(a, 2)
    assert store.load_document(a) == ([{"Товар": "NEW"}], 4)
    assert store.load_document(b) == ([{"Товар": "B1"}], 1)
