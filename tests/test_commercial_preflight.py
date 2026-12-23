"""Staging readiness: reject dangerous Postgres roles and missing tenant RLS."""
import pytest
import commercial_preflight as preflight


class FakeCursor:
    def __init__(self, value):
        self.value = value
    def fetchone(self):
        return self.value


class FakeDB:
    def __init__(self, checks):
        self.checks = checks
        self.statements = []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def execute(self, query):
        self.statements.append(query)
        return FakeCursor(self.checks)


# Role admin flags, replication, RLS, owner, schema privileges, table privileges, policies.
OK = (False, False, False, False, False, True, True, False, True, False, True, True, True, True, 1, 1)


def test_staging_readiness_with_restricted_role():
    db = FakeDB(OK)
    result = preflight.check_staging_database(lambda: db)
    assert result == {
        "database": "OK",
        "restricted_role": "OK",
        "tenant_rls": "OK",
        "permissions": "OK",
    }
    assert db.statements[0] == "SET TRANSACTION READ ONLY"
    assert not any("CREATE TABLE" in query or "INSERT INTO" in query for query in db.statements)


@pytest.mark.parametrize("position", [0, 1, 2, 3, 4, 7, 9])
def test_preflight_rejects_admin_and_table_owner(position):
    flags = list(OK)
    flags[position] = True
    with pytest.raises(preflight.PreflightError, match="избыточные права"):
        preflight.check_staging_database(lambda: FakeDB(tuple(flags)))


@pytest.mark.parametrize("position", [5, 6])
def test_preflight_rejects_missing_rls(position):
    flags = list(OK)
    flags[position] = False
    with pytest.raises(preflight.PreflightError, match="RLS"):
        preflight.check_staging_database(lambda: FakeDB(tuple(flags)))


@pytest.mark.parametrize("position", [8, 10, 11, 12, 13])
def test_preflight_rejects_missing_privileges(position):
    flags = list(OK)
    flags[position] = False
    with pytest.raises(preflight.PreflightError, match="Недостаточно"):
        preflight.check_staging_database(lambda: FakeDB(tuple(flags)))


@pytest.mark.parametrize("position,value", [(14, 0), (14, 2), (15, 0)])
def test_preflight_rejects_missing_or_extra_policies(position, value):
    flags = list(OK)
    flags[position] = value
    with pytest.raises(preflight.PreflightError, match="Политика изоляции"):
        preflight.check_staging_database(lambda: FakeDB(tuple(flags)))


def test_preflight_rejects_missing_table():
    with pytest.raises(preflight.PreflightError, match="Отсутствует"):
        preflight.check_staging_database(lambda: FakeDB(None))
