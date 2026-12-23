CREATE TABLE preferences(
    scope TEXT PRIMARY KEY, rounds INTEGER, verbose INTEGER NOT NULL DEFAULT 0,
    updated REAL NOT NULL
);
