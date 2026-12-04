import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from memory.memory_schema import MAX_TAG_RELEVANCE


SCHEMA_VERSION = 2


@dataclass(frozen=True)
class ArchiveTurn:
    turn_id: int
    user_text: str
    assistant_text: str
    recorded_at: str | None


class MemoryDatabase:
    """Persistent structured memories and a ledger of completed archive turns."""

    def __init__(self, path, archive_path):
        self.path = Path(path).resolve()
        self.archive_path = Path(archive_path).resolve()
        if self.path == self.archive_path:
            raise ValueError("Structured memory and the archive must be separate files")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as database, database:
            database.execute("BEGIN IMMEDIATE")
            version = database.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, SCHEMA_VERSION):
                raise ValueError(f"Unsupported structured memory schema version: {version}")

            database.execute("""
                CREATE TABLE IF NOT EXISTS processed_turns (
                    turn_id INTEGER PRIMARY KEY,
                    processed_at TEXT NOT NULL
                )
            """)
            database.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    memory_id INTEGER PRIMARY KEY,
                    source_turn_id INTEGER NOT NULL REFERENCES processed_turns(turn_id),
                    content TEXT NOT NULL CHECK(length(trim(content)) > 0),
                    recorded_at TEXT,
                    consolidated_at TEXT NOT NULL
                )
            """)

            has_legacy_tags = version < SCHEMA_VERSION and database.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memory_tags'"
            ).fetchone() is not None
            if has_legacy_tags:
                database.execute("ALTER TABLE memory_tags RENAME TO memory_tags_legacy")

            database.execute(f"""
                CREATE TABLE IF NOT EXISTS memory_tags (
                    memory_id INTEGER NOT NULL REFERENCES memories(memory_id),
                    tag TEXT NOT NULL,
                    relevance INTEGER NOT NULL CHECK(
                        typeof(relevance) = 'integer' AND relevance BETWEEN 1 AND {MAX_TAG_RELEVANCE}
                    ),
                    PRIMARY KEY (memory_id, tag)
                )
            """)
            if has_legacy_tags:
                # Preserve normalized relevance: old 1-5 scores become 2-10.
                database.execute("""
                    INSERT INTO memory_tags (memory_id, tag, relevance)
                    SELECT memory_id, tag, relevance * 2 FROM memory_tags_legacy
                """)
                database.execute("DROP TABLE memory_tags_legacy")

            database.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_source ON memories(source_turn_id)"
            )
            database.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_recorded_at ON memories(recorded_at)"
            )
            database.execute(
                "CREATE INDEX IF NOT EXISTS idx_memory_tags_tag ON memory_tags(tag, relevance)"
            )
            database.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _connect(self):
        database = sqlite3.connect(self.path, uri=True)
        database.execute("PRAGMA foreign_keys = ON")
        return database

    def next_pending_turn(self, after_turn_id=0):
        """Read the next unprocessed original turn without loading the entire archive."""
        with closing(self._connect()) as database:
            database.execute(
                "ATTACH DATABASE ? AS archive", (self.archive_path.as_uri() + "?mode=ro",)
            )
            row = database.execute(
                """
                SELECT a.turn_id, a.user_text, a.assistant_text, a.recorded_at
                FROM archive.archived_turns AS a
                WHERE a.turn_id > ?
                    AND NOT EXISTS (
                        SELECT 1 FROM processed_turns AS p WHERE p.turn_id = a.turn_id
                    )
                ORDER BY a.turn_id
                LIMIT 1
                """,
                (after_turn_id,),
            ).fetchone()
        return ArchiveTurn(*row) if row is not None else None

    def recent_memory_notes(self, before_turn_id, *, turn_window=4, limit=12):
        """Read bounded prior notes to help Dreaming avoid local repetition."""
        with closing(self._connect()) as database:
            rows = database.execute(
                """
                SELECT source_turn_id, recorded_at, content
                FROM memories
                WHERE source_turn_id >= ? AND source_turn_id < ?
                ORDER BY source_turn_id DESC, memory_id DESC
                LIMIT ?
                """,
                (max(1, before_turn_id - turn_window), before_turn_id, limit),
            ).fetchall()
        return [
            {"source_turn_id": turn_id, "recorded_at": recorded_at, "content": content}
            for turn_id, recorded_at, content in reversed(rows)
        ]

    def store_turn(self, turn, memory_points):
        """Commit every point and the processed marker in one transaction."""
        processed_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        with closing(self._connect()) as database, database:
            marker = database.execute(
                "INSERT INTO processed_turns (turn_id, processed_at) VALUES (?, ?) "
                "ON CONFLICT(turn_id) DO NOTHING",
                (turn.turn_id, processed_at),
            )
            if marker.rowcount == 0:
                return False

            for point in memory_points:
                cursor = database.execute(
                    """
                    INSERT INTO memories (source_turn_id, content, recorded_at, consolidated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (turn.turn_id, point.content, turn.recorded_at, processed_at),
                )
                database.executemany(
                    "INSERT INTO memory_tags (memory_id, tag, relevance) VALUES (?, ?, ?)",
                    [(cursor.lastrowid, tag, score) for tag, score in point.tags.items()],
                )
        return True
