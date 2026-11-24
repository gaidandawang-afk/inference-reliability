"""Check frozen baseline rules against observed six-window segments, without tuning."""
import hashlib
import argparse
import json
from pathlib import Path
from statistics import median

import jq
import yaml


ROOT = Path(__file__).resolve().parent
BENCHMARK = ROOT.parents[3]


def verify(values, spec, config):
    if any(value is None for value in values):
        return {'complete': False, 'baseline_stable': False}
    base = median(values)
    differences = [b - a for a, b in zip(values, values[1:])]
    middle = median(differences)
    jitter = median(abs(delta - middle) for delta in differences)
    noise = max(values) - min(values)
    deadband = jitter * config['noise_multiplier']
    pairs = [b - a for i, a in enumerate(values) for b in values[i + 1:]]
    signs = [1 if value > deadband else -1 if value < -deadband else 0 for value in pairs]
    raw = [1 if value > 0 else -1 if value < 0 else 0 for value in pairs]
    tau = sum(signs) / len(signs)
    ups = [max(0, delta) for delta in [0, *differences]]
    amplitude = max(0, min(values[-1] - values[0], sum(ups) - max(ups)))
    tolerance = abs(base) * spec['baseline_stability_fraction']
    return {'complete': True, 'baseline': base, 'noise': noise, 'jitter': jitter,
            'trend_deadband': deadband, 'raw_tau': sum(raw) / len(raw), 'baseline_tau': tau,
            'deadband_positive_pairs': signs.count(1), 'deadband_negative_pairs': signs.count(-1),
            'deadband_ties': signs.count(0), 'baseline_amplitude': amplitude,
            'stability_tolerance': tolerance, 'baseline_stability_fraction': spec['baseline_stability_fraction'],
            'baseline_stable': tau < config['trend_tau'] or amplitude <= tolerance,
            'delta': max(abs(base) * spec['margin'], noise * config['noise_multiplier'])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--freeze', type=Path, default=ROOT.parent / 'rule-freeze.json')
    parser.add_argument('--case', type=Path, default=BENCHMARK / 'src/reliability_benchmark/cases/sustained-load-stability.yaml')
    parser.add_argument('--observations', type=Path, default=ROOT / 'harness-windows.jsonl')
    parser.add_argument('--output', type=Path, default=ROOT / 'frozen-baseline-verification.json')
    args = parser.parse_args()
    freeze_bytes = args.freeze.read_bytes()
    freeze = json.loads(freeze_bytes)
    config = freeze['configuration']
    case_bytes = args.case.read_bytes()
    assert hashlib.sha256(case_bytes).hexdigest() == freeze['case_sha256'], 'case changed after freeze'
    case = yaml.safe_load(case_bytes)
    definitions = case['tasks']['resource_values']['arguments']['jq'].split('def windows(')[0]
    program = jq.compile(definitions + '. as $v | relative_summary(.windows+.windows;.config;.spec.margin;.spec.baseline_stability_fraction;"gauge")')
    records = [json.loads(line) for line in args.observations.read_text(encoding='utf-8-sig').splitlines()]
    results = []
    for record in records:
        for name, spec in config['resource_specs'].items():
            metric = 'target_cpu_cores' if name == 'cpu' else spec['metric']
            if metric not in record['metrics']:
                continue
            for segment, observations in record['metrics'][metric]['segments'].items():
                actual = verify(observations['windows'], spec, config)
                if actual['complete']:
                    computed = program.input_value({'windows': observations['windows'], 'config': config, 'spec': spec}).first()
                    for key in ('baseline', 'noise', 'jitter', 'trend_deadband', 'baseline_tau', 'baseline_amplitude', 'baseline_stable', 'delta'):
                        left, right = actual[key], computed[key]
                        assert left == right or isinstance(left, float) and abs(left - right) < max(1e-8, abs(left) * 1e-12), (name, segment, key, left, right)
                results.append({'engine': record['engine'], 'name': name, 'metric': metric, 'segment': segment, **actual})
        spec = {'margin': config['service_margin'], 'baseline_stability_fraction': config['service_baseline_stability_fraction']}
        for name in ('ttft', 'latency', 'output_gap'):
            for segment, observations in record['metrics'][name + '_p95']['segments'].items():
                results.append({'engine': record['engine'], 'name': name, 'metric': name + '_p95',
                                'segment': segment, **verify(observations['windows'], spec, config)})
    output = {'freeze_sha256': hashlib.sha256(freeze_bytes).hexdigest(), 'case_sha256': freeze['case_sha256'],
              'purpose': 'Baseline-rule verification only; not a scoring run or threshold selection',
              'jq_matches_independent_python': True, 'segments': results,
              'summary': {engine: {'total': sum(r['engine'] == engine for r in results),
                                  'unstable': [{'name': r['name'], 'segment': r['segment'], 'raw_tau': r.get('raw_tau'),
                                                'baseline_tau': r.get('baseline_tau'), 'baseline_amplitude': r.get('baseline_amplitude'),
                                                'stability_tolerance': r.get('stability_tolerance')}
                                               for r in results if r['engine'] == engine and not r['baseline_stable']],
                                  'raw_tau_changed_by_deadband': sum(r['engine'] == engine and r.get('raw_tau') != r.get('baseline_tau') for r in results)}
                          for engine in ('sglang', 'vllm')}}
    args.output.write_text(json.dumps(output, indent=2), encoding='utf-8')
    print(json.dumps(output['summary'], indent=2))


if __name__ == '__main__':
    main()
