"""Read-only preflight uses exactly the same permissions as runtime storage."""
import pytest
import commercial_preflight as preflight

OK = (False, False, False, False, False, True, 0,
      True, True, False, True, False, True, True, True, True, False, False, False)
EXPR = "(tenant_key = NULLIF(current_setting('app.commercial_tenant'::text, true), ''::text))"
POLICY = [("commercial_documents_tenant_policy", "PERMISSIVE", "ALL", ["public"], EXPR, EXPR)]


class FakeCursor:
    def __init__(self, value):
        self.value = value
    def fetchone(self):
        return self.value
    def fetchall(self):
        return self.value


class FakeDB:
    def __init__(self, checks, policy=POLICY):
        self.checks = checks
        self.policy = policy
        self.statements = []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def execute(self, query):
        self.statements.append(query)
        return FakeCursor(self.policy if "FROM pg_policies" in query else self.checks)


def test_staging_readiness_with_restricted_role():
    db = FakeDB(OK)
    result = preflight.check_staging_database(lambda: db)
    assert result == {"database": "OK", "restricted_role": "OK",
                      "tenant_rls": "OK", "permissions": "OK"}
    assert db.statements[0] == "SET TRANSACTION READ ONLY"
    assert not any("CREATE TABLE" in q or "INSERT INTO" in q for q in db.statements)


@pytest.mark.parametrize("position", range(len(OK)))
def test_preflight_rejects_permission_drift(position):
    flags = list(OK)
    flags[position] = 1 if position == 6 else not flags[position]
    with pytest.raises(preflight.PreflightError):
        preflight.check_staging_database(lambda: FakeDB(tuple(flags)))


@pytest.mark.parametrize("policy", [
    [], POLICY + POLICY,
    [("commercial_documents_tenant_policy", "PERMISSIVE", "ALL", ["public"], EXPR + " OR true", EXPR)],
    [("commercial_documents_tenant_policy", "PERMISSIVE", "ALL", ["public"], EXPR, "true")],
])
def test_preflight_rejects_missing_or_unsafe_policy(policy):
    with pytest.raises(preflight.PreflightError):
        preflight.check_staging_database(lambda: FakeDB(OK, policy))


def test_preflight_rejects_missing_table():
    with pytest.raises(preflight.PreflightError):
        preflight.check_staging_database(lambda: FakeDB(None))
