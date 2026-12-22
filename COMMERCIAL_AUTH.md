# Allegro Analyzer SaaS — etap 2: uwierzytelnianie i izolacja kont

**Status: kod przygotowany do testów, NIE wdrożony produkcyjnie i NIE gotowy do sprzedaży.**

Nowy punkt wejścia: `streamlit run commercial_portal.py`. Prywatne `app.py` i baza 108 pozycji pozostają bez zmian. Oddzielny `customer_app.py` to wyłącznie MVP bez logowania.

## Konfiguracja — administrator, nie klient

1. Stwórz **oddzielny projekt/bazę PostgreSQL**, nie NARZIVO-Analyzer. Tylko w nowej bazie wykonaj `migrations/20261222_commercial_tenants.sql` jako administrator.
2. Stwórz osobną rolę aplikacyjną: bez `SUPERUSER`, `BYPASSRLS`, `CREATEROLE`, `CREATEDB` i bez uprawnień właściciela tabeli. Nadaj tylko `USAGE` schematu oraz `SELECT, INSERT, UPDATE, DELETE` dla `public.commercial_customer_documents`.
3. Skonfiguruj dostawcę OpenID Connect (OIDC) i przekierowanie z domeny nowej aplikacji. Streamlit 1.55 obsługuje `st.login()`, `st.user`, `st.logout()`. Sekrety trzymaj **wyłącznie** w konfiguracji nowego wdrożenia (nie w GitHub):
   ```toml
   COMMERCIAL_DATABASE_URL = "postgresql://APP_USER:APP_PASSWORD@COMMERCIAL_HOST/COMMERCIAL_DB?sslmode=verify-full"

   [auth]
   redirect_uri = "https://YOUR-COMMERCIAL-APP.streamlit.app/oauth2callback"
   cookie_secret = "LONG_RANDOM_SECRET"

   [auth.provider]
   client_id = "OIDC_CLIENT_ID"
   client_secret = "OIDC_CLIENT_SECRET"
   server_metadata_url = "https://OIDC_PROVIDER/.well-known/openid-configuration"
   ```
   **Uwaga:** schemat konfiguracji `[auth.provider]` zależy od wybranego dostawcy. Zweryfikuj i dostosuj do dokumentacji Streamlit przed uruchomieniem; nie używaj przykładu bez sprawdzenia.
4. Uruchom `streamlit run commercial_portal.py` w **oddzielnym** środowisku. Nigdy nie wystawiaj klientom `app.py`.

## Gwarancje warstwy kodu

- Niezalogowany użytkownik zatrzymuje się przed każdym odczytem bazy.
- Tenant pochodzi z zweryfikowanego OIDC `iss + sub`, nie z tekstu podanego przez użytkownika lub adresu e-mail.
- W każdym połączeniu SQL następuje włączenie kontekstu tenanta **lokalnie do transakcji**.
- RLS na tabeli wymusza odczyt/zapis tylko własnego tenanta, nawet bez filtru SQL; weryfikowane jest `FORCE ROW LEVEL SECURITY` i brak uprzywilejowanej roli.
- Zapis używa blokady wersji. Równoczesna modyfikacja nie może cicho nadpisać wcześniejszej.
- Nie można użyć tej samej jawnej konfiguracji URL co prywatnej bazy, jednak to NIE zastępuje użycia odrębnego projektu, osobnych poświadczeń i inspekcji roli.
- Brak funkcji płatnych / Apify i brak bezpośredniej migracji danych prywatnych.

## Brakujące warunki sprzedaży

- Testy integracyjne na osobnej, nieprodukcyjnej bazie, dwiema realnymi tożsamościami i rolą RLS bez obejścia (odczyt/UPDATE/INSERT/DELETE innego użytkownika ma się nie udać).
- Weryfikacja dostawcy OIDC, wygasania sesji, przywracania konta, odzyskiwania i usuwania danych klienta.
- Zabezpieczenie połączeń, limitów wydajności i wycieku wielkich eksportów przy kilkudziesięciu kontach.
- Przegląd prawny RODO, regulamin, polityka prywatności, rozliczenia abonamentu, kopie i odtwarzanie.
- Backendowa walidacja kompletnego formatu dokumentu oraz audit log przed publicznym uruchomieniem.

**Żadnych płatności, zmian produkcyjnej bazy ani migracji 108 pozycji w ramach tego etapu.**
