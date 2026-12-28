"""Commercial multi-user portal. Requires OIDC and separate restricted Postgres DB.

Run: streamlit run commercial_portal.py
The Polish presentation layer preserves the existing commercial storage schema.
"""
import hashlib

import pandas as pd
import streamlit as st

from analyzer import INPUTS, NUMERIC, calculate
from commercial_catalog import (
    CatalogError, LABELS, RESULT_LABELS, MAX_ROWS, empty_catalog, template_csv,
    import_catalog, merge_catalog, validate_catalog, localize_table,
    export_polish_report,
)
from commercial_storage import CommercialStorageError, tenant_from_claims, load_document, save_document

st.set_page_config(page_title="Allegro Analyzer — konto sprzedawcy", page_icon="📊", layout="wide")
st.title("Allegro Analyzer")
st.caption("Twój prywatny kalkulator opłacalności sprzedaży na Allegro.")


def clear_commercial_session():
    # Clear all commercial data and widget state on logout/account switch.
    for key in list(st.session_state.keys()):
        if isinstance(key, str) and key.startswith("commercial_"):
            del st.session_state[key]


def replace_draft(frame):
    st.session_state["commercial_frame"] = frame
    st.session_state["commercial_editor_epoch"] = st.session_state.get("commercial_editor_epoch", 0) + 1


# No unauthenticated DB or user data operations.
if not st.user.is_logged_in:
    clear_commercial_session()
    st.info("Zaloguj się, aby otworzyć swój prywatny katalog.")
    if st.button("Zaloguj się", type="primary"):
        st.login()
    st.stop()

try:
    tenant_key = tenant_from_claims(st.user)
except CommercialStorageError:
    clear_commercial_session()
    st.error("Brak potwierdzonej tożsamości. Zaloguj się ponownie.")
    if st.button("Wyloguj"):
        st.logout()
    st.stop()

if st.session_state.get("commercial_tenant") != tenant_key:
    clear_commercial_session()
    st.session_state["commercial_tenant"] = tenant_key
    st.session_state["commercial_editor_epoch"] = 0


with st.sidebar:
    st.write("Konto zalogowane")
    if st.button("Wyloguj"):
        clear_commercial_session()
        st.logout()
        st.stop()
    st.subheader("Założenia analizy")
    margin = st.number_input("Minimalna marża (%)", min_value=0, max_value=100, value=20,
                             key=f"commercial_margin_{tenant_key}")
    landed = st.checkbox("Koszt zakupu zawiera już transport i cło", value=False,
                         key=f"commercial_landed_{tenant_key}")
    if landed:
        st.caption("W tym trybie: zakup + dodatkowe koszty, prowizja procentowa bez opłaty stałej.")
    st.caption("Założenia obliczeń obowiązują w bieżącej sesji. Używaj porównywalnej podstawy VAT.")

if "commercial_frame" not in st.session_state:
    try:
        records, revision = load_document(tenant_key)
        frame = validate_catalog(pd.DataFrame(records), allow_empty=True) if records is not None else empty_catalog()
        st.session_state["commercial_revision"] = revision
        st.session_state["commercial_frame"] = frame
        st.session_state["commercial_draft"] = False
    except (CommercialStorageError, CatalogError):
        st.error("Nie udało się bezpiecznie wczytać zapisanego katalogu. Spróbuj ponownie później.")
        st.stop()

notice = st.session_state.pop("commercial_notice", None)
if notice:
    st.success(notice)

st.subheader("Twój katalog")
if st.session_state.get("commercial_draft"):
    st.warning("Masz niezapisane zmiany. Zapisz katalog, aby zachować je na swoim koncie.")
elif st.session_state["commercial_revision"] is not None:
    st.caption("Katalog został zapisany na Twoim koncie.")
else:
    st.caption("Dodaj pierwszy produkt lub zaimportuj plik.")

with st.expander("Import produktów z CSV lub XLSX", expanded=st.session_state["commercial_frame"].empty):
    st.download_button("Pobierz polski szablon CSV", data=template_csv(),
                       file_name="allegro_szablon.csv", mime="text/csv",
                       key=f"commercial_template_{tenant_key}", on_click="ignore")
    st.caption(f"Do {MAX_ROWS} produktów i 5 MB. Uzupełnij dane w PLN; kolumny raportu można zaimportować ponownie.")
    st.caption("SKU z zerami na początku zapisz w Excelu jako tekst. Formuły zastąp wartościami. Zapisz zmiany w tabeli przed zastosowaniem importu.")
    uploaded = st.file_uploader("Wczytaj plik CSV lub XLSX", type=["csv", "xlsx"], max_upload_size=5,
                                key=f"commercial_upload_{tenant_key}")
    if uploaded is not None:
        data = uploaded.getvalue()
        digest = hashlib.sha256(uploaded.name.lower().encode("utf-8") + b"\0" + data).hexdigest()
        if digest != st.session_state.get("commercial_preview_hash"):
            st.session_state["commercial_preview_hash"] = digest
            st.session_state.pop("commercial_preview_frame", None)
            st.session_state.pop("commercial_preview_error", None)
            try:
                st.session_state["commercial_preview_frame"] = import_catalog(data, uploaded.name)
            except CatalogError as exc:
                st.session_state["commercial_preview_error"] = str(exc)
        if "commercial_preview_error" in st.session_state:
            st.error(st.session_state["commercial_preview_error"])
        elif digest == st.session_state.get("commercial_upload_hash"):
            st.info("Ten plik został już zastosowany w tej sesji.")
        elif "commercial_preview_frame" in st.session_state:
            incoming = st.session_state["commercial_preview_frame"]
            st.write(f"Podgląd: {len(incoming)} produktów")
            st.dataframe(localize_table(incoming.head(5)), hide_index=True, width="stretch")
            current = st.session_state["commercial_frame"]
            mode = st.radio("Sposób importu", ["Dodaj do katalogu", "Zastąp katalog"],
                            key=f"commercial_import_mode_{tenant_key}_{digest}") if not current.empty else "Dodaj do katalogu"
            confirmed = True
            if mode == "Zastąp katalog":
                confirmed = st.checkbox("Rozumiem, że zastąpię bieżący katalog po zapisaniu.",
                                        key=f"commercial_import_confirm_{tenant_key}_{digest}")
            if st.button("Zastosuj import", type="primary", disabled=not confirmed,
                         key=f"commercial_import_apply_{tenant_key}_{digest}"):
                try:
                    draft = merge_catalog(current, incoming, replace=mode == "Zastąp katalog")
                    replace_draft(draft)
                    st.session_state["commercial_upload_hash"] = digest
                    st.session_state["commercial_draft"] = True
                    st.session_state["commercial_notice"] = "Import przygotowany. Zapisz katalog poniżej."
                    st.rerun()
                except CatalogError as exc:
                    st.error(str(exc))

frame = st.session_state["commercial_frame"]
st.caption("Dodawaj i usuwaj pozycje w tabeli. Nazwa produktu jest obowiązkowa; puste kwoty oznaczają 0.")
editor_epoch = st.session_state.get("commercial_editor_epoch", 0)
config = {col: st.column_config.NumberColumn(LABELS[col], min_value=0,
          max_value=100 if col in ("Пошлина %", "Комиссия %") else 1_000_000_000,
          format="%.2f") for col in NUMERIC}
config.update({
    "Товар": st.column_config.TextColumn(LABELS["Товар"], required=True, max_chars=500, width="large"),
    "SKU": st.column_config.TextColumn("SKU", max_chars=200),
})
with st.form(f"commercial_editor_form_{tenant_key}_{editor_epoch}"):
    edited = st.data_editor(
        frame, hide_index=True, num_rows="dynamic", width="stretch", column_config=config,
        key=f"commercial_editor_{tenant_key}_{editor_epoch}",
    )
    save_clicked = st.form_submit_button("Zapisz produkty i przelicz", type="primary")

if save_clicked:
    validated = None
    try:
        validated = validate_catalog(edited)
        calculate(validated, weak_margin=margin, landed_purchase=landed)
        new_revision = save_document(tenant_key, validated.to_dict(orient="records"),
                                     st.session_state["commercial_revision"])
        st.session_state["commercial_revision"] = new_revision
        replace_draft(validated)
        st.session_state["commercial_draft"] = False
        st.session_state["commercial_notice"] = "Zapisano katalog wyłącznie na Twoim koncie."
        st.rerun()
    except CatalogError as exc:
        st.error(str(exc))
    except (ValueError, KeyError, CommercialStorageError):
        st.error("Nie zapisano katalogu. Sprawdź połączenie lub spróbuj ponownie. W razie konfliktu pobierz kopię zmian przed odświeżeniem strony.")
        if validated is not None:
            st.download_button("Pobierz kopię niezapisanych zmian",
                               data=export_polish_report(calculate(validated, weak_margin=margin, landed_purchase=landed),
                                                         weak_margin=margin, landed_purchase=landed),
                               file_name="allegro_niezapisane_zmiany.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               key=f"commercial_recovery_{tenant_key}", on_click="ignore")

if frame.empty:
    st.info("Dodaj produkt w tabeli albo wczytaj plik, aby rozpocząć analizę.")
    st.stop()

try:
    result = calculate(frame, weak_margin=margin, landed_purchase=landed)
    sale = result["Цена Allegro PLN"] > 0
    a, b, c = st.columns(3)
    a.metric("Produkty", len(result))
    b.metric("Bez ceny", int((~sale).sum()))
    profit = result.loc[sale, "Прибыль PLN"].sum()
    c.metric("Zysk za 1 szt. każdej wycenionej pozycji", f"{profit:,.2f} zł".replace(",", " "))
    st.subheader("Wyniki opłacalności")
    visible = ["Товар", "SKU", "Закупка PLN", "Цена Allegro PLN", "Комиссия %",
               "Комиссия всего PLN", "Прибыль PLN", "Маржа %", "Статус"]
    st.dataframe(localize_table(result[visible]), hide_index=True, width="stretch",
                 column_config={RESULT_LABELS["Маржа %"]: st.column_config.NumberColumn(format="%.2f %%")})
    st.download_button("Pobierz polski raport Excel",
                       data=export_polish_report(result, weak_margin=margin, landed_purchase=landed),
                       file_name="allegro_raport.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       key=f"commercial_report_{tenant_key}", on_click="ignore")
    st.caption("Kalkulacja na podstawie wprowadzonych kwot. Ceny i stawki nie są automatycznie pobierane z Allegro.")
except (ValueError, KeyError, CatalogError):
    st.error("Nie udało się przeliczyć katalogu. Sprawdź wprowadzone dane.")
