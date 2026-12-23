ALTER TABLE deliveries ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE deliveries ADD COLUMN previous_refs TEXT NOT NULL DEFAULT '[]';
CREATE TABLE attention(
    scope TEXT PRIMARY KEY, generation INTEGER NOT NULL DEFAULT 0, batch TEXT,
    lease REAL NOT NULL DEFAULT 0, last_at REAL NOT NULL DEFAULT 0,
    cooldown REAL NOT NULL DEFAULT 0, prior TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'normal', until_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE decisions(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, created REAL NOT NULL, model TEXT NOT NULL,
    reported TEXT, choice TEXT NOT NULL, code TEXT NOT NULL, reason TEXT NOT NULL,
    refs TEXT NOT NULL, successor TEXT, latency_ms INTEGER NOT NULL, tokens INTEGER NOT NULL
);
CREATE INDEX decisions_scope ON decisions(scope,created);
CREATE TABLE watches(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL, message_id TEXT,
    purpose TEXT NOT NULL, expires REAL NOT NULL, cooldown REAL NOT NULL, next_at REAL NOT NULL,
    origin TEXT UNIQUE NOT NULL, generation INTEGER NOT NULL DEFAULT 1, cancelled INTEGER NOT NULL DEFAULT 0,
    parent TEXT NOT NULL REFERENCES tasks(id)
);
CREATE INDEX watches_due ON watches(scope,kind,expires);
CREATE TABLE notes(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
    body TEXT NOT NULL, refs TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
    origin TEXT NOT NULL UNIQUE, UNIQUE(scope,kind,title)
);
CREATE INDEX notes_scope ON notes(scope,expires,created);
