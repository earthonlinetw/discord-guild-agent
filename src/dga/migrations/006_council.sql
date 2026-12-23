CREATE TABLE proposals(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, origin TEXT UNIQUE NOT NULL,
    owner TEXT NOT NULL REFERENCES tasks(id), worker TEXT REFERENCES tasks(id),
    kind TEXT NOT NULL, purpose TEXT NOT NULL, refs TEXT NOT NULL, voters TEXT NOT NULL,
    required TEXT NOT NULL, quorum INTEGER NOT NULL, policy_version INTEGER NOT NULL,
    amendment TEXT, deadline REAL NOT NULL, created REAL NOT NULL, closed REAL,
    state TEXT NOT NULL DEFAULT 'open', resumed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX proposals_owner ON proposals(owner, state);
CREATE TABLE votes(
    proposal TEXT NOT NULL REFERENCES proposals(id), voter TEXT NOT NULL, choice TEXT NOT NULL,
    reason TEXT NOT NULL, created REAL NOT NULL, model TEXT NOT NULL,
    PRIMARY KEY(proposal,voter)
);
CREATE TABLE policies(
    scope TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
    text TEXT NOT NULL, proposal TEXT NOT NULL UNIQUE REFERENCES proposals(id),
    state TEXT NOT NULL, created REAL NOT NULL, review_at REAL NOT NULL,
    PRIMARY KEY(scope,name,version)
);
CREATE UNIQUE INDEX effective_policy ON policies(scope,name) WHERE state='effective';
CREATE TABLE objectives (
    guild TEXT NOT NULL, name TEXT NOT NULL, revision TEXT NOT NULL,
    next_at REAL NOT NULL, count INTEGER NOT NULL, last_task TEXT REFERENCES tasks(id),
    PRIMARY KEY(guild,name,revision)
);
