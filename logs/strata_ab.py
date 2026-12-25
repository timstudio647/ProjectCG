"""Synthetic latency benchmark. Does not open a ProjectCG database."""
import json
from statistics import median
from time import perf_counter
from logs.strata_client import StrataClient


def run(client, messages):
    body = dict(model=client.model, messages=messages, reasoning_effort='none',
                temperature=0, max_tokens=16, stream=True,
                stream_options={'include_usage': True})
    t0 = perf_counter()
    first = usage = None
    done = False
    with client._open('/chat/completions', body) as stream:
        for line in stream:
            if not line.startswith(b'data:'):
                continue
            data = line[5:].strip()
            if data == b'[DONE]':
                done = True
                break
            chunk = json.loads(data)
            if chunk.get('error'):
                raise ValueError(chunk['error'])
            usage = chunk.get('usage') or usage
            for c in chunk.get('choices') or []:
                if (c.get('delta') or {}).get('content') and first is None:
                    first = perf_counter() - t0
    if not done or not first or not usage:
        raise ValueError('No complete measurement')
    return (round(1000*first, 1), usage['prompt_tokens'],
            (usage.get('prompt_tokens_details') or {}).get('cached_tokens'))


def bench():
    client = StrataClient()
    print(client.model, client.context, flush=True)
    def msg(role, text):
        return {'role': role, 'content': text}
    run(client, [msg('user', 'Reply OK')])
    for mode in ('dynamic', 'stable'):
        samples = []
        for n in range(4):
            stamp = f'[time 12:00:0{n}]'
            system = 'Reply only OK. Synthetic session ' + mode
            messages = [msg('system', system + (stamp if mode == 'dynamic' else ''))]
            for i in range(48):
                messages += [msg('user', f'Log {i}. ' + 'The library opens at noon. ' * 6),
                             msg('assistant', 'Recorded.')]
            messages.append(msg('user', (stamp if mode=='stable' else '') + f'Check {n}. Reply OK'))
            result = run(client, messages)
            print(mode, n, 'first_ms,prompt,cached=', result, flush=True)
            if n:
                samples.append(result[0])
        print(mode, 'warm_median_ms=', median(samples), flush=True)


if __name__ == '__main__':
    bench()
