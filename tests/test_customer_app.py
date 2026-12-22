"""Commercial customer MVP safety regression tests."""
import ast
from pathlib import Path
import pandas as pd
from analyzer import INPUTS, calculate


APP = Path(__file__).resolve().parents[1] / "customer_app.py"


def test_customer_app_can_parse_and_has_no_owner_database_access():
    source = APP.read_text(encoding="utf-8")
    ast.parse(source)
    prohibited = ["ALLEGRO_DATABASE_URL", "state_connection(", "load_analysis(", "save_analysis(", "save_sales_patch(", "import storage", "from storage import", "APIFY_TOKEN"]
    assert not any(token in source for token in prohibited)
    assert 'st.session_state["customer_frame"]' in source
    assert 'st.file_uploader(' in source
    assert 'st.download_button(' in source


def test_pricing_calculation_for_customer():
    row = {name: 0.0 for name in INPUTS[2:]}
    row.update({"Товар": "Test", "SKU": "TEST-001", "Закупка PLN": 30, "Цена Allegro PLN": 100, "Комиссия %": 10})
    out = calculate(pd.DataFrame([row]))
    assert len(out) == 1
    assert out.iloc[0]["Прибыль PLN"] == 60
    assert out.iloc[0]["Маржа %"] == 60


def test_customer_template_uses_only_public_columns():
    source = APP.read_text(encoding="utf-8")
    assert "pd.DataFrame(columns=INPUTS)" in source
    assert "MAX_BYTES" in source and "MAX_ROWS" in source
