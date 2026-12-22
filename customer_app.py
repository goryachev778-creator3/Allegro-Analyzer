"""Customer-safe, local-session MVP: no shared Neon, no persistent customer storage.

Run: streamlit run customer_app.py
The existing private operator application app.py is deliberately untouched.
"""
import hashlib

import pandas as pd
import streamlit as st

from analyzer import INPUTS, NUMERIC, calculate, export_excel, number, read_upload

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000

st.set_page_config(page_title="Allegro Analyzer — для продавцов", page_icon="📊", layout="wide")
st.title("Allegro Analyzer")
st.caption("Анализ прибыли по товарам Allegro. Данные остаются в текущей сессии, в общую базу не отправляются.")

with st.sidebar:
    st.header("Параметры")
    margin = st.number_input("Минимальная маржа, %", min_value=0, max_value=100, value=20)
    landed = st.checkbox("Закупка уже включает доставку и таможню", value=False)
    if st.button("Удалить данные этой сессии", type="secondary"):
        for key in ("customer_frame", "customer_upload_hash", "customer_edit"):
            st.session_state.pop(key, None)
        st.rerun()

st.info("Это отдельная клиентская версия. В ней нет доступа к рабочей базе владельца и чужим таблицам.")
uploaded = st.file_uploader("Загрузите собственную таблицу CSV или Excel", type=["csv", "xlsx"])

if uploaded is None and "customer_frame" not in st.session_state:
    st.write("Требуются колонки «Товар», «Закупка PLN», «Цена Allegro PLN», «Комиссия %». Остальные расходы можно заполнить в таблице.")
    st.download_button(
        "Скачать шаблон CSV",
        data=pd.DataFrame(columns=INPUTS).to_csv(index=False).encode("utf-8-sig"),
        file_name="allegro_template.csv",
        mime="text/csv",
    )
    st.stop()

if uploaded is not None:
    raw_bytes = uploaded.getvalue()
    if len(raw_bytes) > MAX_BYTES:
        st.error("Файл слишком большой (предел 5 МБ).")
        st.stop()
    incoming_hash = hashlib.sha256(raw_bytes).hexdigest()
    if st.session_state.get("customer_upload_hash") != incoming_hash:
        try:
            raw = read_upload(raw_bytes, uploaded.name)
            if raw.empty or len(raw) > MAX_ROWS:
                raise ValueError("Разрешено от 1 до 5000 товарных строк.")
            required = {"Товар", "Закупка PLN", "Цена Allegro PLN", "Комиссия %"}
            if not required.issubset(raw.columns):
                raise ValueError("Нет обязательных колонок: " + ", ".join(sorted(required - set(raw.columns))))
            frame = raw.reindex(columns=INPUTS, fill_value="").copy()
            frame["Товар"] = frame["Товар"].astype(str)
            if frame["Товар"].str.strip().eq("").any():
                raise ValueError("У каждого товара должно быть название.")
            for col in NUMERIC:
                frame[col] = frame[col].map(number)
            calculate(frame, landed_purchase=landed)
        except Exception as exc:
            st.error("Файл не принят: " + str(exc))
            st.stop()
        st.session_state["customer_frame"] = frame
        st.session_state["customer_upload_hash"] = incoming_hash
        st.session_state.pop("customer_edit", None)

frame = st.session_state["customer_frame"]
st.subheader("Себестоимость, цены и комиссии")
with st.form("customer_edit_form"):
    edited = st.data_editor(
        frame,
        num_rows="fixed",
        hide_index=True,
        width="stretch",
        column_config={
            "Товар": st.column_config.TextColumn("Товар", disabled=True),
            "SKU": st.column_config.TextColumn("SKU", disabled=True),
        },
        disabled=["Товар", "SKU"],
        key="customer_edit",
    )
    save = st.form_submit_button("Пересчитать")
if save:
    try:
        for col in NUMERIC:
            edited[col] = edited[col].map(number)
        calculate(edited, landed_purchase=landed)
        st.session_state["customer_frame"] = edited
        st.success("Таблица пересчитана в этой сессии.")
    except (ValueError, KeyError) as exc:
        st.error("Ошибка в данных: " + str(exc))

try:
    result = calculate(st.session_state["customer_frame"], weak_margin=margin, landed_purchase=landed)
    priced = result["Цена Allegro PLN"] > 0
    a, b, c = st.columns(3)
    a.metric("Товаров", len(result))
    b.metric("Без цены", int((~priced).sum()))
    c.metric("Сумма прибыли по 1 шт.", f'{result.loc[priced, "Прибыль PLN"].sum():,.2f} zł')
    st.dataframe(
        result[["Товар", "SKU", "Закупка PLN", "Цена Allegro PLN", "Комиссия %", "Комиссия всего PLN", "Себестоимость PLN", "Прибыль PLN", "Маржа %", "Статус"]],
        hide_index=True,
        width="stretch",
    )
    st.download_button(
        "Скачать полный отчёт Excel",
        data=export_excel(result, weak_margin=margin, landed_purchase=landed),
        file_name="allegro_analiza.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
except (ValueError, KeyError) as exc:
    st.error("Не удалось рассчитать анализ: " + str(exc))
