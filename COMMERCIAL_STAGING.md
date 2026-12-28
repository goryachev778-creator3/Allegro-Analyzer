# Commercial SaaS — staging launch checklist

**Status:** deployment runbook, not evidence that a commercial cloud environment has been created.

## Hard separation

- **Private owner application:** `app.py` / current Neon database / original 108 records. **Do not edit or reuse.**
- **Commercial staging:** separate PostgreSQL **project** and deployment, application entrypoint `commercial_portal.py`; never copy Komertia pictures or owner data.
- The GitHub repository is **public**. Never commit secrets, customer files, connection strings or downloaded production data.

## Staging administrator actions (new resources only)

1. Create a **new Neon project and database** for staging; note its project name without pasting credentials into chat or GitHub.
2. Run `migrations/20261222_commercial_tenants.sql` **only on that new project**, as the migration administrator. Never run this script on the personal Neon project.
3. Create a distinct application DB role, **not** the migration owner and without SUPERUSER, BYPASSRLS, CREATEROLE, CREATEDB. Grant USAGE on schema public and only SELECT, INSERT, UPDATE, DELETE on `public.commercial_customer_documents`.
4. Run `python commercial_preflight.py` with that restricted app role configured as `COMMERCIAL_DATABASE_URL`, and do not provide `ALLEGRO_DATABASE_URL` to the commercial deployment. Preflight only reads schema/permissions; it cannot provision the database.
5. Configure a separate Streamlit deployment using `commercial_portal.py` as entrypoint and `COMMERCIAL_DATABASE_URL` in its **private secrets**. Configure OpenID Connect (OIDC) under Streamlit `[auth]` in secrets, using the exact staging application's `/oauth2callback` redirect URI. See `COMMERCIAL_AUTH.md`. This is not a request to change current owner Streamlit settings.
6. Do not configure payments, publish a sales link or invite real customers until the tests below pass.

## Two-user acceptance test (staging only)

Use two different **real OIDC identities**, A and B, and non-sensitive dummy products.

| Test | Expected result |
|---|---|
| Open staging while logged out | Cannot load any product catalog |
| Log in as A, import dummy CSV, save | A's data persists across reload |
| Log out A; log in as B in same browser | No A catalog visible; B starts empty |
| Import and save B product, reload | Only B product is visible |
| Return to A | Only A product exists |
| Edit A document from two concurrent tabs | Second stale write rejected |
| Export A report, inspect workbook | Contains only A's product |
| Disconnect/restart app | Stored customer data remains in staging PostgreSQL |
| Account logout | Session no longer reveals previous user's data |

**STOP:** Any cross-account data visibility, permission failure, silent data loss, or incorrect redirect = no sale/public rollout.

## Costs and credentials

Staging Neon and identity providers may have free plans and paid limits; do not activate paid billing, Apify runs, or third-party services without explicit approval. Configure limits before testing. The CI PostgreSQL integration checks run on an ephemeral GitHub Actions service and never touch staging or private Neon.

## Next release gates

1. Confirm real OIDC login/logout and two-account isolation in staging.
2. Add documented backup/restore and customer account deletion/export.
3. Add subscription enforcement and payment-provider webhook verification.
4. Only then enable automated Allegro price matching with per-account usage caps.

The staging checklist is operational guidance: existing GitHub tests **do not** prove the hosted OIDC redirect and cloud database environment work.

## Restricted staging credential — current workflow

The old `commercial_role_bootstrap.py --apply` command is deliberately retired.
Never send a permanent password through SQL `ALTER ROLE ... PASSWORD` or print
it in Terminal. Password rotation must use the Neon Console/API for **only**
the existing restricted application role, not the database owner. Do not add a
second managed role with wider privileges. The administrator credential stays
on the private local machine.

For the existing separate staging project, complete the reviewed Stage 4 local
workflow: verify the exact staging host, use the new Neon-generated password,
store it privately, and test the limited role with rollback-only dummy data.
Do not declare readiness unless the local result confirms success. No
administrator credentials, personal data or permanent passwords in GitHub.

Set these in the new deployment's private configuration, not the owner app:

- `COMMERCIAL_EXPECTED_HOST`: the exact approved staging Neon hostname.
- `COMMERCIAL_DATABASE_URL`: the restricted `allegro_saas_app` role on
  `allegro_saas` at that same host, with `sslmode=verify-full` and
  `channel_binding=require`. The client defaults to the system public CA store
  using `sslrootcert=system`; use a trusted CA file only when required by the
  environment. Do not downgrade TLS or bypass certificate verification.
- No inherited libpq `PG*` connection settings or private owner database URL.

Run `python commercial_preflight.py` in the intended environment. Both
preflight and each tenant transaction now verify all restricted role flags,
absence of role memberships, forced RLS, table grants and the exact tenant
policy before accessing the catalog. Unknown host, role, database or policy is
a deployment blocker. CI uses its disposable loopback database, not Neon.

Then configure hosted OIDC and manually verify two real client sessions.
The Stage 3 dummy tenant contexts do not substitute for two real logged-in
accounts. Do not publish, invite customers or activate billing before the
acceptance checklist passes.

## Self-service catalog operations — release 40

- A newly logged-in seller starts with an empty private catalog. They can try
  three clearly labeled synthetic example products without any database write
  until they explicitly save. These are not verified Allegro prices.
- The **Kopia, odświeżenie i czyszczenie katalogu** section downloads the current
  normalized catalog as a versioned JSON file. It preserves product order and
  text SKU values and contains neither account identifiers nor login credentials.
  It does not contain unsubmitted editor changes, session settings, or provider
  identity data. This is a user-controlled, unencrypted catalog backup; it
  does not replace operational PostgreSQL backups or a restore drill.
- Restore using the import section, choosing **Zastąp katalog** with confirmation
  when appropriate, then save. Import preview never writes to the database.
- **Pobierz najnowszy katalog z konta** explicitly discards unsaved changes and
  reloads the current verified account, clearing old forms and upload previews.
- **Wyczyść katalog** needs explicit confirmation and the exact saved revision.
  It updates only the current tenant's document to an empty JSON array and
  increments the revision. The empty row is retained so a stale writer cannot
  reuse an old revision and resurrect deleted product data. Conflicts do not
  automatically overwrite or retry. This does **not** delete the login identity,
  historical backups, or copies already downloaded by the seller, and is not
  a complete account deletion or data-erasure workflow.
- Accept in staging with two real identities: import/backup/restore for A, check
  B never sees A's data, clear A, attempt save from a stale A tab, confirm B
  remains unchanged, and restore A's backup deliberately.

Provider sign-up, account recovery and full account deletion, operational backup
retention/restore, live hosted OIDC, and paid subscription acceptance remain
deployment gates. No new SQL migration, live Neon modification or paid service
is required for this code release.
