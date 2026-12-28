"""Catalog validation, Polish reports, and portal boundary regression tests."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook

from analyzer import INPUTS, calculate
from commercial_catalog import (
    CatalogError, MAX_BYTES, MAX_ROWS, LABELS, RESULT_LABELS,
    empty_catalog, template_csv, import_catalog, merge_catalog, validate_catalog,
    localize_table, export_polish_report,
)

POLISH = "Nazwa produktu;SKU;Zakup (PLN);Cena Allegro (PLN);Prowizja (%)\n"
ROW = "Ładowarka;0001;30,50;100;10\n"


def example(name="Ładowarka", sku="0001"):
    return validate_catalog(pd.DataFrame([{
        "Товар": name, "SKU": sku, "Закупка PLN": 30.5,
        "Цена Allegro PLN": 100, "Комиссия %": 10,
    }]))


def test_polish_template_and_decimal_comma():
    assert template_csv().decode("utf-8-sig").strip().split(";") == list(LABELS.values())
    frame = import_catalog((POLISH + ROW).encode("utf-8-sig"), "test.csv")
    pd.testing.assert_frame_equal(frame, example())


def test_legacy_csv_cp1251():
    source = "Товар;SKU;Закупка PLN;Цена Allegro PLN;Комиссия %\nТест;0001;30,50;100;10\n"
    actual = import_catalog(source.encode("cp1251"), "old.csv")
    pd.testing.assert_frame_equal(actual, example("Тест"))


@pytest.mark.parametrize("data", [
    POLISH,
    POLISH + ";0001;10;20;10\n",
    POLISH + "X;A;bad;20;10\n",
    POLISH + "X;A;nan;20;10\n",
    POLISH + "X;A;1;20;101\n",
    POLISH + "X;A;-1;20;10\n",
    POLISH + "X;A;1000000001;20;10\n",
    POLISH.rstrip() + ";Комиссия %\n" + "X;A;10;20;10;10\n",
    POLISH.rstrip() + ";Unknown\n" + "X;A;10;20;10;10\n",
    POLISH + "X;A;10;20;10;EXTRA\n",
    POLISH + ROW * (MAX_ROWS + 1),
])
def test_bad_csv_rejected(data):
    with pytest.raises(CatalogError):
        import_catalog(data.encode("utf-8"), "bad.csv")


def test_file_size_and_format():
    for source, filename in ((b"x" * (MAX_BYTES + 1), "x.csv"), (b"x", "bad.xls"), (b"", "x.csv")):
        with pytest.raises(CatalogError):
            import_catalog(source, filename)


def test_merge_explicit_and_no_mutation():
    original = example()
    incoming = example("Kabel", "002")
    added = merge_catalog(original, incoming)
    assert added["SKU"].tolist() == ["0001", "002"]
    pd.testing.assert_frame_equal(merge_catalog(original, incoming, replace=True), incoming)
    assert len(original) == len(incoming) == 1
    assert empty_catalog().columns.tolist() == INPUTS
    pd.testing.assert_frame_equal(merge_catalog(empty_catalog(), incoming), incoming)


def test_report_polish_values_roundtrip_and_formula_injection():
    frame = example('=1+1', '0001')
    result = calculate(frame, weak_margin=20)
    report = export_polish_report(result, weak_margin=20)
    workbook = load_workbook(BytesIO(report), data_only=False)
    assert workbook.sheetnames == ["Analiza", "Metodyka"]
    ws = workbook["Analiza"]
    assert ws["A2"].value == "=1+1" and ws["A2"].data_type == "s"
    assert ws["B2"].value == "0001" and ws["B2"].data_type == "s"
    assert ws["R2"].value == "Opłacalny"
    assert not any(c.data_type == "f" for sheet in workbook for row in sheet for c in row)
    workbook.close()
    pd.testing.assert_frame_equal(import_catalog(report, "raport.xlsx"), frame)
    localized = localize_table(result)
    assert localized.at[0, RESULT_LABELS["Прибыль PLN"]] == 59.5


def make_xlsx():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(list(LABELS.values()))
    sheet.append(list(example().iloc[0]))
    return workbook


def bytes_xlsx(workbook):
    buf = BytesIO()
    workbook.save(buf)
    workbook.close()
    return buf.getvalue()


def test_formula_and_oversized_sheet():
    for coord, value in [("A2", "=1+1"), ("A6000", "outside"), ("AG2", "outside")]:
        workbook = make_xlsx()
        workbook.active[coord] = value
        with pytest.raises(CatalogError):
            import_catalog(bytes_xlsx(workbook), "bad.xlsx")


def test_forged_xlsx_dimension():
    workbook = make_xlsx()
    workbook.active["A6000"] = "outside"
    buf = BytesIO()
    with ZipFile(BytesIO(bytes_xlsx(workbook))) as original, ZipFile(buf, "w") as rewritten:
        for entry in original.infolist():
            content = original.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                tree = ElementTree.fromstring(content)
                ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
                tree.find(ns + "dimension").set("ref", "A1:K2")
                content = ElementTree.tostring(tree, encoding="utf-8")
            rewritten.writestr(entry, content)
    with pytest.raises(CatalogError):
        import_catalog(buf.getvalue(), "forged.xlsx")


def test_no_macro_or_doctype():
    for path, contents in [("xl/vbaProject.bin", b"macro"), ("xl/extra.xml", b"<!DOCTYPE x [<!ENTITY z 'a'>]><x/>")]:
        buf = BytesIO()
        with ZipFile(BytesIO(bytes_xlsx(make_xlsx()))) as original, ZipFile(buf, "w") as rewritten:
            for entry in original.infolist():
                rewritten.writestr(entry, original.read(entry.filename))
            rewritten.writestr(path, contents)
        with pytest.raises(CatalogError):
            import_catalog(buf.getvalue(), "bad.xlsx")


def test_portal_logged_out_and_account_switch(monkeypatch):
    """Rendering uses fake verified claims and storage. No live DB or OIDC."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    import commercial_storage as storage

    class Claims(dict):
        @property
        def is_logged_in(self):
            return bool(self)

    calls = []
    alice = Claims(iss="https://example.test", sub="alice")
    bob = Claims(iss="https://example.test", sub="bob")
    def load(tenant):
        calls.append(tenant)
        if tenant == storage.tenant_from_claims(alice):
            return example("Alice item").to_dict(orient="records"), 1
        return None, None
    monkeypatch.setattr(storage, "load_document", load)
    monkeypatch.setattr(storage, "save_document", lambda *args: pytest.fail("unexpected save"))
    monkeypatch.setattr(st, "user", Claims())
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "commercial_portal.py"), default_timeout=15)
    app.run()
    assert not app.exception and calls == []
    monkeypatch.setattr(st, "user", alice)
    app.run()
    assert not app.exception and calls == [storage.tenant_from_claims(alice)]
    assert app.session_state["commercial_frame"].iloc[0]["Товар"] == "Alice item"
    monkeypatch.setattr(st, "user", bob)
    app.run()
    assert not app.exception and calls[-1] == storage.tenant_from_claims(bob)
    assert app.session_state["commercial_frame"].empty
    monkeypatch.setattr(st, "user", Claims())
    app.run()
    assert not app.exception and "commercial_frame" not in app.session_state


def test_portable_backup_roundtrip_preserves_order_values_and_text():
    import json
    from commercial_catalog import export_catalog_backup, demo_catalog, BACKUP_FIELDS
    frame = pd.concat([example("=1+1", "00001"), demo_catalog(), example("Żółć", "00001")],
                      ignore_index=True)
    data = export_catalog_backup(frame)
    payload = json.loads(data)
    assert set(payload) == {"format", "version", "products"}
    assert set(payload["products"][0]) == set(BACKUP_FIELDS.values())
    assert payload["products"][0]["sku"] == "00001"
    assert payload["products"][0]["product_name"] == "=1+1"
    assert len(set(BACKUP_FIELDS.values())) == len(INPUTS)
    pd.testing.assert_frame_equal(import_catalog(data, "backup.json"), frame)
    # A backup does not add rows to storage or include credentials/tenant metadata.
    assert "tenant_key" not in payload and "revision" not in payload


@pytest.mark.parametrize("kind", [
    "version", "boolean_version", "format", "extra_root", "extra_product", "missing_product_field",
    "boolean_number", "string_number", "negative", "huge_int", "infinity", "nested_name",
    "numeric_sku", "empty_products", "duplicate_key", "too_many_products", "malformed",
    "surrogate", "noncharacter",
])
def test_bad_backup_rejected(kind):
    import json
    from commercial_catalog import export_catalog_backup
    payload = json.loads(export_catalog_backup(example()))
    item = payload["products"][0]
    if kind == "version":
        payload["version"] = 2
    elif kind == "boolean_version":
        payload["version"] = True
    elif kind == "format":
        payload["format"] = "other"
    elif kind == "extra_root":
        payload["tenant_key"] = "not-allowed"
    elif kind == "extra_product":
        item["tenant_key"] = "not-allowed"
    elif kind == "missing_product_field":
        del item["sku"]
    elif kind == "boolean_number":
        item["purchase_pln"] = True
    elif kind == "string_number":
        item["purchase_pln"] = "10"
    elif kind == "negative":
        item["purchase_pln"] = -1
    elif kind == "huge_int":
        item["purchase_pln"] = 10 ** 400
    elif kind == "infinity":
        item["purchase_pln"] = float("inf")
    elif kind == "nested_name":
        item["product_name"] = {"x": "y"}
    elif kind == "numeric_sku":
        item["sku"] = 1
    elif kind == "surrogate":
        item["product_name"] = "\ud800"
    elif kind == "noncharacter":
        item["product_name"] = "\ufffe"
    elif kind == "empty_products":
        payload["products"] = []
    elif kind == "too_many_products":
        payload["products"] = [item] * (MAX_ROWS + 1)
    data = json.dumps(payload).encode()
    if kind == "duplicate_key":
        data = data.replace(b'"version": 1', b'"version": 1, "version": 1')
    elif kind == "malformed":
        data = b'{' + b'[' * 5000
    with pytest.raises(CatalogError):
        import_catalog(data, "backup.json")


def test_portal_clear_reload_and_demo_use_only_verified_account(monkeypatch):
    """AppTest with a local fake store; test user actions including rerun."""
    from copy import deepcopy
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    import commercial_storage as storage

    class Claims(dict):
        @property
        def is_logged_in(self):
            return bool(self)

    alice = Claims(iss="https://example.test", sub="clear-alice")
    bob = Claims(iss="https://example.test", sub="clear-bob")
    a = storage.tenant_from_claims(alice)
    b = storage.tenant_from_claims(bob)
    documents = {a: (example("Alice saved").to_dict(orient="records"), 1),
                 b: (example("Bob saved").to_dict(orient="records"), 7)}
    clear_calls = []
    save_calls = []
    def load(tenant):
        return deepcopy(documents.get(tenant, (None, None)))
    def clear(tenant, revision):
        clear_calls.append((tenant, revision))
        rows, latest = documents[tenant]
        if latest != revision:
            raise storage.CommercialStorageError("conflict")
        documents[tenant] = ([], latest + 1)
        return latest + 1
    def save(tenant, rows, revision):
        save_calls.append((tenant, revision))
        assert documents[tenant][1] == revision
        documents[tenant] = (deepcopy(rows), revision + 1)
        return revision + 1
    monkeypatch.setattr(storage, "load_document", load)
    monkeypatch.setattr(storage, "clear_document", clear)
    monkeypatch.setattr(storage, "save_document", save)
    monkeypatch.setattr(st, "user", alice)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "commercial_portal.py"), default_timeout=15)
    app.run()
    assert not app.exception
    def key(prefix):
        return f"commercial_{prefix}_{a}_{app.session_state['commercial_widget_epoch']}"
    assert app.button(key=key("clear")).proto.disabled
    app.checkbox(key=key("clear_confirm")).check().run()
    assert not app.button(key=key("clear")).proto.disabled
    # Another session changes the catalog before confirmation is submitted.
    documents[a] = (example("Alice v2").to_dict(orient="records"), 2)
    app.button(key=key("clear")).click().run()
    assert not app.exception and clear_calls == [(a, 1)]
    assert documents[a][0][0]["Товар"] == "Alice v2"
    assert app.error
    # Reload and explicit reconfirmation use revision 2, not the stale revision.
    app.checkbox(key=key("reload_confirm")).check().run()
    app.button(key=key("reload")).click().run()
    assert not app.exception and app.session_state["commercial_revision"] == 2
    assert app.button(key=key("clear")).proto.disabled
    app.checkbox(key=key("clear_confirm")).check().run()
    app.button(key=key("clear")).click().run()
    assert not app.exception and documents[a] == ([], 3)
    assert app.session_state["commercial_frame"].empty
    assert documents[b][1] == 7 and documents[b][0][0]["Товар"] == "Bob saved"
    # Synthetic demo is staged only: it is not saved until explicit submit.
    app.button(key=key("demo")).click().run()
    assert not app.exception and len(app.session_state["commercial_frame"]) == 3
    assert app.session_state["commercial_demo_draft"]
    assert save_calls == [] and documents[a] == ([], 3)
    submit = next(el for el in app.button if el.label == "Zapisz produkty i przelicz")
    submit.click().run()
    assert not app.exception and save_calls == [(a, 3)] and documents[a][1] == 4
    monkeypatch.setattr(st, "user", bob)
    app.run()
    assert not app.exception and app.session_state["commercial_frame"].iloc[0]["Товар"] == "Bob saved"
    assert "commercial_demo_draft" not in app.session_state
