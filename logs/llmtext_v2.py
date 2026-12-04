import sqlite3
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import lmstudio as lms
from openai import OpenAIError

from logs.llmClient import client, eject_model, generate_response
from memory.memory_manager import MemoryManager


MEMORY_PATH = Path(__file__).resolve().parent / "database" / "memory.json"
MAX_OUTPUT_TOKENS = 1024
DREAM_MAX_OUTPUT_TOKENS = 2048
CONTEXT_BUFFER_TOKENS = 32


def run_dream(memory, model_id, command):
    parts = command.split()
    if len(parts) > 2:
        raise ValueError("Usage: dream [positive number of turns]")
    try:
        limit = None if len(parts) == 1 else int(parts[1])
    except ValueError as error:
        raise ValueError("Usage: dream [positive number of turns]") from error
    if limit is not None and limit < 1:
        raise ValueError("Dream limit must be a positive integer")

    model = lms.llm(model_id)
    context_limit = model.get_context_length()
    output_limit = min(DREAM_MAX_OUTPUT_TOKENS, max(1, context_limit // 4))
    prompt_budget = context_limit - output_limit - CONTEXT_BUFFER_TOKENS
    processed, points, failed = memory.dream(
        partial(count_prompt_tokens, model), prompt_budget, output_limit, limit=limit
    )
    print(
        f"[Dream] Finished | Turns processed: {processed} | "
        f"Memory points: {points} | Pending due to invalid or oversized input: {failed}"
    )


def chat_loop(memory, model_id):
    while True:
        user_text = input("User: ").strip()
        if user_text == "quit":
            return False
        if user_text == "eject":
            return True
        if user_text == "context":
            print(memory.chat_messages())
            continue
        if user_text == "sys":
            print(memory.system_prompt)
            continue
        if not user_text:
            continue
        if user_text.split(maxsplit=1)[0] == "dream":
            try:
                run_dream(memory, model_id, user_text)
            except KeyboardInterrupt:
                print("\n[Dream] Interrupted; committed memories have been preserved.")
            except Exception as error:
                print(f"[Dream] {error}")
            continue

        received_at = datetime.now(timezone.utc)
        try:
            model = lms.llm(model_id)
            context_limit = model.get_context_length()
            output_limit = min(MAX_OUTPUT_TOKENS, max(1, context_limit // 4))
            prompt_budget = context_limit - output_limit - CONTEXT_BUFFER_TOKENS
            count_tokens = partial(count_prompt_tokens, model)
            messages, used_tokens, dropped = memory.fit_chat(
                user_text, count_tokens, prompt_budget, now=received_at
            )
        except Exception as error:
            print(f"[Token budget] {error}")
            continue

        print(
            f"[Token budget] Input {used_tokens}/{prompt_budget} | "
            f"Context {context_limit} | Output reserved {output_limit} | "
            f"Oldest turns omitted {dropped}"
        )
        try:
            response = generate_response(messages, model_id, max_tokens=output_limit)
        except OpenAIError as error:
            print(f"[Chat] {error}")
            continue
        if not response.strip():
            continue

        try:
            memory.archive_oldest(dropped)
        except (OSError, sqlite3.Error, ValueError) as error:
            print(f"[Archive] Could not archive old turns; kept active history: {error}")
        else:
            if dropped:
                print(f"[Archive] Saved {dropped} complete turn(s) to history_archive.sqlite3")
        try:
            memory.extract_and_apply(
                user_text,
                count_tokens=count_tokens,
                prompt_budget=prompt_budget,
                max_tokens=output_limit,
            )
        except (OpenAIError, RuntimeError, ValueError) as error:
            print(f"[Memory] {error}")
        memory.record_turn(user_text, response, recorded_at=received_at)


def count_prompt_tokens(model, messages):
    try:
        prompt = model.apply_prompt_template(lms.Chat.from_history({"messages": messages}))
        return len(model.tokenize(prompt))
    except Exception as error:
        raise RuntimeError(f"LM Studio could not count prompt tokens: {error}") from error


def main():
    model_id = "google/gemma-4-12b-qat"
    persona = "你是一只傲娇猫娘。说话自然，偶尔嘴硬。"
    memory = MemoryManager(persona, client, model_id)
    lms.configure_default_client(client.base_url.netloc.decode("ascii"))

    try:
        memory.load(MEMORY_PATH)
    except (OSError, sqlite3.Error, ValueError) as error:
        print(f"[Memory] Cannot load {MEMORY_PATH}: {error}")
        return 1

    should_eject = False
    save_failed = False
    try:
        should_eject = chat_loop(memory, model_id)
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        try:
            memory.save(MEMORY_PATH)
        except (OSError, ValueError) as error:
            print(f"[Memory] Cannot save {MEMORY_PATH}: {error}")
            save_failed = True

    if should_eject:
        eject_model(model_id)
    return int(save_failed)


if __name__ == "__main__":
    raise SystemExit(main())
