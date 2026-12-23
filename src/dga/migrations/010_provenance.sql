CREATE TABLE dependencies (
    task TEXT NOT NULL REFERENCES tasks(id), event TEXT NOT NULL REFERENCES events(id),
    PRIMARY KEY(task,event)
);
CREATE INDEX dependencies_by_event ON dependencies(event,task);
INSERT OR IGNORE INTO dependencies SELECT t.id,e.id FROM tasks t JOIN json_each(t.refs) r
    JOIN events e ON e.id=r.value;
ALTER TABLE artifacts ADD COLUMN creator_task TEXT REFERENCES tasks(id);
CREATE TABLE retractions (
    guild TEXT NOT NULL, channel TEXT NOT NULL, message_id TEXT NOT NULL,
    withdrawn REAL NOT NULL, deleted INTEGER NOT NULL, PRIMARY KEY(guild,channel,message_id)
);
