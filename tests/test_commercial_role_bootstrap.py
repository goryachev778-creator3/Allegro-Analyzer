"""Local-only credential bootstrap guardrail tests (no network and no secrets)."""
import pytest
import commercial_role_bootstrap as setup


@pytest.mark.parametrize("dsn", [
    "postgresql://neondb_owner:dummy@ep-abcd.neon.tech/neondb?sslmode=verify-full",
    "postgresql://neondb_owner:dummy@ep-abcd.neon.tech/private_analysis?sslmode=verify-full",
    "postgresql://allegro_saas_app:dummy@ep-abcd.neon.tech/allegro_saas?sslmode=verify-full",
    "postgresql://neondb_owner:dummy@localhost/allegro_saas?sslmode=verify-full",
    "postgresql://neondb_owner:dummy@neon.tech.evil.invalid/allegro_saas?sslmode=verify-full",
    "postgresql://neondb_owner:dummy@ep-abcd.neon.tech/allegro_saas?sslmode=disable",
])
def test_rejects_wrong_target_or_role(dsn):
    with pytest.raises(setup.BootstrapBlocked):
        setup.parse_staging_dsn(dsn)


def test_valid_staging_dsn_enforces_tls_verification():
    config = setup.parse_staging_dsn(
        "postgresql://neondb_owner:dummy@ep-abcd.eu-central-1.aws.neon.tech/"
        "allegro_saas?sslmode=require"
    )
    assert config["sslmode"] == "verify-full"
    assert config["dbname"] == "allegro_saas"
    assert config["user"] == "neondb_owner"


class FakeResult:
    def __init__(self, value):
        self.value = value
    def fetchone(self):
        return self.value
    def fetchall(self):
        return self.value


class FakeDB:
    def __init__(self, role, status, policy):
        self.role, self.status, self.policy = role, status, policy
        self.queries = []
    def execute(self, query, args=None):
        self.queries.append(str(query))
        if "current_database()" in query:
            return FakeResult(("allegro_saas", "neondb_owner"))
        if "rolcanlogin" in query:
            return FakeResult(self.role)
        if "pg_class t" in query:
            return FakeResult(self.status)
        if "pg_policies" in query:
            return FakeResult(self.policy)
        raise AssertionError("Unexpected SQL")


ROLE = (True, False, False, False, False, False)
STATUS = (True, True, False, False, True, True, True, True, True)
POLICY = [(
    "commercial_documents_tenant_policy", "ALL", ["public"],
    "(tenant_key = NULLIF(current_setting('app.commercial_tenant', true), ''))",
    "(tenant_key = NULLIF(current_setting('app.commercial_tenant', true), ''))",
)]


def test_preflight_succeeds_for_restricted_role():
    db = FakeDB(ROLE, STATUS, POLICY)
    setup.verify_staging_admin(db)
    assert len(db.queries) == 4


@pytest.mark.parametrize("role,status,policy", [
    ((True, False, False, False, False, True), STATUS, POLICY),
    ((True, False, True, False, False, False), STATUS, POLICY),
    (ROLE, (True, True, False, True, True, True, True, True, True), POLICY),
    (ROLE, STATUS, []),
    (ROLE, STATUS, POLICY + POLICY),
])
def test_preflight_denies_unsafe_role_grants_or_policy(role, status, policy):
    with pytest.raises(setup.BootstrapBlocked):
        setup.verify_staging_admin(FakeDB(role, status, policy))
