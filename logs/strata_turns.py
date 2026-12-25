"""Run only synthetic messages in temporary memory. Report wall time including count."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from logs.strata_fast import FastClient, StableMemory, MemoryManager, OUTPUT, RESERVE


def bench():
    client = FastClient()
    print("Model", client.model, "context", client.context, flush=True)
    for kind in [MemoryManager, StableMemory]:
        print("Mode:", kind.__name__, flush=True)
        with TemporaryDirectory(prefix="cg-bench-") as folder:
            m = kind("Always reply only OK.", client, client.model)
            m.load(Path(folder)/"memory.json")
            t = datetime(2026, 1, 1, tzinfo=timezone.utc)
            # Use equal-length histories, changing only where the current time goes.
            m.record_turn("Initial notes: " + "The library opens at noon. " * 440,
                          "OK", recorded_at=t)
            samples = []
            for n in range(4):
                text = f"Check {n}. Reply OK."
                now = t + timedelta(seconds=10*(n+1))
                start = perf_counter()
                messages, count, dropped = m.fit_chat(text, client.count,
                                client.context-OUTPUT-RESERVE, now=now)
                if dropped:
                    raise ValueError("Not enough context for benchmark")
                before = perf_counter()
                result = client.generate(messages, 32)
                elapsed = (client.first_text_at-start)*1000
                print(f"turn={n} count_ms={(before-start)*1000:.1f} native={count} "
                      f"delta={client.actual-count} wall_ms={elapsed:.1f}", flush=True)
                if n:
                    samples.append(elapsed)
                m.record_turn(text, result, recorded_at=now)
            print(kind.__name__, "warm_median_ms=", round(median(samples),1), flush=True)


if __name__ == "__main__":
    bench()
