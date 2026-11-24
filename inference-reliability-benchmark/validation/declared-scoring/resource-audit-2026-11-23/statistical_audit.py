"""Read-only audit of archived resource timing; alternatives are diagnostics, not new scores."""
from pathlib import Path
import json
import statistics

ROOT = Path(__file__).resolve().parent.parent / '2026-11-22'
OUT = Path(__file__).parent


def longest(values):
    current = result = 0
    for value in values:
        current = current + 1 if value else 0
        result = max(result, current)
    return result


def summarize(windows):
    baseline = statistics.mean(windows[:2])
    return {'windows': windows, 'baseline': baseline, 'threshold': baseline * 1.2,
            'longest_excess': longest([value > baseline * 1.2 for value in windows[2:]])}


report = {'method': 'Independent arithmetic over archived samples. Alternative aggregations and clocks only test sensitivity; original scores and thresholds are unchanged.', 'engines': {}}
for engine in ('sglang', 'vllm'):
    path = ROOT / engine / 'suite/03-authored-sustained-stability.json'
    record = json.loads(path.read_text(encoding='utf-8'))['record']
    runs = record['runs']
    origin = runs['load'][0]['output']['started_at']
    raw = [runs['baseline'][0]['output']] + [run['output'] for run in runs['sample']]
    times = [sample['monotonic_seconds'] - origin for sample in raw]
    data = {'baseline_started_relative': raw[0]['started_at'] - origin,
            'baseline_completed_relative': times[0], 'sample_count': len(raw) - 1,
            'final_completed_relative': times[-1],
            'first_samples': [], 'metrics': {}}
    for index, (previous, sample) in enumerate(zip(raw, raw[1:])):
        elapsed = sample['monotonic_seconds'] - previous['monotonic_seconds']
        if index < 12:
            data['first_samples'].append({
                'index': index, 'started_relative': sample['started_at'] - origin,
                'completed_relative': sample['monotonic_seconds'] - origin,
                'elapsed_since_previous': elapsed,
                'duration': sample['monotonic_seconds'] - sample['started_at'],
                'tx_delta': sample['metrics']['device_tx_bytes'] - previous['metrics']['device_tx_bytes'],
                'tx_rate': (sample['metrics']['device_tx_bytes'] - previous['metrics']['device_tx_bytes']) / elapsed,
                'io_delta': sample['metrics']['io_write_bytes'] - previous['metrics']['io_write_bytes'],
                'socket_bytes': sample['metrics']['socket_bytes'],
                'inflight': runs['status'][index]['output']['inflight']})
    for field, output_name, counter in (
            ('device_tx_bytes', 'device_transfer', True),
            ('device_rx_bytes', 'device_receive', True),
            ('io_write_bytes', 'storage_io', True),
            ('socket_bytes', 'network_buffer', False)):
        metrics = data['metrics'][field] = {}
        for clock in ('monotonic_seconds', 'started_at', 'midpoint'):
            ts = [(s['monotonic_seconds'] if clock == 'monotonic_seconds' else
                   s['started_at'] if clock == 'started_at' else
                   (s['started_at'] + s['monotonic_seconds']) / 2) - origin for s in raw]
            values = [(raw[i]['metrics'][field] - raw[i-1]['metrics'][field]) / (ts[i] - ts[i-1])
                      for i in range(1, len(raw))] if counter else [s['metrics'][field] for s in raw]
            at = ts[1:] if counter else ts
            windows = [statistics.mean(v for t, v in zip(at, values) if w*10 <= t < (w+1)*10)
                       for w in range(12)]
            metrics['sample_mean_' + clock] = summarize(windows)
        original = runs['resource_values'][0]['output'][output_name]
        assert all(abs(a-b) <= max(1e-7, abs(b)*1e-12) for a,b in
                   zip(metrics['sample_mean_monotonic_seconds']['windows'], original['windows']))
        assert metrics['sample_mean_monotonic_seconds']['longest_excess'] == original['longest_excess']
        if counter:
            weighted = []
            clipped = []
            for w in range(12):
                segments = [(times[i]-times[i-1], raw[i]['metrics'][field]-raw[i-1]['metrics'][field])
                            for i in range(1,len(raw)) if w*10 <= times[i] < (w+1)*10]
                weighted.append(sum(delta for dt,delta in segments) / sum(dt for dt,delta in segments))
                duration = count = 0
                for i in range(1,len(raw)):
                    overlap = max(0, min(times[i],(w+1)*10)-max(times[i-1],w*10))
                    count += overlap * (raw[i]['metrics'][field]-raw[i-1]['metrics'][field]) / (times[i]-times[i-1])
                    duration += overlap
                clipped.append(count / duration)
            metrics['duration_weighted_same_endpoint_buckets'] = summarize(weighted)
            metrics['counter_interpolation_at_window_boundaries'] = summarize(clipped)
    first, last = raw[0], raw[-1]
    initial_processes = {p['pid']: p for p in first['processes']}
    data['write_accounting'] = {
        'cgroup_increment': last['metrics']['io_write_bytes'] - first['metrics']['io_write_bytes'],
        'processes': [{'pid': p['pid'], 'title': p['title'],
                       'write_increment': p['io_write_bytes'] - initial_processes[p['pid']]['io_write_bytes']}
                      for p in last['processes']]}
    data['write_accounting']['process_increment_sum'] = sum(p['write_increment'] for p in data['write_accounting']['processes'])
    report['engines'][engine] = data

report['minimal_rate_average_example'] = {
    'selection_window': [0, 10],
    'two_intervals': [{'from': -0.01, 'to': 0.99, 'seconds': 1, 'bytes': 0, 'rate': 0},
                      {'from': 0.99, 'to': 9.99, 'seconds': 9, 'bytes': 900, 'rate': 100}],
    'arithmetic_mean_of_rates': 50, 'bytes_divided_by_elapsed_seconds': 90,
    'note': 'Both interval endpoints are strictly inside [0,10), so the existing bucket includes both. Over their covered interval [-0.01,9.99], bytes/time is 90 B/s; equal weighting gives 50 B/s. This demonstrates the estimator difference, not a proposed threshold change.'}
(OUT / 'statistical-audit.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
print(json.dumps({'output': str(OUT / 'statistical-audit.json'),
                  'original_windows_reproduced': 8, 'changed_production_or_scores': False}))
