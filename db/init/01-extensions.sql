-- Runs once, when the Postgres data volume is first initialized.
-- app/db.py registers the pgvector type on every new connection, which fails
-- with "unknown type: public.vector" unless the extension exists.
CREATE EXTENSION IF NOT EXISTS vector;
