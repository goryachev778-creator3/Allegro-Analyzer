-- Commercial SaaS only. Run ONCE as a migration administrator against a NEW database.
-- Never run against the owner's existing NARZIVO-Analyzer database.
CREATE TABLE IF NOT EXISTS public.commercial_customer_documents (
    tenant_key TEXT NOT NULL CHECK (length(tenant_key) = 64),
    document_key TEXT NOT NULL CHECK (length(document_key) BETWEEN 1 AND 100),
    payload JSONB NOT NULL CHECK (jsonb_typeof(payload) = 'array'),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_key, document_key)
);
CREATE INDEX IF NOT EXISTS commercial_documents_tenant_idx
    ON public.commercial_customer_documents (tenant_key);
ALTER TABLE public.commercial_customer_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.commercial_customer_documents FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS commercial_documents_tenant_policy ON public.commercial_customer_documents;
CREATE POLICY commercial_documents_tenant_policy ON public.commercial_customer_documents
    FOR ALL
    USING (tenant_key = NULLIF(current_setting('app.commercial_tenant', true), ''))
    WITH CHECK (tenant_key = NULLIF(current_setting('app.commercial_tenant', true), ''));

-- Deployment MUST create a separate non-superuser role WITHOUT BYPASSRLS,
-- grant only SELECT/INSERT/UPDATE/DELETE on the table and USAGE on public schema.
-- Application role must NOT own this table, create policies, or manage tenants.
-- No service/admin DB credential belongs in Streamlit secrets.
