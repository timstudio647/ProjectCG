import json
import sqlite3
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from memory.memory_consolidator import MemoryConsolidator
from memory.memory_database import MemoryDatabase


EXTRACTION_PROMPT = """
你负责从对话中提取用户的首选称呼。输入是一个 JSON 对象。
只在 current_user_message 明确自我介绍、指定称呼或纠正称呼时返回这个称呼。
recent_turns 只用于理解当前消息的指代。只有当前用户明确确认时，才采用旧对话里的称呼。
跳过第三方姓名、引用、假设、角色扮演、提问和含糊表达。
例如，「以后喊我小 T 吧」返回 {"preferred_name":"小 T"}，
「我朋友叫 Alex」和「假设我叫 Bob」都返回 {"preferred_name":null}。
没有明确更新时将 preferred_name 设为 null。只返回符合 schema 的 JSON。
""".strip()

NAME_UPDATE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "preferred_name_update",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "preferred_name": {"type": ["string", "null"]},
            },
            "required": ["preferred_name"],
            "additionalProperties": False,
        },
    },
}


def parse_timestamp(value):
    """Read a UTC timestamp; legacy records can have an unknown time."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid recorded_at timestamp")
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("recorded_at must include a timezone")
    return timestamp.astimezone(timezone.utc)


class MemoryManager:
    """Maintain rolling chat history and render pinned profile data."""

    def __init__(self, persona, client, model_id):
        self._persona = persona
        self._client = client
        self._model_id = model_id
        self._preferred_name = None
        self._history = deque()
        self._history_start = 1
        self._archive_path = None
        self._last_recorded_at = None
        self._consolidator = None

    @property
    def system_prompt(self):
        return self._system_prompt_at(datetime.now(timezone.utc))

    def _system_prompt_at(self, now):
        prompt = self._persona
        if self._preferred_name is not None:
            name = json.dumps(self._preferred_name, ensure_ascii=False)
            prompt += f"\n用户希望被称呼为 {name}。"

        local_now = now.astimezone().isoformat(sep=" ", timespec="seconds")
        prompt += f"\n\n[时间信息]\n当前系统时间：{local_now}"

        if self._last_recorded_at is None:
            previous = "未知（旧对话没有时间戳）" if (
                self._history or self._history_start > 1
            ) else "首次对话（无上次记录）"
            return f"{prompt}\n距离上次收到用户消息：{previous}"

        previous = self._last_recorded_at.astimezone().isoformat(
            sep=" ", timespec="seconds"
        )
        elapsed = (now - self._last_recorded_at).total_seconds()
        if elapsed < 0:
            interval = "未知（当前系统时间早于上次记录）"
        else:
            days, remainder = divmod(int(elapsed), 86400)
            hours, remainder = divmod(remainder, 3600)
            minutes, seconds = divmod(remainder, 60)
            interval = f"{days}天{hours}小时{minutes}分钟{seconds}秒"

        return (
            f"{prompt}\n上次收到用户消息：{previous}"
            f"\n距离上次收到用户消息：{interval}"
        )

    def chat_messages(self, user_text=None, *, now=None):
        now = now if now is not None else datetime.now(timezone.utc)
        messages = [{"role": "system", "content": self._system_prompt_at(now)}]
        for user, assistant, _ in self._history:
            messages.extend([
                {"role": "user", "content": user},
                {"role": "assistant", "content": assistant},
            ])

        if user_text is not None:
            messages.append({"role": "user", "content": user_text})
        return messages

    def record_turn(self, user_text, assistant_text, *, recorded_at=None):
        timestamp = recorded_at if recorded_at is not None else datetime.now(timezone.utc)
        if timestamp.utcoffset() is None:
            raise ValueError("recorded_at must include a timezone")
        timestamp = timestamp.astimezone(timezone.utc)
        self._history.append(
            (user_text, assistant_text, timestamp.isoformat(timespec="microseconds"))
        )
        self._last_recorded_at = timestamp

    def fit_chat(self, user_text, count_tokens, prompt_budget, *, now=None):
        """Build a fitting request without changing the stored history."""
        messages = self.chat_messages(user_text, now=now)
        system_message = messages[0]
        for dropped in range(len(self._history) + 1):
            candidate = [system_message, *messages[1 + 2 * dropped:]]
            used = count_tokens(candidate)
            if used <= prompt_budget:
                return candidate, used, dropped

        raise ValueError(
            f"System prompt and current message use {used} tokens, "
            f"exceeding the {prompt_budget}-token input budget. Shorten the message."
        )

    def archive_oldest(self, turn_count):
        if not 0 <= turn_count <= len(self._history):
            raise ValueError("Invalid number of turns to archive")
        if not turn_count:
            return
        if self._archive_path is None:
            raise ValueError("Load the memory file before archiving turns")

        rows = [
            (turn_id, user, assistant, recorded_at)
            for turn_id, (user, assistant, recorded_at) in enumerate(
                islice(self._history, turn_count), start=self._history_start
            )
        ]
        with closing(sqlite3.connect(self._archive_path)) as database, database:
            database.executemany(
                "INSERT INTO archived_turns (turn_id, user_text, assistant_text, recorded_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(turn_id) DO NOTHING",
                rows,
            )
            if self._archived_range(database, rows[0][0], rows[-1][0]) != rows:
                raise ValueError("Archive already contains different turns for these IDs")

        for _ in range(turn_count):
            self._history.popleft()
        self._history_start += turn_count

    @staticmethod
    def _archived_range(database, first, last):
        return database.execute(
            "SELECT turn_id, user_text, assistant_text, recorded_at FROM archived_turns "
            "WHERE turn_id BETWEEN ? AND ? ORDER BY turn_id",
            (first, last),
        ).fetchall()

    def load(self, path):
        new_snapshot = False
        try:
            with path.open(encoding="utf-8") as file:
                state = json.load(file)
        except FileNotFoundError:
            state = {"preferred_name": None, "history": []}
            new_snapshot = True

        if not isinstance(state, dict) or set(state) not in (
            {"preferred_name", "history"},
            {"preferred_name", "history", "history_start"},
        ):
            raise ValueError("Invalid memory file format")

        history_start = state.get("history_start", 1)
        if type(history_start) is not int or history_start < 1:
            raise ValueError("Invalid history start in memory file")

        name = state["preferred_name"]
        if name is not None and (
            not isinstance(name, str) or not name.strip() or not name.isprintable()
        ):
            raise ValueError("Invalid preferred name in memory file")

        history = state["history"]
        if not isinstance(history, list):
            raise ValueError("Invalid history in memory file")
        normalized_history = []
        for turn in history:
            if (
                not isinstance(turn, list)
                or len(turn) not in (2, 3)
                or not all(isinstance(message, str) for message in turn[:2])
            ):
                raise ValueError("Invalid chat turn in memory file")
            timestamp = parse_timestamp(turn[2]) if len(turn) == 3 else None
            recorded_at = timestamp.isoformat(timespec="microseconds") if timestamp else None
            normalized_history.append((turn[0], turn[1], recorded_at))
        history = normalized_history

        archive_path = path.with_name("history_archive.sqlite3")
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(archive_path)) as database, database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS archived_turns ("
                "turn_id INTEGER PRIMARY KEY, user_text TEXT NOT NULL, "
                "assistant_text TEXT NOT NULL, recorded_at TEXT)"
            )
            columns = {column[1] for column in database.execute("PRAGMA table_info(archived_turns)")}
            if "recorded_at" not in columns:
                database.execute("ALTER TABLE archived_turns ADD COLUMN recorded_at TEXT")
            database.execute(
                "CREATE INDEX IF NOT EXISTS idx_archived_turns_recorded_at "
                "ON archived_turns (recorded_at)"
            )
            archived_through, archived_timestamp = database.execute(
                "SELECT turn_id, recorded_at FROM archived_turns ORDER BY turn_id DESC LIMIT 1"
            ).fetchone() or (0, None)

            # A crash can leave the JSON snapshot behind a committed archive.
            overlap = min(len(history), max(0, archived_through - history_start + 1))
            if overlap:
                expected = [
                    (turn_id, user, assistant, recorded_at)
                    for turn_id, (user, assistant, recorded_at) in enumerate(
                        history[:overlap], start=history_start
                    )
                ]
                if self._archived_range(
                    database, history_start, history_start + overlap - 1
                ) != expected:
                    raise ValueError("Active memory and archive disagree about saved turns")

        self._preferred_name = name
        self._history = deque(tuple(turn) for turn in history[overlap:])
        self._history_start = max(history_start, archived_through + 1)
        self._archive_path = archive_path
        latest_timestamp = self._history[-1][2] if self._history else archived_timestamp
        self._last_recorded_at = parse_timestamp(latest_timestamp)
        structured_database = MemoryDatabase(
            path.with_name("structured_memory.sqlite3"), archive_path
        )
        self._consolidator = MemoryConsolidator(
            structured_database, self._client, self._model_id
        )
        if new_snapshot:
            self.save(path)

    def dream(self, count_tokens, prompt_budget, max_tokens, *, limit=None):
        if self._consolidator is None:
            raise ValueError("Load the memory file before Dreaming")
        return self._consolidator.run(
            count_tokens, prompt_budget, max_tokens, limit=limit
        )

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "preferred_name": self._preferred_name,
            "history": list(self._history),
            "history_start": self._history_start,
        }

        temporary_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as file:
                temporary_path = Path(file.name)
                json.dump(state, file, ensure_ascii=False, indent=2)
                file.write("\n")

            # The temporary file must be closed before replacement on Windows.
            temporary_path.replace(path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def extract_and_apply(
        self, user_text, *, count_tokens=None, prompt_budget=None, max_tokens=None
    ):
        """Extract a proposed name using the history before this turn."""
        context = {
            "current_user_message": user_text,
            "recent_turns": [
                {"user": user, "assistant": assistant}
                for user, assistant, _ in list(self._history)[-2:]
            ],
        }
        while True:
            messages = [
                {"role": "system", "content": EXTRACTION_PROMPT},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ]
            if count_tokens is None or count_tokens(messages) <= prompt_budget:
                break
            if not context["recent_turns"]:
                raise ValueError("Current message is too long for memory extraction")
            context["recent_turns"].pop(0)

        options = {"max_tokens": max_tokens} if max_tokens is not None else {}
        result = self._client.chat.completions.create(
            model=self._model_id,
            messages=messages,
            response_format=NAME_UPDATE_FORMAT,
            temperature=0,
            stream=False,
            **options,
        )

        if not result.choices or result.choices[0].finish_reason != "stop":
            raise ValueError("Memory extraction returned an incomplete response")

        content = result.choices[0].message.content
        if not content:
            raise ValueError("Memory extraction returned an empty response")

        update = json.loads(content)
        if not isinstance(update, dict) or set(update) != {"preferred_name"}:
            raise ValueError("Unexpected memory update format")

        name = update["preferred_name"]
        if name is None:
            return
        if not isinstance(name, str):
            raise ValueError("Preferred name must be text")

        name = name.strip()
        if not name or not name.isprintable():
            raise ValueError("Preferred name must be printable text on one line")
        self._preferred_name = name
