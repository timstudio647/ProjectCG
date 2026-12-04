
import json

from memory.memory_schema import DREAM_PROMPT, DREAM_RESPONSE_FORMAT, parse_memory_points


class MemoryConsolidator:
    """Consolidate archived dialogue into independent memory points on demand."""

    def __init__(self, database, client, model_id):
        self.database = database
        self.client = client
        self.model_id = model_id

    def run(self, count_tokens, prompt_budget, max_tokens, *, limit=None):
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ValueError("Dream limit must be a positive integer")
        if prompt_budget < 1 or max_tokens < 1:
            raise ValueError("Not enough context space for Dreaming")

        attempted = processed = points_written = failed = 0
        after_turn_id = 0
        while limit is None or attempted < limit:
            turn = self.database.next_pending_turn(after_turn_id)
            if turn is None:
                break
            after_turn_id = turn.turn_id
            attempted += 1
            print(f"[Dream] Processing archived turn {turn.turn_id}...", flush=True)
            try:
                points = self._extract_turn(turn, count_tokens, prompt_budget, max_tokens)
            except ValueError as error:
                # Leave this turn pending and let other turns be processed.
                failed += 1
                print(f"[Dream] Turn {turn.turn_id} pending: {error}")
                continue

            if self.database.store_turn(turn, points):
                processed += 1
                points_written += len(points)
                print(f"[Dream] Turn {turn.turn_id}: saved {len(points)} memory point(s)")
            else:
                print(f"[Dream] Turn {turn.turn_id} already processed")

        return processed, points_written, failed

    def _extract_turn(self, turn, count_tokens, prompt_budget, max_tokens):
        context = {
            "recorded_at": turn.recorded_at,
            "user_text": turn.user_text,
            "assistant_text": turn.assistant_text,
            "recent_memory_notes": self.database.recent_memory_notes(turn.turn_id),
        }
        while True:
            messages = [
                {"role": "system", "content": DREAM_PROMPT},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ]
            used_tokens = count_tokens(messages)
            if used_tokens <= prompt_budget:
                break
            if not context["recent_memory_notes"]:
                raise ValueError(
                    f"Archive turn uses {used_tokens} tokens; input budget is {prompt_budget}. "
                    "Load the model with a larger context length to retry."
                )
            # Keep the target turn intact; omit older reference notes first.
            context["recent_memory_notes"].pop(0)

        response = self.client.chat.completions.create(
            model=self.model_id,
            messages=messages,
            response_format=DREAM_RESPONSE_FORMAT,
            temperature=0,
            stream=False,
            max_tokens=max_tokens,
        )
        if not response.choices or response.choices[0].finish_reason != "stop":
            raise ValueError("Dreaming returned an incomplete response")
        content = response.choices[0].message.content
        if not content:
            raise ValueError("Dreaming returned an empty response")
        return parse_memory_points(content)
