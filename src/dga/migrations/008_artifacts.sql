CREATE TABLE artifacts (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, source_scope TEXT NOT NULL,
    name TEXT NOT NULL, format TEXT NOT NULL, source TEXT NOT NULL, parent TEXT,
    version INTEGER NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, deleted REAL
);
CREATE UNIQUE INDEX artifact_name ON artifacts(workspace,name COLLATE NOCASE) WHERE deleted IS NULL;
CREATE INDEX artifacts_time ON artifacts(deleted,expires);
CREATE TABLE artifact_versions (
    file TEXT NOT NULL REFERENCES artifacts(id), version INTEGER NOT NULL,
    size INTEGER NOT NULL, digest TEXT NOT NULL, blob TEXT UNIQUE NOT NULL,
    origin TEXT UNIQUE NOT NULL, created REAL NOT NULL, PRIMARY KEY(file,version)
);
CREATE TABLE exports (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, file TEXT NOT NULL, version INTEGER NOT NULL,
    origin TEXT NOT NULL UNIQUE, expires REAL NOT NULL,
    FOREIGN KEY(file,version) REFERENCES artifact_versions(file,version) ON DELETE CASCADE
);
