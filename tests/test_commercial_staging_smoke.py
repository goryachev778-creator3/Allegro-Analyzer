"""Safety gate tests: never connect to an unexpected database or app role."""
import pytest
import commercial_staging_smoke as smoke


def test_smoke_is_off_by_default(monkeypatch):
    monkeypatch.delenv("COMMERCIAL_STAGING_SMOKE", raising=False)
    monkeypatch.setattr(smoke, "commercial_database_url", lambda: pytest.fail("Must not load credentials"))
    with pytest.raises(RuntimeError, match="COMMERCIAL_STAGING_SMOKE"):
        smoke._assert_safe_target()


@pytest.mark.parametrize("dbname,user", [
    ("neondb", "allegro_saas_app"),
    ("allegro_saas", "neondb_owner"),
    ("personal_analysis", "neondb_owner"),
])
def test_smoke_rejects_non_staging_targets(monkeypatch, dbname, user):
    monkeypatch.setenv("COMMERCIAL_STAGING_SMOKE", "YES")
    monkeypatch.setattr(
        smoke, "commercial_database_url",
        lambda: f"postgresql://{user}:dummy@nonprod.invalid/{dbname}?sslmode=verify-full",
    )
    monkeypatch.setattr(smoke, "check_staging_database", lambda: pytest.fail("Should not connect"))
    with pytest.raises(RuntimeError, match="staging database/role"):
        smoke._assert_safe_target()


def test_smoke_rejects_local_database(monkeypatch):
    monkeypatch.setenv("COMMERCIAL_STAGING_SMOKE", "YES")
    monkeypatch.setattr(
        smoke, "commercial_database_url",
        lambda: "postgresql://allegro_saas_app:dummy@localhost/allegro_saas?sslmode=verify-full",
    )
    monkeypatch.setattr(smoke, "check_staging_database", lambda: pytest.fail("Should not connect"))
    with pytest.raises(RuntimeError, match="hosted staging"):
        smoke._assert_safe_target()
