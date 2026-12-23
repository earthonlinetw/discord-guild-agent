"""Characterize v1 without loading the operator's config or starting the app."""

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace as Obj

from src.database.connection import SQLiteConnection
from src.database.migration import MigrationManager
from src.database.repository import MessageRepository
from src.tools.discord_tools import DiscordToolCollection

FIXTURES = Path(__file__).parent / "fixtures"


def test_registered_tools():
    tools = DiscordToolCollection(None).tools
    snapshot = json.loads((FIXTURES / "v1_tools.json").read_text("utf8"))
    assert len(tools) == len(snapshot) == 86
    assert {tool.name: tool.safety_level.value for tool in tools} == snapshot


async def test_v1_fresh_install_dedupe_and_restore(tmp_path):
    original = tmp_path / "legacy.db"
    db = SQLiteConnection(str(original))
    await db.connect()
    try:
        migrations = MigrationManager(db)
        assert len(await migrations.run_pending()) == 4
        assert await migrations.run_pending() == []
        repo = MessageRepository(db)
        args = ("1", "2", "3", "4", "name", "synthetic")
        assert await repo.insert(*args) == 1
        assert await repo.insert(*args) == 0
    finally:
        await db.close()
    src = sqlite3.connect(original)
    backup = sqlite3.connect(tmp_path / "rehearsal.db")
    try:
        src.backup(backup)
        assert backup.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert backup.execute("SELECT message_id FROM messages").fetchall() == [("3",)]
        assert not backup.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        src.close()
        backup.close()


def test_channel_lineage():
    # The parser is a leaf in v1 but its parent package imports the old runtime.
    import runpy

    parser = runpy.run_path(str(FIXTURES.parents[1] / "src/discord/message_parser.py"))
    parent = Obj(id=2, name="forum", category=Obj(name="category"))
    thread = Obj(id=3, name="topic", parent=parent)
    result = parser["channel_lineage"](thread)
    assert result["parent_channel_id"] == "2"
    assert result["category_name"] == "category"
