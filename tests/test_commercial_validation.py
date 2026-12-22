"""Validate all customer records and block accidental reuse of the private DB."""
import pytest

import commercial_storage as store


@pytest.fixture
def no_database(monkeypatch):
    monkeypatch.setattr(store, "_open_connection", lambda: pytest.fail("No DB calls for invalid data"))


@pytest.mark.parametrize("record", [
    {"Товар": "Product", "Фото Komertia": "private-data"},
    {"Товар": ""},
    {"Товар": "X" * 501},
    {"Товар": "Product", "SKU": "Y" * 201},
    {"Товар": "Product", "Комиссия %": 101},
    {"Товар": "Product", "Пошлина %": 101},
    {"Товар": "Product", "Цена Allegro PLN": -1},
    {"Товар": "Product", "Цена Allegro PLN": float("nan")},
    {"Товар": "Product", "Цена Allegro PLN": float("inf")},
    {"Товар": "Product", "Цена Allegro PLN": "99.99"},
    {"Товар": "Product", "Закупка PLN": True},
    {"Товар": "Product", "Закупка PLN": 1_000_000_001},
])
def test_bad_row_rejected_without_database(no_database, record):
    with pytest.raises(store.CommercialStorageError):
        store.save_document("a" * 64, [record], None)


def test_partial_legacy_customer_record_still_valid():
    assert store.validate_customer_rows([{"Товар": "Old catalog entry"}]) == [{"Товар": "Old catalog entry"}]


def test_customer_db_must_not_point_to_private_database_even_with_new_password(monkeypatch):
    monkeypatch.setenv(
        "ALLEGRO_DATABASE_URL",
        "postgresql://private:secret@my-endpoint.neon.tech/personal?sslmode=require",
    )
    monkeypatch.setenv(
        "COMMERCIAL_DATABASE_URL",
        "postgresql://client:different@my-endpoint.neon.tech:5432/personal?sslmode=verify-full",
    )
    with pytest.raises(store.CommercialStorageError, match="отдельной"):
        store.commercial_database_url()


def test_separate_database_is_allowed(monkeypatch):
    monkeypatch.setenv(
        "ALLEGRO_DATABASE_URL",
        "postgresql://private:secret@my-endpoint.neon.tech/personal?sslmode=require",
    )
    commercial = "postgresql://client:secret@other-endpoint.neon.tech/commercial?sslmode=verify-full"
    monkeypatch.setenv("COMMERCIAL_DATABASE_URL", commercial)
    assert store.commercial_database_url() == commercial
