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

## Neon role created through SQL (console does not show it)

In the separate staging Neon project `allegro-saas-test`, the application role
`allegro_saas_app` has been created via SQL, verified without SUPERUSER,
BYPASSRLS, CREATEROLE, CREATEDB or REPLICATION, and granted access only to the
commercial document table. The role was enabled for LOGIN but **has no password
until explicitly configured locally**. Console UI may list only console-created
roles; **never create another app role through Add role** because it can grant
unexpected management privileges.

The repository includes `commercial_role_bootstrap.py` to avoid typing a
password into Neon's saved SQL Editor and to avoid requiring `psql` on macOS.
This tool is **not remotely executed** and does **not** make a deployment.
It requires the administrator's separate staging connection URL, entered into
an invisible local terminal prompt (no URL in GitHub or shell history).

On a trusted local machine with Python and the project requirements installed:

```bash
python commercial_role_bootstrap.py
python commercial_role_bootstrap.py --apply
```

The first command is read-only. The second explicitly generates a random new
role password, performs `ALTER ROLE` against **only** the identified staging
Neon database, and tests logging in as the restricted role with the read-only
preflight. The role's password is displayed once **locally**, only after a
successful test. Save it in a password manager; do not screenshot or post it.
The script does not use or save any personal Neon credentials or personal data.
If target checks or credentials fail, stop, do not relax security checks.

After obtaining restricted app credentials, set the private deployment
`COMMERCIAL_DATABASE_URL`, run `python commercial_preflight.py`, then opt in
to the dummy-only test `COMMERCIAL_STAGING_SMOKE=YES python commercial_staging_smoke.py`.
Finally configure hosted OIDC and manually verify two *real* client sessions
before public launch. None of these live steps have been completed by CI.
