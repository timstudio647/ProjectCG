"""One chat request per turn. Tool proposals never execute arbitrary functions."""
import argparse
import copy
import json
import re
from datetime import datetime, timezone
from functools import partial
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from logs.strata_chat import OUTPUT, PERSONA
from logs.strata_client import repeated_tail
from logs.strata_fast import Console, FastClient, RESERVE
from logs.strata_lifecycle import DEFAULT_PROFILE, ModelRuntime

FUNCTION = "reply_and_set_name"
RULES = (
    "只在本轮用户明确指定或确认自己的新长期称呼时更新。"
    "“你可以叫我X”算指定，优先于本名，保留原文拼写。可结合前文消解指代。"
    "排除他人、假设、临时称呼、引用、翻译和只是否定的情况。"
    "自然简短地回答全部问题，不展示判断过程、工具说明或分析。"
)
PROMPT = {
    "tool": RULES + "改名时只调用一次 reply_and_set_name，把完整回复放在 reply 参数里，"
            "不要另发正文。不改名时只输出普通正文。",
    "structured": RULES + '仅输出一个 JSON 对象，包含 reply 和 preferred_name。'
                  'reply 是完整回复，preferred_name 是新称呼，无需修改时必须为 null。'
                  '例如 {"reply":"午饭吃了什么呀？","preferred_name":null}。',
}


def object_schema(**properties):
    return dict(type="object", properties=properties, required=list(properties),
                additionalProperties=False)


REPLY = dict(type="string", description="给用户的完整自然回复，包括对其他问题的回答")
TOOL = dict(type="function", function=dict(
    name=FUNCTION, description="更新用户本人的首选称呼，同时给出完整回复。",
    parameters=object_schema(name=dict(type="string", description="用户指定的新称呼"), reply=REPLY)))
FORMAT = dict(type="json_schema", json_schema=dict(
    name="chat_update", strict=True,
    schema=object_schema(reply=REPLY, preferred_name=dict(type=["string", "null"]))))
OPTIONS = {"tool": dict(tools=[TOOL], tool_choice="auto"), "structured": dict(response_format=FORMAT)}

# Hold back obvious protocol text or a planning preamble. Never parse an action from plain text.
INTERNAL = re.compile(
    r"^\s*(?:[\[{]|#*\s*(?:分析用户|用户(?:明确|要求|说|希望|想要)|我需要(?:判断|先|根据)|"
    r"the user\b|user (?:says|wants|asks)\b|we (?:need|should)\b))|"
    r"</?(?:think|tool_call|function|parameter)\b|reply_and_set_name|\"preferred_name\"\s*:", re.I)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def unpack(data, field):
    try:
        obj = json.loads(data, object_pairs_hook=unique_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid nickname response JSON") from exc
    if not isinstance(obj, dict) or set(obj) != {"reply", field}:
        raise ValueError("Unexpected nickname response fields")
    reply, name = obj["reply"], obj[field]
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Missing reply")
    if name is None and field == "preferred_name":
        return reply, None
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError("Invalid name")
    return reply, name.strip()


# Only accept the start of our flat argument object, never a quoted or nested "reply".
_REPLY_START = re.compile(
    r'^\s*\{\s*(?:"name"\s*:\s*"(?:[^"\\]|\\.)*"\s*,\s*)?"reply"\s*:\s*(?=")')
_DECODER = json.JSONDecoder()


def reply_prefix(args):
    """Decode a complete string or its safe prefix. Leave incomplete escapes for the next delta."""
    match = _REPLY_START.match(args)
    if not match:
        return ""
    tail = args[match.end():]
    try:
        try:
            value, _ = _DECODER.raw_decode(tail)
        except json.JSONDecodeError:
            value = json.loads(tail + '"')
        value.encode("utf-8")  # A surrogate pair can be split across deltas.
    except ValueError:
        return ""
    return value


def consume(stream, mode, show):
    """Preview dialogue only. Return a name only after the complete stream validates."""
    content, fn, args, preview = "", "", "", ""
    called = done = streamed = False
    usage, finish, first = {}, None, None
    for raw in stream:
        if not raw.startswith(b"data:"):
            continue
        data = raw[5:].strip()
        if data == b"[DONE]":
            done = True
            break
        if not data:
            continue
        event = json.loads(data)
        if event.get("error"):
            raise ValueError("Strata refused the response or JSON validation failed")
        usage = event.get("usage") or usage
        for choice in event.get("choices") or []:
            if choice.get("index", 0) != 0 or finish:
                raise ValueError("Unexpected extra response")
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason")
            text = delta.get("content") or ""
            chunks = delta.get("tool_calls") or []
            if text or chunks:
                first = first or perf_counter()
            for chunk in chunks:
                if mode != "tool" or chunk.get("index", 0) != 0 or chunk.get("type") not in (None, "function"):
                    raise ValueError("Unexpected or multiple calls")
                called = True
                piece = chunk.get("function") or {}
                fn += piece.get("name") or ""
                args += piece.get("arguments") or ""
            if chunks and fn == FUNCTION and not streamed:
                prefix = reply_prefix(args)
                if (len(prefix) > len(preview) and prefix.startswith(preview)
                        and (preview or len(prefix.strip()) >= 12)
                        and not INTERNAL.search(prefix) and not repeated_tail(prefix)):
                    show(prefix[len(preview):])
                    preview = prefix
            if text:
                content += text
                if mode == "tool" and not called and not INTERNAL.search(content):
                    if repeated_tail(content):
                        raise ValueError("Repetition detected")
                    if streamed or len(content.strip()) >= 12:
                        show(text if streamed else content)
                        streamed = True
    if not done or finish != ("tool_calls" if called else "stop"):
        raise ValueError(f"Incomplete stream ({finish}, done={done})")
    if called:
        if fn != FUNCTION:
            raise ValueError("Unexpected function")
        reply, name = unpack(args, "name")
        if streamed:
            # A plain reply has already reached the user. Do not print two answers.
            reply = content
        source = "tool+text" if content.strip() else "tool"
    elif mode == "structured":
        reply, name = unpack(content, "preferred_name")
        source = "schema"
    else:
        reply, name, source = content, None, "text"
    if not reply.strip() or INTERNAL.search(reply) or repeated_tail(reply):
        raise ValueError("Empty, repetitive or non-dialogue reply")
    reply.encode("utf-8")
    if not streamed:
        if not reply.startswith(preview):
            raise ValueError("Tool reply changed after preview")
        if len(reply) > len(preview):
            show(reply[len(preview):])
    return reply, name, source, usage, first


def approved(name, memory, messages):
    if not name or name == memory._preferred_name:
        return None, "unchanged"
    if len(name) > 40 or any(c in name for c in '<>{}"'):
        return None, "rejected: invalid nickname"
    # Ground the candidate in the visible dialogue, excluding injected timestamps and persona.
    def norm(value):
        return "".join(value.split()).casefold()
    evidence = [m["content"].split("\n", 1)[-1] if m["content"].startswith("[收到时间 ")
                else m["content"] for m in messages[1:]]
    if not any(norm(name) in norm(value) for value in evidence):
        return None, "rejected: no matching mention"
    return name, "update"


def wire_messages(mode, messages):
    # Historical assistant replies demonstrate the same format without replaying old actions.
    if mode != "structured":
        return messages
    return [dict(role="assistant", content=json.dumps(
                {"reply":m["content"], "preferred_name":None}, ensure_ascii=False))
            if m["role"] == "assistant" else m for m in messages]


def joint_turn(client, memory, path, text, *, mode, retry=True):
    started = perf_counter()
    now = datetime.now(timezone.utc)
    base = dict(model=client.model, reasoning_effort="none", **OPTIONS[mode])

    def count(messages):
        data = client._json("/tokenize", dict(**base, messages=wire_messages(mode, messages),
                                              add_generation_prompt=True))
        n = data.get("count")
        if type(n) is not int or n <= 0 or data.get("max_model_len", client.context) != client.context:
            raise ValueError("Invalid token count or context changed")
        return n

    budget = client.context - OUTPUT - RESERVE
    messages, size, dropped = memory.fit_chat(text, count, budget, now=now)
    print(f"[Budget] native={size}/{budget} omitted={dropped} prep_ms={(perf_counter()-started)*1000:.1f}")
    body = dict(**base, messages=wire_messages(mode, messages), stream=True, temperature=0.7, max_tokens=OUTPUT,
                stream_options={"include_usage": True})
    visible = None
    writes = 0

    def show(s):
        nonlocal visible, writes
        writes += 1
        visible = visible or perf_counter()
        print(s, end="", flush=True)

    print("AI: ", end="", flush=True)
    stamp = perf_counter()
    try:
        def generate():
            with client._open("/chat/completions", body) as stream:
                return consume(stream, mode, show)
        try:
            response = generate()
        except ValueError as exc:
            if mode != "structured" or not retry or visible is not None:
                raise
            print(f"\n[Schema] {exc}. Retrying once at temperature 0.")
            print("AI: ", end="", flush=True)
            body = dict(body, temperature=0)
            response = generate()
        reply, proposed, source, usage, first = response
    except (TypeError, AttributeError, KeyError, ValueError, HTTPException, OSError, RuntimeError) as exc:
        raise RuntimeError(f"{mode}: {exc}. Turn not saved. Resend to retry.") from exc
    finally:
        print()
    actual = usage.get("prompt_tokens")
    diff = actual - size if type(actual) is int else None
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    print(f"[Chat] TTFT={first-stamp:.3f}s TTFA={visible-stamp:.3f}s total={perf_counter()-stamp:.3f}s "
          f"prompt={actual} cached={cached} completion={usage.get('completion_tokens')}")
    if mode == "tool":
        print(f"[Stream] source={source} writes={writes} first_to_visible_ms={(visible-first)*1000:.1f}")
    print(f"[Budget] actual-minus-native={diff} input_to_text_ms={(visible-started)*1000:.1f}")
    if dropped and diff != 0:
        raise RuntimeError("Unverified budget. Turn not saved.")
    name, status = approved(proposed, memory, messages)
    # Stage mutations. A failed save must not leak a nickname into the next request.
    staged = copy.copy(memory)
    staged._history = memory._history.copy()
    staged.archive_oldest(dropped)
    staged.record_turn(text, reply, recorded_at=now)
    if name is not None:
        staged._preferred_name = name
    staged.save(path)
    memory.__dict__.update(vars(staged))
    print(f"[Name] {source} | {status}" + (f" -> {name}" if name else ""))
    return reply


class NameConsole(Console):
    def __init__(self, runtime, path, mode, temporary=False, *, retry=True):
        self.strategy = mode
        super().__init__(runtime, path, temporary, send=partial(joint_turn, mode=mode, retry=retry))

    @property
    def memory(self):
        mem = super().memory
        mem._persona = PERSONA + "\n" + PROMPT[self.strategy]
        return mem


def main(mode):
    parser = argparse.ArgumentParser(description=f"ProjectCG {mode} nickname updates")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--temp", action="store_true", help="Start a RAM-only session")
    group.add_argument("--smoke", action="store_true", help="Test with disposable files")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="Launch preset when offline")
    if mode == "structured":
        parser.add_argument("--no-retry", action="store_true", help="Disable schema retry")
    args = parser.parse_args()
    retry = mode == "structured" and not args.no_retry
    runtime = ModelRuntime(FastClient, profile=args.profile)
    print(f"[Name mode] {mode} | no keyword fallback")
    if mode == "structured":
        print("[Schema] retry once on validation failure" if retry else "[Schema] retry disabled")
    if args.smoke:
        with TemporaryDirectory(prefix="projectcg-") as d:
            path = Path(d) / "memory.json"
            console = NameConsole(runtime, path, mode, retry=retry)
            console.execute("以后叫我橘子吧。")
            reloaded = NameConsole(runtime, path, mode, retry=retry)
            if reloaded.memory._preferred_name != "橘子":
                raise RuntimeError("Model missed the nickname update")
            reloaded.execute("今天吃了碗面。")
            if reloaded.memory._preferred_name != "橘子":
                raise RuntimeError("Unexpected nickname change")
            print("PASS: nickname update, reload, normal chat")
        return
    path = Path(__file__).resolve().parent / "database_strata" / "memory.json"
    NameConsole(runtime, path, mode, args.temp, retry=retry).run()
