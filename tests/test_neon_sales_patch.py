"""Security and regression tests for narrow Neon sales updates."""
from pathlib import Path
import pytest
import storage


def test_rejects_non_sales_changes(monkeypatch):
    monkeypatch.setattr(storage, "is_external", lambda: True)
    with pytest.raises(ValueError, match="только цену и комиссию"):
        storage.save_sales_patch({"id-one": {"Фото": "changed"}}, "a" * 32)


def test_rejects_bad_values_without_db(monkeypatch):
    monkeypatch.setattr(storage, "is_external", lambda: True)
    for invalid in [float("nan"), -1, float("inf"), "100"]:
        with pytest.raises(ValueError):
            storage.save_sales_patch({"id-one": {"Цена Allegro PLN": invalid}}, "a" * 32)
    with pytest.raises(ValueError):
        storage.save_sales_patch({"id-one": {"Комиссия %": 101.0}}, "a" * 32)


def test_rejects_missing_concurrency_token(monkeypatch):
    monkeypatch.setattr(storage, "is_external", lambda: True)
    with pytest.raises(ValueError, match="версии Neon"):
        storage.save_sales_patch({"id-one": {"Цена Allegro PLN": 99.0}}, None)


def test_sql_is_limited_to_allowed_fields_and_protects_unknown_ids():
    source = Path(storage.__file__).read_text(encoding="utf-8")
    method = source.split("def save_sales_patch", 1)[1].split("def restore_product_names", 1)[0]
    assert "set(delta) - set(SALES)" in method
    assert "matched != (len(cleaned), len(cleaned))" in method
    assert "pg_advisory_xact_lock" in method
    assert "md5(a.value) = %s" in method
    assert "jsonb_agg(" in method
    assert "write_to(db, 'prices', prices)" in method
    assert "read_from(db, 'analysis')" not in method


def test_editor_uses_narrow_patch_only_for_sales():
    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    assert "untouched = [col for col in working.columns if col not in SALES]" in source
    assert "save_sales_patch(patch, st.session_state.get(\"neon_snapshot_signature\"))" in source
    assert "elif replace_analysis(edited):" in source


class _FakeCursor:
    def __init__(self, value):
        self.value = value
    def fetchone(self):
        return self.value


class _FakeConnection:
    def __init__(self):
        self.queries = []
        self.closed = False
        self.committed = False
    def __enter__(self):
        return self
    def __exit__(self, kind, value, trace):
        self.committed = kind is None
        return False
    def close(self):
        self.closed = True
    def execute(self, query, params=()):
        self.queries.append((query, params))
        if 'SELECT md5(value)' in query:
            return _FakeCursor(('a' * 32,))
        if 'count(DISTINCT' in query:
            return _FakeCursor((1, 1))
        if 'RETURNING md5(value)' in query:
            return _FakeCursor(('b' * 32,))
        return _FakeCursor(None)


def test_one_price_patch_does_not_transfer_images(monkeypatch):
    fake = _FakeConnection()
    writes = []
    monkeypatch.setattr(storage, 'is_external', lambda: True)
    monkeypatch.setattr(storage, 'state_connection', lambda ensure_table=False: fake)
    monkeypatch.setattr(storage, 'read_from', lambda db, key: {})
    monkeypatch.setattr(storage, 'write_to', lambda db, key, value: writes.append((key, value)))
    result = storage.save_sales_patch({'id-one': {'Цена Allegro PLN': 99.95}}, 'a' * 32)
    assert result == 'b' * 32
    assert fake.committed and fake.closed
    assert [key for key, _ in writes] == ['prices']
    sql, parameters = next((q, p) for q, p in fake.queries if 'UPDATE public.allegro_state' in q)
    assert 'jsonb_agg(' in sql and 'md5(a.value)' in sql
    assert '99.95' in parameters[0] and 'Фото' not in parameters[0]
    assert len(parameters[0]) < 200
