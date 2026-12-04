-- Run against the hosted database after loading the local dump.
-- The seeded users share the public password "paperstein", and demo-fasttext is a local test
-- account; a malformed hash can never log in.
UPDATE "user" SET password_hash = 'disabled' WHERE username IN ('alice', 'bob', 'carol', 'dave', 'demo-fasttext');
-- Per-project agent tokens are only useful to a live agent run.
UPDATE project SET metadata = metadata - 'agent_token';
-- Team to give the judge (it owns the demo projects and knowledge base):
SELECT id AS team_id, name FROM team ORDER BY name;
