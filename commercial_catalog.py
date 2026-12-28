"""Polish, bounded catalog import/report for the commercial portal only.

Stored field names and analyzer formulas are unchanged. No I/O to any DB.
"""
from __future__ import annotations

import csv
import json
import math
import re
from xml.etree import ElementTree
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from zipfile import ZipFile, BadZipFile

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter, column_index_from_string

from analyzer import INPUTS, NUMERIC, number
from commercial_storage import MAX_DOCUMENT_BYTES, CommercialStorageError, validate_customer_rows

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLUMNS = 32
MAX_XLSX_EXPANDED = 32 * 1024 * 1024
MAX_XLSX_MEMBERS = 500
BACKUP_FORMAT = "allegro-analyzer-catalog"
BACKUP_VERSION = 1
# Portable stable fields, deliberately independent of Russian storage keys
# and Polish display labels; no account identifier or credentials in a backup.
BACKUP_FIELDS = dict(zip(INPUTS, (
    "product_name", "sku", "purchase_pln", "shipping_pln", "customs_percent",
    "clearance_pln", "additional_costs_pln", "nonrecoverable_vat_pln",
    "sale_price_pln", "commission_percent", "fixed_fee_pln",
)))

LABELS = dict(zip(INPUTS, [
    "Nazwa produktu", "SKU", "Zakup (PLN)", "Transport (PLN)",
    "Cło (%)", "Odprawa (PLN)", "Dodatkowe koszty (PLN)",
    "Nieodliczalny VAT (PLN)", "Cena Allegro (PLN)", "Prowizja (%)",
    "Opłata stała (PLN)",
]))
RESULT_LABELS = {
    "Пошлина PLN": "Cło (PLN)",
    "Себестоимость PLN": "Koszt całkowity (PLN)",
    "Комиссия всего PLN": "Prowizja łącznie (PLN)",
    "Прибыль PLN": "Zysk (PLN)",
    "Маржа %": "Marża (%)",
    "ROI %": "ROI (%)",
    "Статус": "Ocena",
}
RESULT_COLUMNS = list(RESULT_LABELS)
STATUS_LABELS = {"Выгодный": "Opłacalny", "Слабая прибыль": "Niska marża",
                 "Убыточный": "Strata", "Без цены": "Brak ceny"}
STATUS_COLORS = {"Opłacalny": "DCFCE7", "Niska marża": "FEF3C7",
                 "Strata": "FEE2E2", "Brak ceny": "E2E8F0"}
REQUIRED = {"Товар", "Закупка PLN", "Цена Allegro PLN", "Комиссия %"}
ALIASES = {}
for canonical, label in {**LABELS, **RESULT_LABELS}.items():
    ALIASES[canonical.casefold()] = canonical
    ALIASES[label.casefold()] = canonical


class CatalogError(ValueError):
    """Sanitized, Polish user-facing validation failure."""


def empty_catalog():
    return pd.DataFrame({key: pd.Series(dtype="float64" if key in NUMERIC else "object")
                         for key in INPUTS})


def template_csv():
    # Polish Excel commonly expects semicolon separators and a UTF-8 BOM.
    return (";".join(LABELS.values()) + "\r\n").encode("utf-8-sig")


def _header_columns(header):
    if not header or len(header) > MAX_COLUMNS:
        raise CatalogError("Nieprawidłowa liczba kolumn.")
    resolved = []
    for value in header:
        if not isinstance(value, str) or not value.strip():
            raise CatalogError("Każda kolumna musi mieć nazwę.")
        key = ALIASES.get(value.strip().casefold())
        if key is None:
            raise CatalogError("Nieznana kolumna. Użyj szablonu lub raportu Allegro Analyzer.")
        if key in resolved:
            raise CatalogError("Powtarzające się kolumny. Usuń duplikaty nagłówków.")
        resolved.append(key)
    if not REQUIRED.issubset(resolved):
        missing = [LABELS[k] for k in INPUTS if k in REQUIRED and k not in resolved]
        raise CatalogError("Brak wymaganych kolumn: " + ", ".join(missing) + ".")
    return resolved


def _text(value, label, row, max_len, *, required=False):
    if value is None or pd.isna(value):
        value = ""
    if not isinstance(value, str):
        # XLSX numeric SKU is accepted as its stored value (leading zeroes
        # only survive when the source cell was text).
        if isinstance(value, bool):
            raise CatalogError(f"Wiersz {row}: nieprawidłowe pole {label}.")
        value = str(value)
    value = value.strip()
    # JSON escape sequences may contain unpaired surrogates or noncharacters
    # that cannot safely be written to UTF-8/PostgreSQL or Excel XML.
    def invalid_char(c):
        n = ord(c)
        return n < 32 or 0xD800 <= n <= 0xDFFF or 0xFDD0 <= n <= 0xFDEF or n & 0xFFFF in (0xFFFE, 0xFFFF)
    if (required and not value) or len(value) > max_len or any(invalid_char(c) for c in value):
        raise CatalogError(f"Wiersz {row}: nieprawidłowe pole {label}.")
    return value


def _amount(value, col, row):
    if isinstance(value, bool):
        raise CatalogError(f"Wiersz {row}: {LABELS[col]} musi być liczbą.")
    try:
        # Blank numeric cells are intentionally zero, as in the original model.
        parsed = number(value)
    except (ValueError, TypeError, OverflowError):
        raise CatalogError(f"Wiersz {row}: nieprawidłowa liczba w kolumnie {LABELS[col]}.") from None
    limit = 100 if col in ("Комиссия %", "Пошлина %") else 1_000_000_000
    if not math.isfinite(parsed) or not 0 <= parsed <= limit:
        raise CatalogError(f"Wiersz {row}: {LABELS[col]} poza dopuszczalnym zakresem.")
    return float(parsed)


def validate_catalog(frame, *, allow_empty=False):
    """Normalize trusted internal column names and enforce the backend boundary.

    The same normalized, validated frame is used for preview, saving and report.
    No unrecognized field or invalid/oversized row reaches storage.
    """
    if not isinstance(frame, pd.DataFrame) or len(frame) > MAX_ROWS:
        raise CatalogError(f"Katalog może zawierać maksymalnie {MAX_ROWS} produktów.")
    if frame.columns.duplicated().any() or set(frame.columns) - set(INPUTS):
        raise CatalogError("Nieprawidłowe kolumny katalogu.")
    if frame.empty:
        if allow_empty:
            return empty_catalog()
        raise CatalogError("Dodaj co najmniej jeden produkt.")
    records = []
    for row, raw in enumerate(frame.to_dict(orient="records"), start=2):
        item = {"Товар": _text(raw.get("Товар"), LABELS["Товар"], row, 500, required=True),
                "SKU": _text(raw.get("SKU"), "SKU", row, 200)}
        item.update({col: _amount(raw.get(col), col, row) for col in NUMERIC})
        records.append(item)
    try:
        validate_customer_rows(records)
        if len(json.dumps(records, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_DOCUMENT_BYTES:
            raise CatalogError("Katalog jest za duży. Skróć nazwy lub podziel dane.")
    except CommercialStorageError:
        raise CatalogError("Katalog nie spełnia wymagań zapisu.") from None
    return pd.DataFrame(records, columns=INPUTS)


def _rows_to_catalog(raw_rows):
    iterator = iter(raw_rows)
    try:
        header = next(iterator)
    except StopIteration:
        raise CatalogError("Plik jest pusty.") from None
    # Ignore entirely empty trailing XLSX header cells but never internal gaps.
    header = list(header)
    while header and header[-1] in (None, ""):
        header.pop()
    keys = _header_columns(header)
    records = []
    for row_number, raw in enumerate(iterator, start=2):
        if row_number > MAX_ROWS + 1:
            raise CatalogError(f"Plik może zawierać maksymalnie {MAX_ROWS} wierszy danych.")
        values = list(raw)
        if any(value not in (None, "") for value in values[len(keys):]):
            raise CatalogError(f"Wiersz {row_number}: za dużo kolumn.")
        values = (values + [None] * len(keys))[:len(keys)]
        if all(value is None or (isinstance(value, str) and not value.strip()) for value in values):
            continue
        records.append({key: value for key, value in zip(keys, values) if key in INPUTS})
    if not records:
        raise CatalogError("Plik nie zawiera produktów.")
    return validate_catalog(pd.DataFrame(records))


def _read_csv(data):
    # Detect encoding by validating the complete header, not by accepting a
    # plausible but mojibake decoding of legacy CP1251 Russian headers.
    for encoding in ("utf-8-sig", "cp1250", "cp1251"):
        try:
            content = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in content:
            raise CatalogError("Nieprawidłowy plik CSV.")
        for delimiter in (";", ",", "\t"):
            reader = csv.reader(StringIO(content, newline=""), delimiter=delimiter, strict=True)
            try:
                header = next(reader)
                _header_columns(header)
            except (StopIteration, csv.Error):
                continue
            except CatalogError:
                continue
            # Header is recognized. Do not retry other encodings after a data error.
            try:
                from itertools import chain
                return _rows_to_catalog(chain([header], reader))
            except csv.Error:
                raise CatalogError("Uszkodzony format CSV.") from None
    raise CatalogError("Nie rozpoznano nagłówka CSV. Użyj polskiego szablonu.") from None


def _validate_xlsx_zip(data):
    # Ensure decompression is bounded before parsing any worksheet XML.
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if not 1 <= len(members) <= MAX_XLSX_MEMBERS:
                raise CatalogError("Zbyt złożony plik Excel.")
            names = set()
            total = 0
            for member in members:
                name = member.filename
                path = PurePosixPath(name)
                total += member.file_size
                if (name in names or path.is_absolute() or ".." in path.parts
                        or "\\" in name or member.flag_bits & 1
                        or total > MAX_XLSX_EXPANDED):
                    raise CatalogError("Niebezpieczny lub zbyt duży plik Excel.")
                names.add(name)
                lower = name.lower()
                if "vbaproject" in lower or lower.startswith("xl/externallinks/"):
                    raise CatalogError("Makra i zewnętrzne połączenia nie są obsługiwane.")
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                raise CatalogError("Nieprawidłowy plik XLSX.")
            # Never trust a worksheet's declared dimensions: validate physical
            # row/cell references before openpyxl's bounded iteration.
            for member in members:
                lower = member.filename.lower()
                if not lower.endswith((".xml", ".rels")):
                    continue
                xml = archive.read(member)
                # Refuse XML entity declarations and NUL-containing encodings
                # (including UTF-16/32) before XML parsing.
                if (b"\x00" in xml or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I)):
                    raise CatalogError("Niebezpieczna zawartość XML w pliku Excel.")
                if not lower.endswith(".xml"):
                    continue
                root = ElementTree.fromstring(xml)
                if root.tag.rsplit("}", 1)[-1] != "worksheet":
                    continue
                for elem in root.iter():
                    tag = elem.tag.rsplit("}", 1)[-1]
                    if tag == "row":
                        index = elem.attrib.get("r", "")
                        if not re.fullmatch(r"[1-9][0-9]{0,4}", index) or int(index) > MAX_ROWS + 1:
                            raise CatalogError("Arkusz przekracza limit wierszy.")
                    elif tag == "c":
                        match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,4})", elem.attrib.get("r", ""))
                        if not match or int(match[2]) > MAX_ROWS + 1 or column_index_from_string(match[1]) > MAX_COLUMNS:
                            raise CatalogError("Arkusz przekracza limit wierszy lub kolumn.")
                    elif tag == "f":
                        raise CatalogError("Plik Excel zawiera formuły. Wklej wartości przed importem.")
    except CatalogError:
        raise
    except (BadZipFile, OSError, RuntimeError, ElementTree.ParseError, ValueError):
        raise CatalogError("Nie można odczytać pliku XLSX.") from None


def _read_xlsx(data):
    _validate_xlsx_zip(data)
    workbook = None
    try:
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
        sheet = workbook.worksheets[0]
        if (sheet.max_row is not None and sheet.max_row > MAX_ROWS + 1
                or sheet.max_column is not None and sheet.max_column > MAX_COLUMNS):
            raise CatalogError("Arkusz przekracza limit wierszy lub kolumn.")
        # Explicit cap also protects against missing or false Excel dimension metadata.
        # Worksheet dimensions are reset to avoid silently missing actual cells.
        sheet.reset_dimensions()
        def rows():
            for physical in sheet.iter_rows(max_row=MAX_ROWS + 2, max_col=MAX_COLUMNS + 1):
                if any(cell.data_type == "f" for cell in physical):
                    raise CatalogError("Plik Excel zawiera formuły. Wklej wartości przed importem.")
                yield [cell.value for cell in physical]
        # iter_rows with explicit max_row can pad blank rows. Bound and trim
        # those synthetic blanks before validating a normal short spreadsheet.
        material = []
        last_nonblank = 0
        for values in rows():
            material.append(values)
            if any(value not in (None, "") for value in values):
                last_nonblank = len(material)
        return _rows_to_catalog(material[:last_nonblank])
    except CatalogError:
        raise
    except Exception:
        raise CatalogError("Nie można odczytać pierwszego arkusza Excel.") from None
    finally:
        if workbook is not None:
            workbook.close()


def demo_catalog():
    """Clearly labeled, synthetic examples; no real listing or customer data."""
    return validate_catalog(pd.DataFrame([
        {"Товар": "PRZYKŁAD – organizer", "SKU": "DEMO-001", "Закупка PLN": 18,
         "Доставка PLN": 4, "Цена Allegro PLN": 49, "Комиссия %": 11},
        {"Товар": "PRZYKŁAD – uchwyt", "SKU": "DEMO-002", "Закупка PLN": 26,
         "Доставка PLN": 5, "Цена Allegro PLN": 32, "Комиссия %": 10},
        {"Товар": "PRZYKŁAD – akcesorium", "SKU": "DEMO-003", "Закупка PLN": 12,
         "Доставка PLN": 3, "Цена Allegro PLN": 0, "Комиссия %": 10},
    ]))


def export_catalog_backup(frame):
    """Versioned lossless backup of normalized INPUTS in their original order."""
    checked = validate_catalog(frame)
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "products": checked.rename(columns=BACKUP_FIELDS).to_dict(orient="records"),
    }
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise CatalogError("Kopia katalogu przekracza dozwolony rozmiar.")
    return data


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CatalogError("Kopia zawiera powtarzające się pola.")
        result[key] = value
    return result


def _invalid_json_constant(_):
    raise CatalogError("Kopia zawiera nieprawidłową liczbę.")


def _read_backup_json(data):
    try:
        payload = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_json_object,
                             parse_constant=_invalid_json_constant)
    except CatalogError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise CatalogError("Nie można odczytać kopii JSON.") from None
    if (not isinstance(payload, dict) or set(payload) != {"format", "version", "products"}
            or payload["format"] != BACKUP_FORMAT or type(payload["version"]) is not int
            or payload["version"] != BACKUP_VERSION):
        raise CatalogError("Nieobsługiwany format lub wersja kopii katalogu.")
    records = payload["products"]
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_ROWS:
        raise CatalogError("Nieprawidłowa liczba produktów w kopii katalogu.")
    expected = set(BACKUP_FIELDS.values())
    clean = []
    for record in records:
        if not isinstance(record, dict) or set(record) != expected:
            raise CatalogError("Kopia zawiera nieprawidłowe pola produktu.")
        if not all(isinstance(record[BACKUP_FIELDS[key]], str) for key in INPUTS[:2]):
            raise CatalogError("Nazwa i SKU w kopii muszą być tekstem.")
        for key in NUMERIC:
            value = record[BACKUP_FIELDS[key]]
            limit = 100 if key in ("Пошлина %", "Комиссия %") else 1_000_000_000
            if type(value) not in (int, float) or not 0 <= value <= limit:
                raise CatalogError("Nieprawidłowa kwota lub procent w kopii.")
        clean.append({key: record[field] for key, field in BACKUP_FIELDS.items()})
    return validate_catalog(pd.DataFrame(clean, columns=INPUTS))


def import_catalog(data, filename):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise CatalogError("Wybierz plik o rozmiarze do 5 MB.")
    if not isinstance(filename, str):
        raise CatalogError("Nieprawidłowa nazwa pliku.")
    if filename.lower().endswith(".csv"):
        return _read_csv(data)
    if filename.lower().endswith(".xlsx"):
        return _read_xlsx(data)
    if filename.lower().endswith(".json"):
        return _read_backup_json(data)
    raise CatalogError("Obsługiwane formaty: CSV, XLSX i kopia JSON.")


def merge_catalog(current, incoming, *, replace=False):
    current = validate_catalog(current, allow_empty=True)
    incoming = validate_catalog(incoming)
    if replace:
        return incoming.copy()
    # Do not silently deduplicate: SKU may be blank or shared by variants.
    return validate_catalog(pd.concat([current, incoming], ignore_index=True))


def localize_table(frame):
    result = frame.copy().rename(columns={**LABELS, **RESULT_LABELS})
    if RESULT_LABELS["Статус"] in result:
        result[RESULT_LABELS["Статус"]] = result[RESULT_LABELS["Статус"]].map(STATUS_LABELS)
    return result


def _write_text(cell, value):
    cell.value = str(value)
    # Product names/SKU may start with =, +, -, or @. Always serialize as text.
    cell.data_type = "s"


def export_polish_report(result, *, weak_margin=20, landed_purchase=False):
    """Values-only XLSX, reimportable by this module; no private/legacy sheets."""
    if len(result) > MAX_ROWS or not set(INPUTS + RESULT_COLUMNS).issubset(result.columns):
        raise CatalogError("Nieprawidłowy raport.")
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Analiza"
    display = localize_table(result[INPUTS + RESULT_COLUMNS])
    for column, name in enumerate(display.columns, start=1):
        cell = sheet.cell(1, column)
        _write_text(cell, name)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.column_dimensions[get_column_letter(column)].width = min(36, max(14, len(name) + 3))
    sheet.column_dimensions["A"].width = 38
    sheet.column_dimensions["B"].width = 18
    sheet.freeze_panes = "C2"
    for r, values in enumerate(display.itertuples(index=False, name=None), start=2):
        status = values[-1]
        fill = PatternFill("solid", fgColor=STATUS_COLORS.get(status, "FFFFFF"))
        for c, value in enumerate(values, start=1):
            cell = sheet.cell(r, c)
            if value is None or pd.isna(value):
                pass
            elif c in (1, 2, len(values)):
                _write_text(cell, value)
            else:
                cell.value = float(value)
                cell.number_format = "0.00"
            cell.fill = fill
    sheet.auto_filter.ref = sheet.dimensions
    methodology = workbook.create_sheet("Metodyka")
    notes = [
        "Wszystkie kwoty w PLN dotyczą jednej sztuki produktu.",
        "Stosuj tę samą podstawę VAT dla zakupu i sprzedaży. VAT podlegający odliczeniu nie jest kosztem.",
        "W trybie standardowym cło = (zakup + transport) × stawka cła; koszt obejmuje zakup, transport, cło, odprawę, dodatkowe koszty i nieodliczalny VAT.",
        "W trybie standardowym prowizja = cena sprzedaży × stawka procentowa + opłata stała.",
        "W trybie zakupu z transportem i cłem koszt = zakup + dodatkowe koszty, a prowizja = cena × stawka procentowa. Nie doliczamy ponownie opłaty stałej.",
        f"Wybrany tryb: {'zakup z transportem i cłem' if landed_purchase else 'standardowy'}. Próg marży: {weak_margin}%.",
        "Zysk = cena sprzedaży − koszt całkowity − prowizja. Marża = zysk / cena sprzedaży × 100.",
        "ROI = zysk / koszt całkowity × 100. Przy zerowym mianowniku pozostawiamy puste pole.",
        "Brak ceny oznacza pozycję niewycenioną; nie jest to potwierdzenie ceny Allegro ani rzeczywista sprzedaż.",
        "To model opłacalności, nie deklaracja podatkowa. Zweryfikuj własne stawki, zwroty, reklamy i opłaty.",
    ]
    methodology.column_dimensions["A"].width = 110
    for r, note in enumerate(notes, start=1):
        cell = methodology.cell(r, 1)
        _write_text(cell, note)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        methodology.row_dimensions[r].height = 30
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()
