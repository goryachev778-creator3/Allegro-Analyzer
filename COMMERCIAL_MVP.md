# Allegro Analyzer — komercyjna wersja MVP (etap 1)

**Stan:** prototyp klienta do testów, NIE gotowy produkt SaaS do sprzedaży.

Uruchom niezależnie od prywatnego analizatora:

```bash
pip install -r requirements.txt
streamlit run customer_app.py
```

Wersja klienta przyjmuje wyłącznie własny CSV/XLSX, liczy koszty, prowizję, zysk i marżę oraz eksportuje raport XLSX. **Nie łączy się z prywatną bazą Neon i nie uruchamia Apify.** Dane są przechowywane wyłącznie w pamięci sesji Streamlit. Odświeżenie strony lub restart serwera może utracić dane — eksport jest konieczny.

Granice bezpieczeństwa: brak kont i abonamentów, brak trwałych danych klienta, brak rozdzielonych tenantów. **Nie publikuj `app.py` jako aplikacji dla klientów:** korzysta ze wspólnej bazy i nie ma izolacji użytkowników. Do płatnej wersji SaaS konieczne: logowanie, uprawnienia i izolacja danych, własna baza per klient/tenant + testy, limity transferu, kopie zapasowe/odtwarzanie, regulamin, polityka prywatności/RODO, płatności i obsługa błędów.

## Ścieżka do produktu

1. **MVP:** niezależny import i kalkulacja z eksportem (ten PR).
2. **Bezpieczeństwo:** konta, tenant_id wymuszane po stronie serwera, testy braku dostępu między klientami, dziennik operacji.
3. **Automatyzacja:** weryfikowane oferty Allegro, kategorie prowizji, brak fałszywych cen, koszty API za zgodą i twarde limity.
4. **Sprzedaż:** płatności, plan abonamentowy, wdrożenie i testy z 2–3 klientami.

Nie przenoś historii, zdjęć ani 108 prywatnych pozycji do środowiska klienta. Prawa do treści i licencję kodu należy sprawdzić przed publikacją komercyjną. Kod znajduje się obecnie w publicznym repozytorium GitHub.
