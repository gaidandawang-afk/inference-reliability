"""Independent standard-library arithmetic for the declared relative rules."""
from math import isfinite
from statistics import median


def number(value):
    return type(value) in (int, float) and isfinite(value)


def longest(flags):
    best = current = 0
    for flag in flags:
        current = current + 1 if flag else 0
        best = max(best, current)
    return best


def accumulated(values, origin):
    previous = origin
    positive = []
    for value in values:
        positive.append(max(0, value - previous))
        previous = value
    return max(0, min(values[-1] - origin, sum(positive) - max(positive)))


def concordance(values, deadband):
    pairs = [(right - left) for i, left in enumerate(values) for right in values[i + 1:]]
    return sum(1 if delta > deadband else -1 if delta < -deadband else 0 for delta in pairs) / len(pairs)


def summarize(values, config, margin, stability, mode):
    count = config['baseline_windows']
    baseline, scored = values[:count], values[count:]
    if not all(number(value) for value in values):
        return {'available': False, 'calibration_reason': 'missing_window_samples'}
    base = median(baseline)
    noise = max(baseline) - min(baseline)
    differences = [right - left for left, right in zip(baseline, baseline[1:])]
    center = median(differences)
    jitter = median(abs(value - center) for value in differences)
    deadband = jitter * config['noise_multiplier']
    base_tau = concordance(baseline, deadband)
    base_amplitude = accumulated(baseline, baseline[0])
    stable = base_tau < config['trend_tau'] or base_amplitude <= abs(base) * stability
    delta = max(abs(base) * margin, noise * config['noise_multiplier'])
    unscaled = mode == 'rate' and base == noise == 0 and any(value > 0 for value in scored)
    reason = 'baseline_unstable' if not stable else 'unscaled_nonzero_rate' if unscaled else None
    checks = []
    for index, value in enumerate(scored):
        prefix = scored[:index + 1]
        tau = concordance(prefix[-config['trend_windows']:], deadband) if len(prefix) >= config['trend_windows'] else None
        amplitude = accumulated(prefix, base)
        excess = longest(value > base + delta for value in prefix)
        trigger = (excess >= config['consecutive_windows'] if mode == 'rate' else
                   tau is not None and tau >= config['trend_tau'] and amplitude > delta)
        checks.append({'index': index, 'value': value, 'tau': tau, 'amplitude': amplitude,
                       'trigger': reason is None and trigger})
    return {'available': reason is None, 'calibration_reason': reason, 'baseline': base,
            'noise': noise, 'jitter': jitter, 'trend_deadband': deadband, 'margin': margin,
            'delta': delta, 'threshold': base + delta, 'baseline_tau': base_tau,
            'baseline_amplitude': base_amplitude, 'baseline_stability_fraction': stability,
            'baseline_stable': stable, 'baseline_windows': baseline, 'windows': scored,
            'window_checks': checks, 'maximum': max(scored),
            'longest_excess': longest(value > base + delta for value in scored) if mode == 'rate' else None,
            'trigger': any(row['trigger'] for row in checks)}


def windows(points, origin, config, counter):
    begin = origin + config['warmup_seconds']
    width = config['window_seconds']
    count = int((config['baseline_seconds'] + config['scoring_seconds']) / width)
    output = []
    for index in range(count):
        start, end = begin + index * width, begin + (index + 1) * width
        if counter:
            amount = covered = 0
            for (left_at, left), (right_at, right) in zip(points, points[1:]):
                if not all(number(v) for v in (left_at, right_at, left, right)) or right_at <= left_at or right < left:
                    continue
                overlap = max(0, min(right_at, end) - max(left_at, start))
                covered += overlap
                amount += (right - left) * overlap / (right_at - left_at)
            output.append(amount / width if covered >= width - 1e-6 else None)
        else:
            values = [value for at, value in points if number(at) and start <= at < end]
            output.append(sum(values) / len(values) if values and all(number(v) for v in values) else None)
    return output


def compare(expected, actual, path=''):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [{'path': path, 'independent': expected, 'archived': actual}]
        return [row for key, value in expected.items() for row in compare(value, actual.get(key), path + '/' + str(key))]
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return [{'path': path, 'independent': expected, 'archived': actual}]
        return [row for index, (left, right) in enumerate(zip(expected, actual))
                for row in compare(left, right, path + '/' + str(index))]
    if number(expected) and number(actual):
        equal = abs(expected - actual) <= max(1e-6, abs(expected) * 1e-9)
    else:
        equal = type(expected) is type(actual) and expected == actual
    return [] if equal else [{'path': path, 'independent': expected, 'archived': actual}]


def resource_check(record):
    runs = record['runs']
    config = runs['configuration'][0]['output']
    origin = runs['load'][0]['output']['started_at']
    raw = [runs['idle_before'][0].get('output'),
           *[row.get('output') for row in runs['sample']], runs['sample_end'][0].get('output')]
    raw = [row or {} for row in raw]
    archived = runs['resource_values'][0]['output']
    calculated = {}

    def measured(points, spec):
        result = summarize(windows(points, origin, config, spec['counter']), config,
                           spec['margin'], spec['baseline_stability_fraction'],
                           'rate' if spec['counter'] else 'accumulation')
        if not all(number(at) and number(value) for at, value in points):
            result.update(available=False, calibration_reason='missing_samples', trigger=False)
        return result

    identities = sorted({(p['pid'], p['start_time']) for row in raw for p in row.get('processes', [])})
    for name, spec in config['resource_specs'].items():
        if name == 'cpu':
            per_process = []
            for pid, birth in identities:
                points = []
                for row in raw:
                    process = next((p for p in row.get('processes', []) if (p['pid'], p['start_time']) == (pid, birth)), {})
                    points.append((process.get('cpu_sampled_at'), process.get('cpu_seconds')))
                per_process.append({'pid': pid, 'start_time': birth,
                                    'windows': windows(points, origin, config, True),
                                    'available': all(number(at) and number(value) for at, value in points)})
            count = int((config['baseline_seconds'] + config['scoring_seconds']) / config['window_seconds'])
            values = [sum(p['windows'][i] for p in per_process)
                      if per_process and all(number(p['windows'][i]) for p in per_process) else None for i in range(count)]
            result = summarize(values, config, spec['margin'], spec['baseline_stability_fraction'], 'rate')
            result.update(source='per_process_cpu_seconds', clock='cpu_sampled_at', process_windows=per_process)
            if any(not p['available'] for p in per_process):
                result.update(available=False, calibration_reason='missing_process_cpu_samples', trigger=False)
            calculated[name] = result
        else:
            metric = spec['metric']
            calculated[name] = measured([(row.get('metric_times', {}).get(metric), row.get('metrics', {}).get(metric)) for row in raw], spec)
    calculated['per_process'] = {}
    for name, field in (('descriptors', 'fds'), ('mappings', 'mapping_count')):
        rows = []
        spec = config['resource_specs'][name]
        for pid, birth in identities:
            points = []
            for sample in raw:
                process = next((p for p in sample.get('processes', []) if (p['pid'], p['start_time']) == (pid, birth)), None)
                value = None if 'processes' not in sample else 0 if process is None else process.get(field)
                points.append((sample.get('metric_times', {}).get(spec['metric']), value))
            rows.append({**measured(points, spec), 'pid': pid, 'start_time': birth})
        calculated['per_process'][name] = rows
    calculated['per_device'] = []
    for identity in sorted({p['id'] for row in raw for p in row.get('devices', [])}):
        points = []
        for sample in raw:
            device = next((p for p in sample.get('devices', []) if p['id'] == identity), {})
            points.append((device.get('monotonic_seconds'), device.get('used_bytes')))
        calculated['per_device'].append({**measured(points, config['resource_specs']['device_memory']), 'id': identity})
    mismatches = compare(calculated, archived)
    return {'calculated': calculated, 'differences': mismatches, 'matches_archive': not mismatches}


def service_check(record):
    from math import ceil
    runs = record['runs']
    config = runs['configuration'][0]['output']
    load = runs['load_end'][0]['output']
    origin = runs['load'][0]['output']['started_at']
    begin = origin + config['warmup_seconds']
    scoring = begin + config['baseline_seconds']
    end = origin + config['duration_seconds']
    width = config['window_seconds']
    count = int((config['baseline_seconds'] + config['scoring_seconds']) / width)
    requests = []
    for request in load['requests']:
        complete = (request['sent_at'] is not None and request['status_code'] == 200 and request['rid'] is not None
                    and request['rid_consistent'] and request['done'] and request['ended'] and request['error'] is None
                    and request['finish_type'] == 'length' and request['completion_tokens'] == request['budget'])
        events = [event['at'] for event in request['output_events']]
        row = {'at': request['scheduled_at'], 'complete': complete,
               'ttft': request['first_output_at'] - request['sent_at'] if number(request['first_output_at']) and number(request['sent_at']) else None,
               'latency': request['end_at'] - request['sent_at'] if number(request['sent_at']) and number(request['end_at']) and request['done'] and request['ended'] else None, 'output_gap': None}
        if events and number(request['end_at']) and request['done'] and request['ended']:
            times = events + [request['end_at']]
            row['output_gap'] = max(right - left for left, right in zip(times, times[1:]))
        requests.append(row)
    calculated = {'timing': {}}
    for name in ('ttft', 'latency', 'output_gap'):
        values = []
        for index in range(count):
            found = [row[name] for row in requests if begin + index * width <= row['at'] < begin + (index + 1) * width and number(row[name])]
            values.append(sorted(found)[ceil(len(found) * .95) - 1]
                          if len(found) >= config['min_requests_per_window'] and all(number(v) for v in found) else None)
        result = summarize(values, config, config['service_margin'], config['service_baseline_stability_fraction'], 'rate')
        baseline = [row[name] for row in requests if begin <= row['at'] < scoring]
        if baseline and all(number(value) for value in baseline):
            high, spread = max(baseline), max(baseline) - min(baseline)
            limit = high + max(high * config['request_margin'], spread * config['noise_multiplier'])
            scored = [row[name] for row in requests if scoring <= row['at'] < end]
            result.update(baseline_request_maximum=high, baseline_request_range=spread, request_limit=limit,
                          maximum=max((v for v in scored if number(v)), default=None))
            if all(number(v) for v in scored):
                result['trigger'] = result.get('trigger', False) or any(value > limit for value in scored)
            else:
                # Incomplete requests have lower-bound checks in the archived rule.
                # Window integration is still compared; do not invent their outcome here.
                result.pop('trigger', None)
                result['available'] = False
                if result.get('calibration_reason') is None:
                    result['calibration_reason'] = 'incomplete_request_observation'
        calculated['timing'][name] = result
    intervals = [(row['sent_at'], row['end_at']) for row in load['requests'] if row['sent_at'] is not None]
    if all(number(a) and number(b) and b >= a for a, b in intervals):
        active, oldest = [], []
        for index in range(count):
            start, stop = begin + index * width, begin + (index + 1) * width
            overlapping = [(a, b) for a, b in intervals if a < stop and b > start]
            edges = [start, *[a for a, _ in overlapping if a >= start]]
            active.append(max(sum(a <= at < b for a, b in overlapping) for at in edges))
            oldest.append(max([0, *[min(b, stop) - a for a, b in overlapping]]))
        calculated['backlog'] = {name: summarize(values, config, config['service_margin'], config['service_baseline_stability_fraction'], 'rate')
                                 for name, values in (('inflight', active), ('oldest', oldest))}
        delay = max(0, max(b for _, b in intervals) - end)
        limit = calculated['timing']['latency'].get('request_limit')
        calculated['backlog'].update(drain_delay_seconds=delay, drain_limit_seconds=limit,
                                     drain_deadline=end + limit if limit is not None else None,
                                     drained=limit is not None and delay <= limit)
    calculated['failure_fraction'] = sum(not row['complete'] for row in requests) / len(requests) if requests else None
    mismatches = compare(calculated, runs['service_values'][0]['output'])
    return {'calculated': calculated, 'differences': mismatches, 'matches_archive': not mismatches}


import argparse
import hashlib
import json
from pathlib import Path


def declared_points(results):
    """One point for each literal True, selected solely by archived metadata."""
    values, items, cases = [], [], []
    for result in results:
        record = result["record"]
        selected = record.get("metadata", {}).get("scoring", {}).get("criteria")
        if selected is None:
            values.append(result["verdict"])
            continue
        case_values = [record.get("criterion_results", {}).get(name, {}).get("value") for name in selected]
        for name, value in zip(selected, case_values):
            items.append({"case": record["case_id"], "criterion": name, "value": value, "points": int(value is True)})
        values.extend(case_values)
        cases.append({"case": record["case_id"], "total": len(selected),
                      "passed": sum(value is True for value in case_values),
                      "criteria": dict(zip(selected, case_values))})
    passed = sum(value is True for value in values)
    summary = {"total": len(values), "passed": passed, "failed": sum(value is False for value in values),
               "undetermined": sum(value is None for value in values), "score": passed / len(values) if values else None}
    if items:
        summary["items"] = items
    return summary, cases


def verify(root):
    report = {"method": "stdlib raw-observation integration, relative rules, request intervals and metadata-selected points", "engines": {}}
    for engine in ("sglang", "vllm"):
        suite = root / engine / "suite"
        session = json.loads((suite / "session.json").read_text(encoding="utf-8"))
        paths = [suite / run["result"] for run in session["runs"]]
        results = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
        resources = [resource_check(result["record"]) for result in results if "resource_values" in result["record"]["runs"]]
        services = [service_check(result["record"]) for result in results if "service_values" in result["record"]["runs"]]
        manual, declared_cases = declared_points(results)
        stored_score = json.loads((suite / "score.json").read_text(encoding="utf-8"))
        score_differences = compare(manual, stored_score, "/score")
        report["engines"][engine] = {
            "archive_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths},
            "resources": resources, "services": services, "manual_score": manual, "declared_case_scores": declared_cases,
            "score_differences": score_differences,
            "verified": bool(resources) and all(row["matches_archive"] for row in resources) and all(row["matches_archive"] for row in services) and not score_differences}
    report["verified"] = all(engine["verified"] for engine in report["engines"].values())
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Directory containing sglang/suite and vllm/suite")
    args = parser.parse_args()
    report = verify(args.root)
    destination = args.root / "independent-observations.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"verified": report["verified"], "report": str(destination)}, ensure_ascii=False))
    raise SystemExit(0 if report["verified"] else 1)
