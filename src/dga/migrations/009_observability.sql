ALTER TABLE controls ADD COLUMN draining INTEGER NOT NULL DEFAULT 0;
CREATE INDEX sessions_scope ON sessions(scope);
CREATE INDEX decisions_created ON decisions(created);
CREATE INDEX effects_scope ON effects(scope,updated);
CREATE INDEX notes_expiry ON notes(expires);
CREATE INDEX proposals_scope ON proposals(scope,created);
CREATE INDEX exports_scope ON exports(scope,expires);
CREATE INDEX tasks_scope_updated ON tasks(scope,updated);
