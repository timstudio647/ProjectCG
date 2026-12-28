"""Cache-stable ProjectCG entry for Strata 0.2.42. Run python -m logs.strata_fast."""
import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

from logs.strata_lifecycle import DEFAULT_PROFILE, ModelRuntime
from logs.strata_chat import PERSONA, OUTPUT, DREAM_OUTPUT
from logs.strata_client import StrataClient, repeated_tail
from memory.memory_manager import MemoryManager, NAME_UPDATE_FORMAT, parse_timestamp
from memory.memory_schema import DREAM_RESPONSE_FORMAT

RESERVE = 1024
NAME_HINT = re.compile(
    r"叫|称呼|喊|昵称|名字|名叫|改名|姓名|我是|我姓|我名|自我介绍|外号|绰号|网名|小名|"
    r"改口|称我|称为|唤我|换成|改成|还是用|之前那个|就用这个|"
    r"\b(?:name|nickname|call me|i am|i['’]m|address me|go by|refer to me)\b", re.I)


def stamp(user, when, prev):
    if when is None:
        return user
    clock = when.astimezone().isoformat(sep=" ", timespec="seconds")
    gap = int((when-prev).total_seconds()) if prev else -1
    elapsed = f"{gap}秒" if gap >= 0 else "未知"
    return f"[收到时间 {clock}；距上条用户消息 {elapsed}]\n{user}"


class StableMemory(MemoryManager):
    def load(self, path):
        super().load(path)
        self.before_history = None
        if self._history_start > 1:
            with closing(sqlite3.connect(self._archive_path)) as db:
                row = db.execute("SELECT recorded_at FROM archived_turns WHERE turn_id=?",
                                 (self._history_start - 1,)).fetchone()
                if row:
                    self.before_history = parse_timestamp(row[0])

    def archive_oldest(self, turn_count):
        prev = parse_timestamp(self._history[turn_count-1][2]) if turn_count else None
        super().archive_oldest(turn_count)
        if turn_count:
            self.before_history = prev

    def _system_prompt_at(self, now):
        prompt = self._persona
        if self._preferred_name is not None:
            prompt += f"\n用户希望被称呼为 {json.dumps(self._preferred_name, ensure_ascii=False)}。"
        return prompt + "\n用户消息首行的时间仅供参考，最后一条的收到时间是当前时间。"

    def chat_messages(self, user_text=None, *, now=None):
        result = [{"role":"system", "content":self.system_prompt}]
        prev = self.before_history
        for user, answer, timestamp in self._history:
            when = parse_timestamp(timestamp)
            result.extend([{"role":"user", "content":stamp(user, when, prev)},
                           {"role":"assistant", "content":answer}])
            prev = when
        if user_text is not None:
            result.append({"role":"user", "content":stamp(user_text, now or datetime.now(timezone.utc), prev)})
        return result

    def fit_chat(self, user_text, count_tokens, prompt_budget, *, now=None):
        messages = self.chat_messages(user_text, now=now)
        def candidate(k):
            return [messages[0], *messages[1+2*k:]]
        full = count_tokens(messages)
        if full <= prompt_budget:
            return messages, full, 0
        # Search by complete turns. Do not touch the archive before successful generation.
        lo, hi = 0, len(self._history)
        if not hi or count_tokens(candidate(hi)) > prompt_budget:
            raise ValueError("System and current input exceed budget; shorten input.")
        while hi-lo > 1:
            mid = (lo+hi)//2
            if count_tokens(candidate(mid)) <= prompt_budget:
                hi = mid
            else:
                lo = mid
        return candidate(hi), count_tokens(candidate(hi)), hi


class TemporaryMemory(StableMemory):
    """Isolated in RAM, including nickname changes and budget eviction."""
    def __init__(self, runtime):
        super().__init__(PERSONA, runtime, runtime.model)
        self.before_history = None

    def archive_oldest(self, turn_count):
        if not 0 <= turn_count <= len(self._history):
            raise ValueError("Invalid temporary history count")
        for _ in range(turn_count):
            self.before_history = parse_timestamp(self._history.popleft()[2])
        self._history_start += turn_count

    def save(self, path):
        if path is not None:
            raise ValueError("Temporary chat cannot be saved to a file")


class FastClient(StrataClient):
    def __init__(self):
        self._local = build_opener(ProxyHandler({}))
        super().__init__()
        self.always_name = False

    def _open(self, path, payload=None):
        headers = {"Content-Type": "application/json"}
        if key := os.getenv("STRATA_API_KEY"):
            headers["Authorization"] = "Bearer " + key
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        try:
            return self._local.open(Request(self.base + path, data=body, headers=headers), timeout=180)
        except HTTPError as exc:
            with exc:
                detail = exc.read(600).decode("utf-8", "replace")
            if exc.code == 502 and "structured_output_failed" in detail:
                raise ValueError("Invalid structured output (HTTP 502)") from exc
            if path == "/tokenize" and exc.code in (404,405):
                raise RuntimeError("Missing /v1/tokenize. Restart the updated Strata server.") from exc
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc

    def count(self, messages, schema=None):
        payload = dict(model=self.model, messages=messages, reasoning_effort="none",
                       add_generation_prompt=True)
        if schema is not None:
            payload["response_format"] = schema
        result = self._json("/tokenize", payload)
        count = result.get("count")
        if type(count) is not int or count <= 0:
            raise RuntimeError("Invalid /v1/tokenize result; no archive changes.")
        if result.get("max_model_len", self.context) != self.context:
            raise RuntimeError("Model context changed; restart client.")
        return count

    def structured_count(self, schema):
        def counter(messages):
            # Name and Dream requests are validated separately from chat.
            return self.count(messages, schema)
        return counter

    def generate(self, messages, max_tokens):
        payload = dict(model=self.model, messages=messages, temperature=0.7,
                       reasoning_effort="none", stream=True, max_tokens=max_tokens,
                       stream_options={"include_usage": True})
        start = perf_counter()
        first = last = first_text = finish = None
        usage, answer, done = {}, "", False
        print("AI: ", end="", flush=True)
        try:
            with self._open("/chat/completions", payload) as stream:
                for raw in stream:
                    line = raw.decode("utf-8").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        done = True
                        break
                    if not data:
                        continue
                    event = json.loads(data)
                    if event.get("error"):
                        raise ValueError(str(event["error"])[:300])
                    usage = event.get("usage") or usage
                    for choice in event.get("choices") or []:
                        finish = choice.get("finish_reason") or finish
                        delta = choice.get("delta") or {}
                        text = delta.get("content") or ""
                        if text or delta.get("reasoning_content") or delta.get("reasoning"):
                            last = perf_counter()
                            first = first or last
                        if text:
                            first_text = first_text or last
                            answer += text
                            if repeated_tail(answer) or "<think>" in answer.lower():
                                raise ValueError("Suspected repetition or leaked reasoning; discarded")
                            print(text, end="", flush=True)
        finally:
            print()
        if not done or finish != "stop" or not answer.strip():
            raise ValueError(f"Discarded incomplete answer: finish={finish}, done={done}")
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        count = usage.get("completion_tokens")
        speed = (f"{(count-1)/(last-first):.1f}" if count and count > 1 and last > first else "n/a")
        print(f"[Chat] TTFT={first-start:.3f}s TTFA={first_text-start:.3f}s "
              f"total={perf_counter()-start:.3f}s tok/s~{speed} "
              f"prompt={usage.get('prompt_tokens')} cached={cached} completion={count} "
              f"reasoning={reasoning} total_tokens={usage.get('total_tokens')}")
        self.actual = usage.get("prompt_tokens")
        self.first_text_at = first_text
        return answer


def load(client, path):
    memory = StableMemory(PERSONA, client, client.model)
    memory.load(path)
    return memory


def turn(client, memory, path, text):
    start = perf_counter()
    now = datetime.now(timezone.utc)
    budget = client.context - OUTPUT - RESERVE
    messages, size, dropped = memory.fit_chat(text, client.count, budget, now=now)
    print(f"[Budget] native={size}/{budget} omitted={dropped} prep_ms={(perf_counter()-start)*1000:.1f}")
    answer = client.generate(messages, OUTPUT)
    delta = client.actual - size if client.actual is not None else None
    print(f"[Budget] actual-minus-native={delta} input_to_text_ms={(client.first_text_at-start)*1000:.1f}")
    if dropped and delta != 0:
        raise RuntimeError("Unverified budget during eviction. Turn not saved; check server.")
    started = perf_counter()
    if client.always_name or NAME_HINT.search(text):
        try:
            memory.extract_and_apply(text, count_tokens=client.structured_count(NAME_UPDATE_FORMAT),
                                     prompt_budget=client.context-128-RESERVE, max_tokens=128)
        except Exception as exc:
            print(f"[Name] No update: {exc}")
        print(f"[Name] {perf_counter()-started:.3f}s")
    else:
        print("[Name] skipped")
    memory.archive_oldest(dropped)
    memory.record_turn(text, answer, recorded_at=now)
    memory.save(path)
    return answer


def dream(client, memory, limit):
    return memory.dream(client.structured_count(DREAM_RESPONSE_FORMAT),
                        client.context-DREAM_OUTPUT-RESERVE, DREAM_OUTPUT, limit=limit)


def smoke(client):
    with TemporaryDirectory(prefix="projectcg-") as directory:
        path = Path(directory) / "memory.json"
        memory = load(client, path)
        turn(client, memory, path, "以后请叫我小T。请记住我每周五晚上都要练钢琴。")
        memory = load(client, path)
        if json.loads(path.read_text(encoding="utf-8"))["preferred_name"] != "小T":
            raise RuntimeError("Name extraction or persistence failed")
        if "小T" not in memory.chat_messages()[0]["content"]:
            raise RuntimeError("Pinned name missing from system prompt")
        memory.archive_oldest(1)
        memory.save(path)
        result = dream(client, memory, 1)
        print("[Dream] processed, points, failed:", result)
        if result[0] != 1 or result[2] or not result[1]:
            raise RuntimeError("Expected a completed archive turn with at least one point")
        if dream(client, memory, 1) != (0, 0, 0):
            raise RuntimeError("Unexpected duplicate processing")
        print("PASS: chat, pinned name, reload, archive, Dream, no duplicate processing")


HELP = """temp [new|off]   start temporary chat / reset / discard
back             discard temporary chat and return to main
sys | context    inspect the active chat only
dream [N]        process the main archive (main mode only)
status           show mode, model and context limit
load             start or load the model
eject            unload the model on this server, keep chatting later
quit             exit Python (external servers stay running)
Commands also accept a leading slash."""


class Console:
    def __init__(self, runtime, path, temporary=False, *, send=turn):
        self.send = send
        self.runtime = runtime
        self.path = path
        self.primary = None
        self.temp = TemporaryMemory(runtime) if temporary else None

    @property
    def mode(self):
        return "temp" if self.temp is not None else "main"

    @property
    def memory(self):
        if self.temp is not None:
            return self.temp
        if self.primary is None:
            self.primary = load(self.runtime, self.path)
        return self.primary

    def execute(self, text):
        text = text.strip()
        if not text:
            return True
        cmd = text.removeprefix("/").lower()
        parts = cmd.split()
        if cmd in ("quit", "exit"):
            return False
        if cmd == "help":
            print(HELP)
        elif cmd in ("temp", "temp on", "temp new"):
            if self.temp is None or cmd == "temp new":
                self.temp = TemporaryMemory(self.runtime)
                print("[Temp] New RAM-only chat. back discards it.")
            else:
                print("[Temp] Already active. Use temp new to reset.")
        elif cmd in ("back", "temp off"):
            self.temp = None
            print("[Main] Temporary chat closed." if self.primary is not None else "[Main]")
        elif cmd == "status":
            state, context = self.runtime.inspect()
            print(f"[{self.mode}] {self.runtime.model} | {state} | context {context or '-'}")
        elif cmd == "eject":
            print("[Model]", self.runtime.eject(), "| chat retained. Use load or send a message.")
        elif cmd == "load":
            client = self.runtime.ensure()
            print("[Model] ready | context", client.context)
        elif cmd == "sys":
            print(self.memory.system_prompt)
        elif cmd == "context":
            print(self.memory.chat_messages())
        elif parts[:1] == ["dream"]:
            if self.temp is not None:
                print("[Temp] Dream disabled. Use back for the main archive.")
            elif len(parts) > 2 or (len(parts) == 2 and
                    (not parts[1].isdecimal() or int(parts[1]) < 1)):
                print("Usage: dream [positive integer]")
            else:
                client = self.runtime.ensure()
                print("processed, points, failed:", dream(client, self.memory,
                      int(parts[1]) if len(parts) == 2 else None))
        elif text.startswith("/") or parts[:1] == ["temp"]:
            print("Unknown command. Type help.")
        else:
            client = self.runtime.ensure()
            self.send(client, self.memory, None if self.temp is not None else self.path, text)
        return True

    def run(self):
        print("ProjectCG | temp / back / sys / context / dream / status / load / eject / quit / help")
        print("Model loads on demand. Eject affects all clients on the local Strata server.")
        try:
            while True:
                text = input(f"[{self.mode}] User: ")
                try:
                    if not self.execute(text):
                        break
                except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
                    print("[Error]", exc)
        except (EOFError, KeyboardInterrupt):
            print()


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--smoke", action="store_true", help="Test in a temporary directory")
    group.add_argument("--temp", action="store_true", help="Start in a fresh RAM-only chat")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help="Saved Strata launch preset to start when offline (default: %(default)s)")
    parser.add_argument("--always-name", action="store_true", help="Extract the name every turn")
    args = parser.parse_args()
    runtime = ModelRuntime(FastClient, profile=args.profile, always_name=args.always_name)
    if args.smoke:
        smoke(runtime.ensure())
        return
    path = Path(__file__).resolve().parent / "database_strata" / "memory.json"
    Console(runtime, path, temporary=args.temp).run()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"FAIL: {error}")
