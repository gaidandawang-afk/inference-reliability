"""Reconstruct only Harness resource/request observations from calibration JSON."""
import argparse
import json
import math
from pathlib import Path
from statistics import mean, median


SEGMENTS = [(30, 90), (120, 180), (420, 480), (480, 540), (540, 600)]
COUNTERS = {'io_read_bytes', 'io_write_bytes', 'io_read_operations', 'io_write_operations',
            'network_other_tx_bytes', 'network_other_rx_bytes', 'device_tx_bytes', 'device_rx_bytes'}
GAUGES = {'anonymous_memory_bytes', 'fd_count', 'task_count', 'disk_bytes', 'disk_inodes',
          'kernel_memory_bytes', 'shared_memory_bytes', 'mapping_count', 'conntrack_count',
          'device_memory_bytes', 'tcp_queue_bytes', 'udp_memory_bytes'}


def windows(points, start, counter):
    result = []
    for i in range(60):
        begin, end = start + 10 * i, start + 10 * (i + 1)
        if not counter:
            values = [v for t, v in points if t is not None and begin <= t < end]
            result.append(mean(values) if values and all(v is not None for v in values) else None)
            continue
        amount = coverage = 0.0
        for (at, av), (bt, bv) in zip(points, points[1:]):
            if any(v is None for v in (at, av, bt, bv)) or bt <= at or bv < av:
                continue
            seconds = max(0.0, min(end, bt) - max(begin, at))
            amount += (bv - av) * seconds / (bt - at)
            coverage += seconds
        result.append(amount / 10 if coverage >= 10 - 1e-5 else None)
    return result


def describe(values):
    if any(v is None for v in values):
        return {'windows': values, 'complete': False}
    diffs = [b - a for a, b in zip(values, values[1:])]
    md = median(diffs)
    positive = negative = ties = 0
    for i, first in enumerate(values):
        for last in values[i + 1:]:
            positive += last > first
            negative += last < first
            ties += last == first
    return {'windows': values, 'complete': True, 'median': median(values),
            'range': max(values) - min(values), 'min': min(values), 'max': max(values),
            'adjacent_diff_median': md,
            'adjacent_diff_mad': median(abs(d - md) for d in diffs),
            'adjacent_absolute_diff_median': median(abs(d) for d in diffs),
            'adjacent_absolute_diff_max': max(abs(d) for d in diffs),
            'pairwise_positive': positive, 'pairwise_negative': negative, 'pairwise_ties': ties,
            'tau_a': (positive - negative) / (positive + negative + ties),
            'first_to_last': values[-1] - values[0],
            'first_to_last_percent': (values[-1] - values[0]) / abs(values[0]) * 100 if values[0] else None}


def analyze(path):
    runs = json.loads(path.read_bytes())['record']['runs']
    start = runs['load'][0]['output']['started_at']
    samples = [row['output'] for row in runs['sample'] if 'output' in row]
    resources = {}
    for metric in sorted(COUNTERS | GAUGES):
        points = [(r['metric_times'].get(metric), r['metrics'].get(metric)) for r in samples]
        resources[metric] = windows(points, start, metric in COUNTERS)
    identities = {(p['pid'], p['start_time']) for sample in samples for p in sample['processes']}
    per_process = []
    fallback = False
    for key in sorted(identities):
        points = []
        for sample in samples:
            process = next((p for p in sample['processes'] if (p['pid'], p['start_time']) == key), None)
            if process is None:
                points.append((None, None))
            else:
                fallback |= 'cpu_sampled_at' not in process
                points.append((process.get('cpu_sampled_at', sample['metric_times'].get('fd_count')),
                               process['cpu_seconds']))
        per_process.append({'pid': key[0], 'start_time': key[1], 'windows': windows(points, start, True)})
    resources['target_cpu_cores'] = [sum(p['windows'][i] for p in per_process)
                                   if per_process and all(p['windows'][i] is not None for p in per_process) else None
                                   for i in range(60)]
    requests = runs['load_end'][0]['output']['requests']
    def quantile(values):
        values = sorted(values)
        return values[math.ceil(len(values) * 0.95) - 1] if values else None
    for field in ('ttft', 'latency', 'output_gap'):
        points = []
        for r in requests:
            value = None
            if field == 'ttft' and r['sent_at'] is not None and r['first_output_at'] is not None:
                value = r['first_output_at'] - r['sent_at']
            if field == 'latency' and r['sent_at'] is not None and r['end_at'] is not None and r['done'] and r['ended']:
                value = r['end_at'] - r['sent_at']
            if field == 'output_gap' and r['output_events'] and r['end_at'] is not None and r['done'] and r['ended']:
                times = [e['at'] for e in r['output_events']] + [r['end_at']]
                value = max(b - a for a, b in zip(times, times[1:]))
            points.append((r['scheduled_at'], value))
        resources[field + '_p95'] = [quantile([v for t, v in points if v is not None and start + 10 * i <= t < start + 10 * (i + 1)])
                                     for i in range(60)]
    return {'file': str(path), 'window_seconds': 10, 'window_origin': start,
            'process_cpu_clock': 'cpu_sampled_at' if not fallback else 'metric_times.fd_count (old wheel lacks per-PID times)',
            'metrics': {name: {'windows': values, 'segments': {
                f'{a}-{b}': describe(values[a // 10:b // 10]) for a, b in SEGMENTS}}
                        for name, values in resources.items()}, 'per_process': per_process}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--engine', choices=('sglang', 'vllm'))
    args = parser.parse_args()
    for engine in ([args.engine] if args.engine else ['sglang', 'vllm']):
        result = analyze(args.directory / engine / '01-fixed-low.json')
        result['engine'] = engine
        (args.directory / engine / 'harness-window-analysis.json').write_text(json.dumps(result, indent=2))
        print(json.dumps(result), flush=True)
