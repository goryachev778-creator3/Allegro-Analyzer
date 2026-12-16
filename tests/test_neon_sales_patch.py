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
