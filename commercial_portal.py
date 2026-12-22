"""Commercial multi-user portal. Requires OIDC and separate restricted Postgres DB.

Run: streamlit run commercial_portal.py
It does not import storage.py, app.py, or any personal operator data.
"""
import hashlib

import pandas as pd
import streamlit as st

from analyzer import INPUTS, NUMERIC, calculate, export_excel, number, read_upload
from commercial_storage import CommercialStorageError, tenant_from_claims, load_document, save_document

st.set_page_config(page_title="Allegro Analyzer — konto sprzedawcy", page_icon="📊", layout="wide")
st.title("Allegro Analyzer")
st.caption("Prywatna analiza opłacalności sprzedaży na Allegro.")

# No unauthenticated DB or user data operations.
if not st.user.is_logged_in:
    st.info("Zaloguj się, aby otworzyć swój prywatny katalog.")
    if st.button("Zaloguj się", type="primary"):
        st.login()
    st.stop()

try:
    tenant_key = tenant_from_claims(st.user)
except CommercialStorageError:
    st.error("Brak potwierdzonej tożsamości. Zaloguj się ponownie.")
    if st.button("Wyloguj"):
        st.logout()
    st.stop()

if st.session_state.get("commercial_tenant") != tenant_key:
    # Never carry a previous user's browser-session data into another account.
    for key in ("commercial_frame", "commercial_revision", "commercial_editor", "commercial_upload_hash"):
        st.session_state.pop(key, None)
    st.session_state["commercial_tenant"] = tenant_key

with st.sidebar:
    st.write("Konto zalogowane")
    if st.button("Wyloguj"):
        for key in ("commercial_frame", "commercial_revision", "commercial_editor", "commercial_upload_hash"):
            st.session_state.pop(key, None)
        st.logout()
    margin = st.number_input("Minimalna marża (%)", min_value=0, max_value=100, value=20)
    landed = st.checkbox("Koszt zakupu zawiera już transport i cło", value=False)

if "commercial_frame" not in st.session_state:
    try:
        records, revision = load_document(tenant_key)
        st.session_state["commercial_revision"] = revision
        st.session_state["commercial_frame"] = (
            pd.DataFrame(records).reindex(columns=INPUTS, fill_value="")
            if records is not None else pd.DataFrame(columns=INPUTS)
        )
    except CommercialStorageError as exc:
        st.error(str(exc))
        st.stop()

st.subheader("Twój katalog")
st.download_button(
    "Szablon CSV",
    data=pd.DataFrame(columns=INPUTS).to_csv(index=False).encode("utf-8-sig"),
    file_name="allegro_sprzedaz_szablon.csv", mime="text/csv",
)

uploaded = st.file_uploader("Wczytaj własny plik CSV lub XLSX", type=["csv", "xlsx"])
if uploaded is not None:
    data = uploaded.getvalue()
    if len(data) > 5 * 1024 * 1024:
        st.error("Maksymalny rozmiar pliku to 5 MB.")
        st.stop()
    digest = hashlib.sha256(data).hexdigest()
    if digest != st.session_state.get("commercial_upload_hash"):
        try:
            frame = read_upload(data, uploaded.name)
            if frame.empty or len(frame) > 5000:
                raise ValueError("Dopuszczalny katalog: od 1 do 5000 produktów.")
            required = {"Товар", "Закупка PLN", "Цена Allegro PLN", "Комиссия %"}
            if not required.issubset(frame.columns):
                raise ValueError("Brakuje wymaganych kolumn w szablonie.")
            frame = frame.reindex(columns=INPUTS, fill_value="").copy()
            if frame["Товар"].astype(str).str.strip().eq("").any():
                raise ValueError("Wszystkie produkty muszą mieć nazwę.")
            for col in NUMERIC:
                frame[col] = frame[col].map(number)
            calculate(frame, landed_purchase=landed)
            st.session_state["commercial_frame"] = frame
            st.session_state["commercial_upload_hash"] = digest
            st.session_state.pop("commercial_editor", None)
        except (ValueError, KeyError) as exc:
            st.error("Błąd importu: " + str(exc))
            st.stop()

frame = st.session_state["commercial_frame"]
if frame.empty:
    st.info("Zaimportuj produkty, aby rozpocząć analizę.")
    st.stop()

with st.form("commercial_editor_form"):
    edited = st.data_editor(
        frame, hide_index=True, num_rows="fixed", width="stretch",
        disabled=["Товар", "SKU"], key="commercial_editor",
    )
    save_clicked = st.form_submit_button("Zapisz produkty i przelicz", type="primary")

if save_clicked:
    try:
        validated = edited.copy()
        for col in NUMERIC:
            validated[col] = validated[col].map(number)
        calculate(validated, landed_purchase=landed)
        new_revision = save_document(
            tenant_key, validated.reindex(columns=INPUTS).to_dict(orient="records"),
            st.session_state["commercial_revision"],
        )
        st.session_state["commercial_revision"] = new_revision
        st.session_state["commercial_frame"] = validated
        st.success("Zapisano tylko na Twoim koncie.")
    except (ValueError, KeyError, CommercialStorageError) as exc:
        st.error("Nie zapisano: " + str(exc))

try:
    result = calculate(st.session_state["commercial_frame"], weak_margin=margin, landed_purchase=landed)
    sale = result["Цена Allegro PLN"] > 0
    a, b, c = st.columns(3)
    a.metric("Produkty", len(result))
    b.metric("Bez ceny", int((~sale).sum()))
    c.metric("Zysk za 1 szt. każdej wycenionej pozycji", f'{result.loc[sale, "Прибыль PLN"].sum():,.2f} zł')
    st.dataframe(
        result[["Товар", "SKU", "Закупка PLN", "Цена Allegro PLN", "Комиссия %", "Комиссия всего PLN", "Прибыль PLN", "Маржа %", "Статус"]],
        hide_index=True, width="stretch",
    )
    st.download_button(
        "Pobierz raport Excel", data=export_excel(result, weak_margin=margin, landed_purchase=landed),
        file_name="allegro_raport.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
except (ValueError, KeyError) as exc:
    st.error("Błąd obliczeń: " + str(exc))
