"""ProjectCG's text-only Strata adapter. No imports from LM Studio."""
import json
import os
from time import perf_counter
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MODEL = "qwen4-35b-a3b-ud-iq4_xs"


def count_prompt_tokens(messages):
    """Conservative estimate, NOT a tokenizer. Leave space for template overhead."""
    return 128 + sum(32 + len(m["content"].encode("utf-8")) for m in messages)


def repeated_tail(text):
    tail = text[-192:]
    return any(tail.endswith(tail[-n:] * 6)
               for n in range(1, min(32, len(tail) // 6) + 1)
               if any(c.isalnum() for c in tail[-n:]))


class StrataClient:
    def __init__(self, base="http://127.0.0.1:8080/v1"):
        self.base = base
        self.chat = SimpleNamespace(completions=self)
        entries = self._json("/models")["data"]
        model = next((m for m in entries if m["id"] == MODEL
                      and m.get("status", {}).get("value") == "loaded"), None)
        if not model:
            raise RuntimeError(f"Expected loaded model {MODEL}; check Strata.")
        self.model = model["id"]
        self.context = int(model["context_length"])
        if self.context < 4096:
            raise ValueError("Context too small for this preset")

    def _open(self, path, payload=None):
        headers = {"Content-Type": "application/json"}
        if key := os.getenv("STRATA_API_KEY"):
            headers["Authorization"] = "Bearer " + key
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        try:
            return urlopen(Request(self.base + path, data=body, headers=headers), timeout=180)
        except HTTPError as exc:
            with exc:
                detail = exc.read(800).decode("utf-8", "replace")
            if exc.code == 502 and "structured_output_failed" in detail:
                raise ValueError("Invalid structured output (HTTP 502)") from exc
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc

    def _json(self, path, payload=None):
        with self._open(path, payload) as response:
            return json.load(response)

    def create(self, **params):
        """The non-streaming subset used by MemoryManager and MemoryConsolidator."""
        if params.get("stream") or params["model"] != self.model:
            raise ValueError("Unexpected memory request")
        params["reasoning_effort"] = "none"
        result = self._json("/chat/completions", params)
        choices = result.get("choices") or []
        if not choices or choices[0].get("finish_reason") != "stop":
            raise ValueError("Incomplete memory response")
        content = (choices[0].get("message") or {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Missing memory content")
        choice = SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=content))
        return SimpleNamespace(choices=[choice])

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
        return answer
