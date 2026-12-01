import json
from collections import deque
from pathlib import Path
from tempfile import NamedTemporaryFile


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


class MemoryManager:
    """Maintain rolling chat history and render pinned profile data."""

    def __init__(self, persona, client, model_id, history_turns=None):
        self._persona = persona
        self._client = client
        self._model_id = model_id
        self._preferred_name = None
        self._history = deque(maxlen=history_turns)

    @property
    def system_prompt(self):
        if self._preferred_name is None:
            return self._persona

        name = json.dumps(self._preferred_name, ensure_ascii=False)
        return f"{self._persona}\n用户希望被称呼为 {name}。"

    def chat_messages(self, user_text=None):
        messages = [{"role": "system", "content": self.system_prompt}]
        for user, assistant in self._history:
            messages.extend([
                {"role": "user", "content": user},
                {"role": "assistant", "content": assistant},
            ])

        if user_text is not None:
            messages.append({"role": "user", "content": user_text})
        return messages

    def record_turn(self, user_text, assistant_text):
        self._history.append((user_text, assistant_text))

    def fit_chat(self, user_text, count_tokens, prompt_budget):
        """Build a fitting request without changing the stored history."""
        messages = self.chat_messages(user_text)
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

    def discard_oldest(self, turn_count):
        for _ in range(turn_count):
            self._history.popleft()

    def load(self, path):
        try:
            with path.open(encoding="utf-8") as file:
                state = json.load(file)
        except FileNotFoundError:
            self.save(path)
            return

        if not isinstance(state, dict) or set(state) != {"preferred_name", "history"}:
            raise ValueError("Invalid memory file format")

        name = state["preferred_name"]
        if name is not None and (
            not isinstance(name, str) or not name.strip() or not name.isprintable()
        ):
            raise ValueError("Invalid preferred name in memory file")

        history = state["history"]
        if not isinstance(history, list):
            raise ValueError("Invalid history in memory file")
        for turn in history:
            if (
                not isinstance(turn, list)
                or len(turn) != 2
                or not all(isinstance(message, str) for message in turn)
            ):
                raise ValueError("Invalid chat turn in memory file")

        self._preferred_name = name
        self._history = deque((tuple(turn) for turn in history), maxlen=self._history.maxlen)

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "preferred_name": self._preferred_name,
            "history": list(self._history),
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
                for user, assistant in list(self._history)[-2:]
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
