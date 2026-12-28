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
    export_polish_report, export_catalog_backup, demo_catalog,
)
from commercial_storage import (
    CommercialStorageError, tenant_from_claims, load_document, save_document, clear_document,
)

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
    st.markdown("Dodaj produkty lub plik z kosztami, oblicz marżę i pobierz raport Excel. "
                "Nie potrzebujesz połączenia z kontem Allegro, aby wykonać kalkulację.")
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
    st.session_state["commercial_widget_epoch"] = 0

# A reload/clear discards all previously staged catalog widgets and previews
# before any of the widgets are instantiated again. The notice is only retained
# for the same verified tenant, never across account switches.
if "commercial_pending_reload" in st.session_state:
    reload_notice = st.session_state["commercial_pending_reload"]
    next_widget_epoch = st.session_state.get("commercial_widget_epoch", 0) + 1
    clear_commercial_session()
    st.session_state["commercial_tenant"] = tenant_key
    st.session_state["commercial_editor_epoch"] = 0
    st.session_state["commercial_widget_epoch"] = next_widget_epoch
    st.session_state["commercial_notice"] = reload_notice

# Rotate widget keys even when the tenant is unchanged, so old frontend form
# values, uploads and confirmations cannot reappear after reload or clear.
widget_scope = f"{tenant_key}_{st.session_state.get('commercial_widget_epoch', 0)}"


def request_catalog_reload(notice):
    st.session_state["commercial_pending_reload"] = notice
    st.rerun()


with st.sidebar:
    st.write("Konto zalogowane")
    if st.button("Wyloguj"):
        clear_commercial_session()
        st.logout()
        st.stop()
    st.subheader("Założenia analizy")
    margin = st.number_input("Minimalna marża (%)", min_value=0, max_value=100, value=20,
                             key=f"commercial_margin_{widget_scope}")
    landed = st.checkbox("Koszt zakupu zawiera już transport i cło", value=False,
                         key=f"commercial_landed_{widget_scope}")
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

if st.session_state["commercial_frame"].empty:
    st.markdown("**Rozpocznij analizę:** dodaj produkt w tabeli, wczytaj plik lub wypróbuj przykładowy katalog.")
    if st.button("Wypróbuj 3 przykładowe produkty", key=f"commercial_demo_{widget_scope}"):
        replace_draft(demo_catalog())
        st.session_state["commercial_draft"] = True
        st.session_state["commercial_demo_draft"] = True
        st.rerun()
if st.session_state.get("commercial_demo_draft"):
    st.warning("Przykładowe nazwy, koszty, ceny i prowizje są fikcyjne. Nie zapisuj ich jako rzeczywistych danych handlowych.")

with st.expander("Import produktów lub przywrócenie kopii", expanded=st.session_state["commercial_frame"].empty):
    st.download_button("Pobierz polski szablon CSV", data=template_csv(),
                       file_name="allegro_szablon.csv", mime="text/csv",
                       key=f"commercial_template_{widget_scope}", on_click="ignore")
    st.caption(f"CSV, XLSX lub kopia JSON z aplikacji: do {MAX_ROWS} produktów i 5 MB. Kwoty w PLN.")
    st.caption("SKU z zerami na początku zapisz w Excelu jako tekst. Formuły zastąp wartościami. Zapisz zmiany w tabeli przed zastosowaniem importu.")
    uploaded = st.file_uploader("Wczytaj CSV, XLSX lub kopię JSON", type=["csv", "xlsx", "json"], max_upload_size=5,
                                key=f"commercial_upload_{widget_scope}")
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
                            key=f"commercial_import_mode_{widget_scope}_{digest}") if not current.empty else "Dodaj do katalogu"
            confirmed = True
            if mode == "Zastąp katalog":
                confirmed = st.checkbox("Rozumiem, że zastąpię bieżący katalog po zapisaniu.",
                                        key=f"commercial_import_confirm_{widget_scope}_{digest}")
            if st.button("Zastosuj import", type="primary", disabled=not confirmed,
                         key=f"commercial_import_apply_{widget_scope}_{digest}"):
                try:
                    draft = merge_catalog(current, incoming, replace=mode == "Zastąp katalog")
                    replace_draft(draft)
                    st.session_state["commercial_upload_hash"] = digest
                    st.session_state["commercial_draft"] = True
                    if mode == "Zastąp katalog":
                        st.session_state.pop("commercial_demo_draft", None)
                    st.session_state["commercial_notice"] = "Import przygotowany. Zapisz katalog poniżej."
                    st.rerun()
                except CatalogError as exc:
                    st.error(str(exc))

frame = st.session_state["commercial_frame"]

with st.expander("Kopia, odświeżenie i czyszczenie katalogu"):
    st.caption("Kopia JSON zawiera wszystkie pola i kolejność produktów z bieżącego katalogu, "
               "bez danych logowania. Nie obejmuje niezastosowanych zmian w edytorze ani ustawień sesji. "
               "Zapisz ją w bezpiecznym miejscu; może zawierać dane handlowe.")
    if not frame.empty:
        st.download_button("Pobierz kopię katalogu (JSON)", data=export_catalog_backup(frame),
                           file_name="allegro_kopia_katalogu.json", mime="application/json",
                           key=f"commercial_backup_{widget_scope}", on_click="ignore")
    st.caption("Aby przywrócić kopię, wczytaj plik JSON w sekcji Import, wybierz zastąpienie katalogu i zapisz.")
    reload_confirm = st.checkbox("Rozumiem, że odświeżenie odrzuci niezapisane zmiany.",
                                 key=f"commercial_reload_confirm_{widget_scope}")
    if st.button("Pobierz najnowszy katalog z konta", disabled=not reload_confirm,
                 key=f"commercial_reload_{widget_scope}"):
        request_catalog_reload("Wczytano aktualny zapis z konta.")
    if st.session_state["commercial_revision"] is not None:
        st.divider()
        st.write("**Wyczyść zapisany katalog**")
        st.caption("Usuwa wszystkie produkty z aktywnego katalogu na Twoim koncie. "
                   "Nie usuwa konta logowania ani historycznych kopii bazy. Przed czyszczeniem pobierz kopię.")
        clear_confirm = st.checkbox("Potwierdzam usunięcie wszystkich zapisanych produktów.",
                                    key=f"commercial_clear_confirm_{widget_scope}")
        if st.button("Wyczyść katalog", disabled=not clear_confirm,
                     key=f"commercial_clear_{widget_scope}"):
            try:
                clear_document(tenant_key, st.session_state["commercial_revision"])
            except CommercialStorageError:
                st.error("Nie wyczyszczono katalogu. Sprawdź połączenie lub wczytaj aktualny zapis i ponownie potwierdź.")
            else:
                request_catalog_reload("Zapisany katalog został wyczyszczony.")

st.caption("Dodawaj i usuwaj pozycje w tabeli. Nazwa produktu jest obowiązkowa; puste kwoty oznaczają 0.")
editor_epoch = st.session_state.get("commercial_editor_epoch", 0)
config = {col: st.column_config.NumberColumn(LABELS[col], min_value=0,
          max_value=100 if col in ("Пошлина %", "Комиссия %") else 1_000_000_000,
          format="%.2f") for col in NUMERIC}
config.update({
    "Товар": st.column_config.TextColumn(LABELS["Товар"], required=True, max_chars=500, width="large"),
    "SKU": st.column_config.TextColumn("SKU", max_chars=200),
})
with st.form(f"commercial_editor_form_{widget_scope}_{editor_epoch}"):
    edited = st.data_editor(
        frame, hide_index=True, num_rows="dynamic", width="stretch", column_config=config,
        key=f"commercial_editor_{widget_scope}_{editor_epoch}",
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
        st.session_state.pop("commercial_demo_draft", None)
        st.session_state["commercial_notice"] = "Zapisano katalog wyłącznie na Twoim koncie."
        st.rerun()
    except CatalogError as exc:
        st.error(str(exc))
    except (ValueError, KeyError, CommercialStorageError):
        st.error("Nie zapisano katalogu. Sprawdź połączenie lub spróbuj ponownie. W razie konfliktu pobierz kopię zmian przed odświeżeniem strony.")
        if validated is not None:
            st.download_button("Pobierz kopię niezapisanych zmian",
                               data=export_catalog_backup(validated),
                               file_name="allegro_niezapisane_zmiany.json",
                               mime="application/json",
                               key=f"commercial_recovery_{widget_scope}", on_click="ignore")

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
                       key=f"commercial_report_{widget_scope}", on_click="ignore")
    st.caption("Kalkulacja na podstawie wprowadzonych kwot. Ceny i stawki nie są automatycznie pobierane z Allegro.")
except (ValueError, KeyError, CatalogError):
    st.error("Nie udało się przeliczyć katalogu. Sprawdź wprowadzone dane.")
