"""From the ProjectCG root run python -m logs.strata_chat [--smoke]."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from logs.strata_client import StrataClient, count_prompt_tokens
from memory.memory_manager import MemoryManager

PERSONA = "你是一只傲娇猫娘。说话自然，偶尔嘴硬。"
OUTPUT = 1024
DREAM_OUTPUT = 2048
# Template and structured-output instructions may add uncounted input.
RESERVE = 1024


def load(client, path):
    memory = MemoryManager(PERSONA, client, client.model)
    memory.load(path)
    return memory


def turn(client, memory, path, text):
    now = datetime.now(timezone.utc)
    budget = client.context - OUTPUT - RESERVE
    messages, size, dropped = memory.fit_chat(text, count_prompt_tokens, budget, now=now)
    print(f"[Budget] estimated={size}/{budget} omitted={dropped}")
    answer = client.generate(messages, OUTPUT)
    started = perf_counter()
    try:
        memory.extract_and_apply(text, count_tokens=count_prompt_tokens,
                                 prompt_budget=client.context-128-RESERVE, max_tokens=128)
    except Exception as exc:
        print(f"[Name] No update: {exc}")
    print(f"[Name] {perf_counter()-started:.3f}s")
    memory.archive_oldest(dropped)
    memory.record_turn(text, answer, recorded_at=now)
    memory.save(path)
    return answer


def dream(client, memory, limit):
    return memory.dream(count_prompt_tokens, client.context-DREAM_OUTPUT-RESERVE,
                        DREAM_OUTPUT, limit=limit)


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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="Test in a temporary directory")
    args = parser.parse_args()
    client = StrataClient()
    print(client.model, "context:", client.context, "| token budget: UTF-8 estimate")
    if args.smoke:
        smoke(client)
        return
    path = Path(__file__).resolve().parent / "database_strata" / "memory.json"
    memory = load(client, path)
    print("Separate test memory:", path, "| sys / context / dream [N] / quit")
    try:
        while True:
            text = input("User: ").strip()
            if not text:
                continue
            if text in ("quit", "eject"):
                if text == "eject":
                    print("Leaving Strata running.")
                break
            if text == "sys":
                print(memory.system_prompt)
            elif text == "context":
                print(memory.chat_messages())
            elif text.split()[0] == "dream":
                parts = text.split()
                if len(parts) > 2 or (len(parts) == 2 and
                    (not parts[1].isdecimal() or int(parts[1]) < 1)):
                    print("Usage: dream [positive integer]")
                    continue
                print("processed, points, failed:", dream(client, memory,
                      int(parts[1]) if len(parts) == 2 else None))
            else:
                try:
                    turn(client, memory, path, text)
                except (ValueError, RuntimeError) as exc:
                    print("[Turn]", exc)
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        memory.save(path)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"FAIL: {error}")
