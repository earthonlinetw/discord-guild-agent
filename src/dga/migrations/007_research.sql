CREATE TABLE sources(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, url TEXT NOT NULL, provider TEXT NOT NULL,
    title TEXT NOT NULL, excerpt TEXT NOT NULL, retrieved REAL NOT NULL, expires REAL NOT NULL,
    fetched INTEGER NOT NULL, truncated INTEGER NOT NULL, UNIQUE(scope,url)
);
CREATE INDEX sources_expiry ON sources(expires);
ALTER TABLE runs ADD COLUMN research INTEGER NOT NULL DEFAULT 0;
