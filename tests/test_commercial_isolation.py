"""Security boundary unit tests. PostgreSQL integration checks still required."""
from pathlib import Path
import ast
import pytest

import commercial_storage as store


def test_oidc_subject_bound_to_issuer_and_fail_closed():
    alice = store.tenant_from_claims({"iss": "https://id.example", "sub": "alice"})
    bob = store.tenant_from_claims({"iss": "https://id.example", "sub": "bob"})
    other = store.tenant_from_claims({"iss": "https://other.example", "sub": "alice"})
    assert len(alice) == 64 and len({alice, bob, other}) == 3
    for claims in ({}, {"sub": "alice"}, {"iss": "https://id.example"}, {"iss": "http://insecure", "sub": "alice"}):
        with pytest.raises(store.CommercialStorageError):
            store.tenant_from_claims(claims)


class Cursor:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value


class FakeDB:
    def __init__(self, role=(False, False), policy=(True, True)):
        self.role = role
        self.policy = policy
        self.statements = []
        self.saved = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, kind, value, trace):
        self.saved = kind is None
        self.closed = True
        return False

    def execute(self, query, args=()):
        self.statements.append((query, args))
        if "FROM pg_roles" in query:
            return Cursor(self.role)
        if "FROM pg_class" in query:
            return Cursor(self.policy)
        if "RETURNING revision" in query:
            return Cursor((1,))
        if "SELECT payload, revision" in query:
            return Cursor(([{"Товар": "A"}], 1))
        return Cursor(None)


def test_scoping_requires_non_bypass_role_and_forced_policy():
    key = "a" * 64
    for role, policy in [((True, False), (True, True)), ((False, True), (True, True)), ((False, False), (True, False))]:
        db = FakeDB(role, policy)
        with pytest.raises(store.CommercialStorageError):
            store._scoped(db, key)
        assert not any("set_config(" in s for s, _ in db.statements)
    db = FakeDB()
    store._scoped(db, key)
    assert db.statements[-1][1] == (key,)
    assert "set_config(" in db.statements[-1][0]


def test_document_saved_only_after_scoping_and_with_version(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(store, "_open_connection", lambda: db)
    key = "b" * 64
    assert store.save_document(key, [{"Товар": "A", "Цена Allegro PLN": 60.0}], None) == 1
    queries = [q for q, _ in db.statements]
    assert queries.index(next(q for q in queries if "set_config(" in q)) < queries.index(next(q for q in queries if "INSERT INTO public.commercial_customer_documents" in q))
    assert db.saved
    assert "tenant_key" in queries[-1]
    db2 = FakeDB()
    monkeypatch.setattr(store, "_open_connection", lambda: db2)
    assert store.save_document(key, [{"Товар": "B"}], 1) == 1
    assert any("AND revision = %s" in q for q, _ in db2.statements)


def test_reject_invalid_records_and_version_before_connect(monkeypatch):
    monkeypatch.setattr(store, "_open_connection", lambda: pytest.fail("database must not connect"))
    with pytest.raises(store.CommercialStorageError):
        store.save_document("a" * 64, [], None)
    with pytest.raises(store.CommercialStorageError):
        store.save_document("a" * 64, [{"x": 1}], 0)
    with pytest.raises((store.CommercialStorageError, ValueError)):
        store.save_document("a" * 64, [{"x": float("nan")}], None)


def test_portal_does_not_import_private_database():
    src = (Path(__file__).resolve().parents[1] / "commercial_portal.py").read_text(encoding="utf-8")
    ast.parse(src)
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert "storage" not in imported
    assert "app" not in imported
    for forbidden in ("ALLEGRO_DATABASE_URL", "APIFY_TOKEN", "load_analysis(", "save_analysis("):
        assert forbidden not in src
    assert "if not st.user.is_logged_in:" in src
    assert 'if st.session_state.get("commercial_tenant") != tenant_key:' in src


def test_rls_migration_fail_closed():
    src = (Path(__file__).resolve().parents[1] / "migrations/20261222_commercial_tenants.sql").read_text(encoding="utf-8")
    assert "FORCE ROW LEVEL SECURITY" in src
    assert "ENABLE ROW LEVEL SECURITY" in src
    assert "WITH CHECK" in src
    assert "tenant_key" in src
    assert "app.commercial_tenant" in src
