-- This is a new, isolated store. Never apply to a v1 file.
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE controls (
    target TEXT PRIMARY KEY, stopped INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0, changed REAL NOT NULL
);
CREATE TABLE audit (
    seq INTEGER PRIMARY KEY, at REAL NOT NULL, scope TEXT NOT NULL,
    kind TEXT NOT NULL, ref TEXT NOT NULL, code TEXT NOT NULL
);
CREATE INDEX audit_scope ON audit(scope, seq DESC);

-- The event row is shared. Content and delivery state are per recipient.
CREATE TABLE events (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1,
    guild TEXT NOT NULL, channel TEXT NOT NULL, actor TEXT, kind TEXT NOT NULL,
    source TEXT NOT NULL, source_key TEXT NOT NULL, event_at REAL NOT NULL, received REAL NOT NULL,
    message_id TEXT, correlation TEXT NOT NULL, cause TEXT, revision TEXT NOT NULL,
    reply_agent TEXT NOT NULL,
    UNIQUE(guild, channel, source, source_key, kind, revision)
);
CREATE INDEX events_messages ON events(guild, channel, message_id);
CREATE INDEX events_age ON events(received);
CREATE TABLE deliveries (
    event TEXT NOT NULL REFERENCES events(id), scope TEXT NOT NULL, purpose TEXT NOT NULL,
    excerpt TEXT NOT NULL, attachments TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL, available REAL NOT NULL, expires REAL, batch TEXT,
    depth INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(event, scope, purpose)
);
CREATE INDEX inbox_due ON deliveries(state, available, scope);
CREATE INDEX inbox_batch ON deliveries(batch);
CREATE INDEX inbox_history ON deliveries(scope, event);
CREATE TABLE sessions(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE, created REAL NOT NULL,
    last_claim REAL NOT NULL DEFAULT 0, cleared REAL NOT NULL DEFAULT 0
);
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id), guild TEXT NOT NULL,
    agent TEXT NOT NULL, scope TEXT NOT NULL, owner TEXT NOT NULL, kind TEXT NOT NULL,
    goal TEXT NOT NULL, refs TEXT NOT NULL, payload TEXT NOT NULL, priority INTEGER NOT NULL,
    parent TEXT REFERENCES tasks(id), root TEXT NOT NULL, origin TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', held INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1, attempt INTEGER NOT NULL DEFAULT 0,
    due REAL NOT NULL, lease REAL, deadline REAL, created REAL NOT NULL, updated REAL NOT NULL,
    checkpoint TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX tasks_due ON tasks(state, held, due);
CREATE INDEX tasks_guild ON tasks(guild, agent, state);
CREATE INDEX tasks_scope ON tasks(scope, kind, created);
CREATE INDEX tasks_root ON tasks(root);
CREATE UNIQUE INDEX session_writer ON tasks(session) WHERE state='running';
CREATE TABLE runs (
    id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), generation INTEGER NOT NULL,
    model TEXT NOT NULL, started REAL NOT NULL, ended REAL, state TEXT NOT NULL, code TEXT NOT NULL DEFAULT '',
    tokens INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0,
    mutations INTEGER NOT NULL DEFAULT 0, compactions INTEGER NOT NULL DEFAULT 0,
    UNIQUE(task, generation)
);
CREATE TABLE steps (
    seq INTEGER PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id), at REAL NOT NULL,
    phase TEXT NOT NULL, ref TEXT NOT NULL, code TEXT NOT NULL, metrics TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX steps_run ON steps(run, seq);
CREATE TABLE turns (
    seq INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), run TEXT NOT NULL REFERENCES runs(id),
    request TEXT NOT NULL, results TEXT NOT NULL DEFAULT '[]', done INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL
);
CREATE INDEX turns_task ON turns(task, seq);
CREATE TABLE answers(
    task TEXT PRIMARY KEY REFERENCES tasks(id),scope TEXT NOT NULL,
    owner TEXT NOT NULL,content TEXT NOT NULL,created REAL NOT NULL
);
CREATE TABLE effects (
    id TEXT PRIMARY KEY, logical_key TEXT NOT NULL UNIQUE, task TEXT NOT NULL REFERENCES tasks(id),
    scope TEXT NOT NULL, resource TEXT NOT NULL, kind TEXT NOT NULL, desired TEXT NOT NULL,
    before_state TEXT NOT NULL, state TEXT NOT NULL, observed TEXT NOT NULL DEFAULT '{}',
    code TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL
);
CREATE UNIQUE INDEX outstanding_effect ON effects(resource)
    WHERE state IN ('dispatching','unknown','prepared');
CREATE INDEX effects_task ON effects(task, state);
CREATE TABLE attempts (
    id TEXT PRIMARY KEY, effect TEXT NOT NULL REFERENCES effects(id), run TEXT NOT NULL REFERENCES runs(id),
    started REAL NOT NULL, ended REAL, outcome TEXT NOT NULL
);
CREATE TABLE wakeups (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, due REAL NOT NULL, kind TEXT NOT NULL, purpose TEXT NOT NULL,
    priority INTEGER NOT NULL, payload TEXT NOT NULL, origin TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'scheduled', generation INTEGER NOT NULL DEFAULT 1,
    task TEXT REFERENCES tasks(id), fired REAL, created REAL NOT NULL
);
CREATE INDEX wake_due ON wakeups(state, due);
CREATE INDEX wake_scope ON wakeups(scope, state);
CREATE TABLE world (
    guild TEXT NOT NULL, resource TEXT NOT NULL, kind TEXT NOT NULL, snapshot TEXT NOT NULL,
    observed REAL NOT NULL, version INTEGER NOT NULL, stale INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(guild, resource)
);
