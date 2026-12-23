CREATE TABLE cases (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE, guild TEXT NOT NULL,
    applicant TEXT NOT NULL, kind TEXT NOT NULL, role_option TEXT NOT NULL, role_id TEXT,
    policy_version INTEGER NOT NULL, mandate TEXT NOT NULL,
    phase TEXT NOT NULL, decision TEXT NOT NULL DEFAULT 'pending',
    execution TEXT NOT NULL DEFAULT 'none', attribution TEXT NOT NULL DEFAULT '',
    notification TEXT NOT NULL DEFAULT 'available', question TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1, review_at REAL, effect TEXT REFERENCES effects(id),
    created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX cases_actor ON cases(guild,applicant,updated);
CREATE INDEX cases_review ON cases(phase,review_at);
CREATE UNIQUE INDEX one_open_application ON cases(guild,applicant,role_option)
    WHERE kind='application' AND phase NOT IN ('denied','withdrawn','revoked','closed','removed');
CREATE TABLE case_events (
    seq INTEGER PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
    source TEXT UNIQUE, ref TEXT REFERENCES events(id), kind TEXT NOT NULL,
    evidence TEXT NOT NULL, reason TEXT NOT NULL, version INTEGER NOT NULL, created REAL NOT NULL
);
CREATE INDEX case_history ON case_events(case_id,seq);
