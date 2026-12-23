CREATE TABLE layout_bindings(
    guild TEXT NOT NULL, slot TEXT NOT NULL, resource TEXT NOT NULL, fingerprint TEXT NOT NULL,
    changed REAL NOT NULL, PRIMARY KEY(guild,slot), UNIQUE(guild,resource)
);
ALTER TABLE effects ADD COLUMN receipt TEXT NOT NULL DEFAULT '';
CREATE TABLE layout_runs(
    origin TEXT PRIMARY KEY, scope TEXT NOT NULL, task TEXT NOT NULL REFERENCES tasks(id),
    before_json TEXT NOT NULL, plan_json TEXT NOT NULL, report_json TEXT NOT NULL,
    created REAL NOT NULL
);
