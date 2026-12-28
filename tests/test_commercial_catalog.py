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
