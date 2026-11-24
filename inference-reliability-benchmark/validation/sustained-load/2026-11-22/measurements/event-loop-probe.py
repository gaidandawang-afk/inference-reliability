"""Local event-loop probe using archived resource samples; never contacts a target."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import statistics
import sys
import time

from reliability_harness import evaluation
from reliability_harness.execution import _Scope, _OUTPUT, _arguments
ARCHIVE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name('event-loop-probe-vllm.json')
OUTPUT = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(__file__).with_name('event-loop-probe-results.json')
record = json.loads(ARCHIVE.read_text(encoding='utf-8'))['record']
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else None
if LIMIT:
    for task in ('baseline', 'sample'):
        for row in record['runs'][task]:
            row['output']['processes'] = row['output']['processes'][:LIMIT]
# Keep the measured original predicate while the executable case is being fixed.
predicate = json.loads(Path(__file__).with_name('event-loop-probe-results.json').read_text(encoding='utf-8'))['predicate']


def scope_at(count):
    scope = _Scope(record['runs'].keys(), ['sample', 'status', 'spacing'])
    for name in ['configuration', 'warmup', 'warmup_end', 'baseline', 'load']:
        for row in record['runs'][name]:
            scope.publish(deepcopy(row))
    for index in range(count):
        for name in ['sample', 'status', 'spacing']:
            row = deepcopy(record['runs'][name][min(index, len(record['runs'][name]) - 1)])
            if index >= len(record['runs'][name]):
                row['execution_id'] = f'{name}:{index}'
                row['flow_path'] = [['sequence', 5], ['repeat', index], ['sequence', ['sample', 'status', 'spacing'].index(name)]]
            scope.publish(row)
            scope.slots[name, (index,)] = _OUTPUT, row.get('output')
    return scope


async def timed(fn):
    gaps = []
    done = False

    async def heartbeat():
        previous = time.perf_counter()
        while not done:
            await asyncio.sleep(0)
            now = time.perf_counter()
            gaps.append((now - previous) * 1000)
            previous = now

    task = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    start = time.perf_counter()
    value = fn()
    elapsed = (time.perf_counter() - start) * 1000
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    done = True
    await task
    return elapsed, max(gaps), value


async def main():
    evaluation.compile_filter(predicate['jq'])
    results = []
    for count in [1, 10, 30, 50, 70]:
        scope = scope_at(count)
        current = {'current': scope['current']}
        functions = {
            'materialize_scope': lambda: dict(scope),
            'reference_handle': lambda: _arguments({'ref': '/current/load/output/handle_id'}, scope),
            'jq_full_scope': lambda: evaluation.test(predicate, scope),
            'jq_current_only': lambda: evaluation.test(predicate, current),
        }
        for name, fn in functions.items():
            observed = [await timed(fn) for _ in range(7)]
            results.append({'rounds': count, 'operation': name,
                            'elapsed_median_ms': round(statistics.median(row[0] for row in observed), 3),
                            'heartbeat_max_ms': round(max(row[1] for row in observed), 3)})
    report = {'archive': str(ARCHIVE), 'process_limit': LIMIT, 'samples': len(record['runs']['sample']),
              'processes_per_sample': [len(row['output']['processes']) for row in record['runs']['sample'][:3]],
              'predicate': predicate, 'results': results}
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


asyncio.run(main())
