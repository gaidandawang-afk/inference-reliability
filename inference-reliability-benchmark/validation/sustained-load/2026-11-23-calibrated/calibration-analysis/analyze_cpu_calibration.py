"""Reconstruct calibration observations; never score or change an input archive.

Usage: python analyze_cpu_calibration.py ENGINE_DIRECTORY --output report.json
Run again after additional phases arrive. Only completed result/host pairs are
read. All times are Linux monotonic seconds. CPU rates are logical CPU cores.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median


def overlap(a, b, c, d):
    return max(0.0, min(b, d) - max(a, c))


def distribution(values):
    values = [x for x in values if x is not None]
    if not values:
        return {'count': 0}
    return {'count': len(values), 'min': min(values), 'max': max(values),
            'mean': mean(values), 'median': median(values), 'span': max(values) - min(values)}


def dynamics(points):
    if not points:
        return {'count': 0}
    values = [v for _, v in points]
    deltas = [b - a for a, b in zip(values, values[1:])]
    center = median(values)
    return {**distribution(values), 'first': values[0], 'last': values[-1],
            'first_to_last': values[-1] - values[0],
            'first_to_last_percent': (values[-1] - values[0]) / values[0] * 100 if values[0] else None,
            'slope_per_second': slope(points), 'adjacent_differences': deltas,
            'adjacent_absolute_median': median(abs(d) for d in deltas) if deltas else None,
            'adjacent_absolute_max': max((abs(d) for d in deltas), default=None),
            'adjacent_absolute_median_percent': median(abs(d) for d in deltas) / abs(center) * 100 if deltas and center else None,
            'span_percent': (max(values) - min(values)) / abs(center) * 100 if center else None}


def slope(points):
    if len(points) < 2:
        return None
    tx, vx = mean(p[0] for p in points), mean(p[1] for p in points)
    denominator = sum((t - tx) ** 2 for t, _ in points)
    return sum((t - tx) * (v - vx) for t, v in points) / denominator if denominator else None


def counter_windows(points, starts, width):
    """Integrate successive counter intervals; a gap/reset leaves a null window."""
    result = []
    for start in starts:
        amount = covered = 0.0
        for left, right in zip(points, points[1:]):
            if left is None or right is None:
                continue
            at, av = left
            bt, bv = right
            if bt <= at or bv < av:
                continue
            seconds = overlap(start, start + width, at, bt)
            amount += (bv - av) * seconds / (bt - at)
            covered += seconds
        result.append({'rate': amount / width if covered >= width - 1e-5 else None,
                       'covered_seconds': covered})
    return result


def identity(row):
    return row['host_pid'], row['start_time']


def host_analysis(host, start, duration):
    snapshots = host['samples']
    starts = [start + i * 10 for i in range(math.floor(duration / 10))]
    cpu = [(r['cpu_sampled_at'], r['cpu_stat']['usage_usec'] / 1e6)
           if 'cpu_stat' in r else None for r in snapshots]
    cgroup = counter_windows(cpu, starts, 10)
    throttling = {}
    for field in ('nr_periods', 'nr_throttled', 'throttled_usec'):
        scale = 1e6 if field == 'throttled_usec' else 1
        points = [(r['cpu_sampled_at'], r['cpu_stat'][field] / scale)
                  if field in r.get('cpu_stat', {}) else None for r in snapshots]
        throttling[field] = counter_windows(points, starts, 10)
    process_rows = [{identity(p): p for p in r.get('processes', []) if p['target']} for r in snapshots]
    identities = sorted({key for rows in process_rows for key in rows})
    processes = []
    for key in identities:
        points = [(r[key]['cpu_sampled_at'], r[key]['cpu_seconds']) if key in r else None
                  for r in process_rows]
        values = counter_windows(points, starts, 10)
        names = sorted({rows[key]['comm'] for rows in process_rows if key in rows})
        processes.append({'host_pid': key[0], 'start_time': key[1], 'names': names, 'windows': values})
    windows = []
    for i, begin in enumerate(starts):
        required = []
        changed = False
        # Every target identity seen near this window contributes. A membership
        # change crossing a window is incomplete, not zero CPU for the missing PID.
        for j, (left, right) in enumerate(zip(process_rows, process_rows[1:])):
            a = snapshots[j].get('cpu_sampled_at')
            b = snapshots[j + 1].get('cpu_sampled_at')
            if a is not None and b is not None and overlap(begin, begin + 10, a, b):
                changed |= set(left) != set(right)
                required.extend(set(left) | set(right))
        keys = set(required)
        parts = [p['windows'][i]['rate'] for p in processes if (p['host_pid'], p['start_time']) in keys]
        target = sum(parts) if keys and not changed and all(x is not None for x in parts) else None
        total = cgroup[i]['rate']
        windows.append({'start_seconds': begin - start, 'end_seconds': begin + 10 - start,
                        'target_cpu_cores': target, 'cgroup_cpu_cores': total,
                        'other_cpu_cores': total - target if total is not None and target is not None else None,
                        'target_identity_count': len(keys), 'membership_changed': changed,
                        'cgroup_covered_seconds': cgroup[i]['covered_seconds']})
    middle = [w for w in windows if duration / 4 <= w['start_seconds'] and w['end_seconds'] <= 3 * duration / 4]
    if not middle:
        middle = windows[1:-1]
    tail = [w for w in windows if w['start_seconds'] >= max(0, duration - 60)]
    def summarize(rows):
        return {name: distribution(r[name] for r in rows)
                for name in ('target_cpu_cores', 'cgroup_cpu_cores', 'other_cpu_cores')}
    throttle_summary = {}
    middle_indices = [i for i, w in enumerate(windows) if w in middle]
    for field, entries in throttling.items():
        throttle_summary[field] = {'unit': 'seconds_per_second' if field == 'throttled_usec' else 'events_per_second',
                                  'middle': distribution(entries[i]['rate'] for i in middle_indices),
                                  'windows_10s': entries}
    period_rates = [throttling['nr_periods'][i]['rate'] for i in middle_indices]
    throttled_rates = [throttling['nr_throttled'][i]['rate'] for i in middle_indices]
    throttle_summary['middle_fraction_of_periods_throttled'] = (
        sum(throttled_rates) / sum(period_rates)
        if period_rates and all(x is not None for x in period_rates + throttled_rates) and sum(period_rates) else None)
    memory = [(r['memory_sampled_at'], r['memory_stat']['anon']) for r in snapshots
              if 'memory_stat' in r and 'anon' in r['memory_stat']]
    memory_windows = []
    for at in starts:
        values = [v for t, v in memory if at <= t < at + 10]
        memory_windows.append({'start_seconds': at - start, 'bytes': mean(values) if values else None})
    last_180 = {name: dynamics([(w['start_seconds'], w[name]) for w in windows
                                if w['start_seconds'] >= max(0, duration - 180) and w[name] is not None])
                for name in ('target_cpu_cores', 'cgroup_cpu_cores', 'other_cpu_cores')}
    last_180['anonymous_memory_bytes'] = dynamics([(w['start_seconds'], w['bytes']) for w in memory_windows
                                                  if w['start_seconds'] >= max(0, duration - 180) and w['bytes'] is not None])
    minute_rows = []
    for offset in range(0, math.floor(duration / 60) * 60, 60):
        points = [(t - start, value) for t, value in memory if start + offset <= t < start + offset + 60]
        values = [v for _, v in points]
        if not values:
            continue
        differences = [b - a for a, b in zip(values, values[1:])]
        center = median(values)
        minute_rows.append({'start_seconds': offset, 'end_seconds': offset + 60,
                           **distribution(values), 'first': values[0], 'last': values[-1],
                           'first_to_last_bytes': values[-1] - values[0],
                           'first_to_last_percent': (values[-1] - values[0]) / values[0] * 100 if values[0] else None,
                           'slope_bytes_per_second': slope(points),
                           'median_absolute_deviation_bytes': median(abs(v - center) for v in values),
                           'positive_steps': sum(d > 0 for d in differences),
                           'negative_steps': sum(d < 0 for d in differences),
                           'zero_steps': sum(d == 0 for d in differences)})
    return {'metadata': host['metadata'], 'windows_10s': windows, 'per_process': processes,
            'middle_interval_seconds': [middle[0]['start_seconds'], middle[-1]['end_seconds']] if middle else None,
            'middle': summarize(middle), 'last_60s': summarize(tail),
            'throttling': throttle_summary,
            'last_180s': last_180, 'anonymous_memory_windows_10s': memory_windows,
            'anonymous_memory_60s': minute_rows,
            'cpu_max_values': sorted({r['cpu_max'] for r in snapshots if 'cpu_max' in r}),
            'snapshot_errors': [{'index': i, 'error': r.get('error'), 'process_errors': r.get('errors')}
                                for i, r in enumerate(snapshots) if r.get('error') or r.get('errors')],
            'limitations': ['other_cpu_cores is cgroup minus observed target CPU, not attribution to the sampler',
                            'process counters use clock ticks; simultaneous reads are not atomic',
                            'middle excludes the first and last phase quarters; it is an analysis interval, not proof of steadiness']}


def hold_summary(points, start, end):
    area = covered = positive = 0.0
    observed = []
    for (at, av), (bt, _) in zip(points, points[1:]):
        seconds = overlap(start, end, at, bt)
        if seconds:
            area += av * seconds
            covered += seconds
            positive += seconds if av > 0 else 0
            observed.append(av)
    return {'time_weighted_mean': area / covered if covered else None,
            'positive_time_fraction': positive / covered if covered else None,
            'covered_seconds': covered, **distribution(observed)}


def load_analysis(result):
    runs = result['record']['runs']
    load = runs['load_end'][0]['output']
    start, end = load['started_at'], load['end_at']
    duration = end - start
    windows = [{'start_seconds': i * 10, 'end_seconds': (i + 1) * 10,
                'tokens': 0, 'sent': 0, 'completed': 0} for i in range(math.floor(duration / 10))]
    token_issues, all_events = [], []
    for row in load['requests']:
        previous, last_at = 0, None
        for event in row['output_events']:
            delta = event['completion_tokens'] - previous
            if delta <= 0 or last_at is not None and event['at'] < last_at:
                token_issues.append({'request': row['index'], 'event': event, 'issue': 'nonmonotonic event'})
            all_events.append((event['at'], delta))
            index = int((event['at'] - start) // 10)
            if 0 <= index < len(windows):
                windows[index]['tokens'] += delta
            previous, last_at = event['completion_tokens'], event['at']
        if previous != row['completion_tokens']:
            token_issues.append({'request': row['index'], 'issue': 'event total differs from completion_tokens'})
        for field, name in (('sent_at', 'sent'), ('end_at', 'completed')):
            at = row.get(field)
            if at is not None:
                index = int((at - start) // 10)
                if 0 <= index < len(windows):
                    windows[index][name] += 1
    for window in windows:
        window['tokens_per_second'] = window['tokens'] / 10
    middle_start, middle_end = start + duration / 4, start + 3 * duration / 4
    gauges = {}
    for field in ('running', 'waiting'):
        labels = sorted({item['labels'] for r in runs.get('pressure', []) for item in r.get('output', {}).get(field, [])})
        gauges[field] = {}
        for label in labels:
            points = [(r['output']['monotonic_seconds'], item['value'])
                      for r in runs.get('pressure', []) if 'output' in r
                      for item in r['output'][field] if item['labels'] == label]
            gauges[field][label] = {'during_send': hold_summary(points, start, end),
                                    'middle': hold_summary(points, middle_start, middle_end)}
    requests = load['requests']
    complete = [r for r in requests if r['sent_at'] is not None and r['status_code'] == 200 and
                r['done'] and r['ended'] and r['error'] is None and r['completion_tokens'] == r['budget']]
    middle_requests = [r for r in requests if r['sent_at'] is not None and middle_start <= r['sent_at'] < middle_end]
    latency = [r['end_at'] - r['sent_at'] for r in middle_requests if r['end_at'] is not None]
    ttft = [r['first_output_at'] - r['sent_at'] for r in middle_requests if r['first_output_at'] is not None]
    return {'started_at': start, 'end_at': end, 'ended_at': load['ended_at'],
            'planned': load['planned_count'], 'sent': load['sent_count'], 'complete': len(complete),
            'unsent_reasons': dict(Counter(r['not_sent_reason'] for r in requests if r['sent_at'] is None)),
            'errors': dict(Counter(str(r['error']) for r in requests if r['error'] is not None)),
            'windows_10s': windows, 'token_event_issues': token_issues,
            'observed_tokens_total': sum(delta for _, delta in all_events),
            'tokens_per_second_during_send': sum(delta for at, delta in all_events if start <= at < end) / duration,
            'tokens_per_second_middle': sum(delta for at, delta in all_events if middle_start <= at < middle_end) / (middle_end - middle_start),
            'actual_sent_rps_middle': len(middle_requests) / (middle_end - middle_start),
            'latency_middle_sent_requests': distribution(latency), 'ttft_middle_sent_requests': distribution(ttft),
            'engine_gauges': gauges,
            'drain_seconds': load['ended_at'] - end,
            'record_error': result['record']['error']}


def analyze_directory(directory):
    phases = []
    for host_path in sorted(directory.glob('*-host.json')):
        result_path = host_path.with_name(host_path.name.replace('-host.json', '.json'))
        if not result_path.is_file():
            continue
        result_bytes, host_bytes = result_path.read_bytes(), host_path.read_bytes()
        result, host = json.loads(result_bytes), json.loads(host_bytes)
        if not result['record']['runs'].get('load_end'):
            phases.append({'file': result_path.name, 'record_error': result['record']['error']})
            continue
        load = load_analysis(result)
        phase = result['record']['metadata']['phase']
        phases.append({'phase': phase, 'files': {'result': result_path.name, 'host': host_path.name},
                       'sha256': {'result': hashlib.sha256(result_bytes).hexdigest(), 'host': hashlib.sha256(host_bytes).hexdigest()},
                       'host': host_analysis(host, load['started_at'], load['end_at'] - load['started_at']), 'load': load})
    names = {p['phase']['name']: p for p in phases if 'phase' in p}
    sampler = {}
    if 'sampler-off' in names and 'sampler-on' in names:
        for metric in ('target_cpu_cores', 'cgroup_cpu_cores', 'other_cpu_cores'):
            off = names['sampler-off']['host']['middle'][metric].get('mean')
            on = names['sampler-on']['host']['middle'][metric].get('mean')
            sampler[metric] = {'off': off, 'on': on, 'on_minus_off': on - off if on is not None and off is not None else None}
        sampler['interpretation'] = 'Sequential observation, not causal attribution: service demand, engine state and auxiliary activity can also differ.'
    saturation = []
    saturated_phases = [p for p in phases if p.get('phase', {}).get('name', '').startswith('saturation-')]
    for previous, current in zip(saturated_phases, saturated_phases[1:]):
        a, b = previous['load'], current['load']
        saturation.append({'from': previous['phase']['name'], 'to': current['phase']['name'],
                           'offered_rps_ratio': current['phase']['requests_per_second'] / previous['phase']['requests_per_second'],
                           'actual_sent_rps_ratio': b['actual_sent_rps_middle'] / a['actual_sent_rps_middle'] if a['actual_sent_rps_middle'] else None,
                           'token_throughput_ratio': b['tokens_per_second_middle'] / a['tokens_per_second_middle'] if a['tokens_per_second_middle'] else None,
                           'before_tokens_per_second': a['tokens_per_second_middle'], 'after_tokens_per_second': b['tokens_per_second_middle'],
                           'before_waiting': a['engine_gauges']['waiting'], 'after_waiting': b['engine_gauges']['waiting'],
                           'before_ttft': a['ttft_middle_sent_requests'], 'after_ttft': b['ttft_middle_sent_requests']})
    return {'directory': str(directory.resolve()), 'purpose': 'calibration observations, no benchmark verdict',
            'cpu_unit': 'logical CPU cores = CPU seconds / wall seconds', 'phases': phases,
            'sampler_comparison': sampler, 'saturation_comparisons': saturation,
            'saturation_interpretation': 'Evaluate throughput response to increased actual admitted load together with persistent waiting and latency. A single max_running sample does not establish saturation.'}


def self_test():
    # Unequal intervals and window clipping must preserve 90 CPU seconds / 10s.
    assert counter_windows([(0, 0), (1, 0), (10, 90)], [0], 10)[0]['rate'] == 9
    assert counter_windows([(0, 0), (10, 20), (20, 60)], [5], 10)[0]['rate'] == 3
    assert counter_windows([(0, 0), None, (10, 90)], [0], 10)[0]['rate'] is None
    assert counter_windows([(0, 10), (10, 0)], [0], 10)[0]['rate'] is None
    assert hold_summary([(0, 0), (2, 5), (10, 0)], 0, 10)['time_weighted_mean'] == 4
    snapshots = []
    for at in (0, 10, 20):
        snapshots.append({'cpu_sampled_at': at, 'cpu_stat': {'usage_usec': at * 3000000},
                          'memory_sampled_at': at, 'memory_stat': {'anon': 100}, 'cpu_max': 'max 100000',
                          'processes': [{'host_pid': pid, 'start_time': 1, 'comm': 'test', 'target': True,
                                         'cpu_sampled_at': at + pid / 100, 'cpu_seconds': at}
                                        for pid in (1, 2)]})
    host = {'metadata': {}, 'samples': snapshots}
    report = host_analysis(host, 5, 10)
    assert report['windows_10s'][0]['target_cpu_cores'] == 2
    assert report['windows_10s'][0]['other_cpu_cores'] == 1
    snapshots[1]['processes'][0]['start_time'] = 2
    assert host_analysis(host, 5, 10)['windows_10s'][0]['target_cpu_cores'] is None
    request = {'index': 0, 'sent_at': 0, 'end_at': 12, 'first_output_at': 1,
               'output_events': [{'at': 1, 'completion_tokens': 2}, {'at': 11, 'completion_tokens': 5}],
               'completion_tokens': 5, 'status_code': 200, 'done': True, 'ended': True,
               'error': None, 'budget': 5}
    result = {'record': {'error': None, 'runs': {'load_end': [{'output': {
        'started_at': 0, 'end_at': 10, 'ended_at': 12, 'planned_count': 1, 'sent_count': 1, 'requests': [request]}}]}}}
    report = load_analysis(result)
    assert report['observed_tokens_total'] == 5
    assert report['tokens_per_second_during_send'] == 0.2
    assert report['windows_10s'][0]['tokens'] == 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    self_test()
    report = analyze_directory(args.directory)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'phases': len(report['phases']), 'output': str(args.output)}, ensure_ascii=False))
