CREATE TABLE tool_outputs (
    id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), scope TEXT NOT NULL,
    slot TEXT NOT NULL, body TEXT NOT NULL, expires REAL NOT NULL, UNIQUE(task,slot)
);
CREATE INDEX outputs_expiry ON tool_outputs(expires);
