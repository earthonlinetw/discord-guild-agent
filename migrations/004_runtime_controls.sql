-- ============================================
-- Migration 004: Agent 執行控制
-- ============================================

CREATE TABLE IF NOT EXISTS agent_runtime_controls (
    guild_id       TEXT NOT NULL,
    agent_name     TEXT NOT NULL,
    max_tool_turns INTEGER NOT NULL DEFAULT 6,
    verbose_tools  INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (guild_id, agent_name)
);

CREATE TABLE IF NOT EXISTS context_clear_cutoffs (
    guild_id          TEXT NOT NULL,
    agent_name        TEXT NOT NULL,
    channel_id        TEXT NOT NULL,
    message_cutoff_id INTEGER NOT NULL DEFAULT 0,
    summary_cutoff_id INTEGER NOT NULL DEFAULT 0,
    cleared_at        TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (guild_id, agent_name, channel_id)
);