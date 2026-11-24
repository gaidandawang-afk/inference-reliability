"""Run external-resource cases with controlled observations and real YAML criteria."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from importlib.resources import as_file
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reliability_benchmark.cli import cases
from reliability_benchmark.scoring import score
from reliability_harness.api import default_registry
from reliability_harness.evaluation import evaluate, replay
from reliability_harness.execution import execute
from reliability_harness.planning import build


IDS = ('c2-cpu-quota', 'c2-memory-reclaim', 'c2-device-clock',
       'c2-slow-device', 'c2-network-bandwidth')


async def controlled(case_id, missing_at=None, restore_failure=False):
    with as_file(cases()[case_id]) as path:
        plan, bindings = build(path, default_registry())
    config = plan['tasks']['configuration']['arguments']['value']
    if config['resource'] == 'gpu_clock':
        config['gpu_ids'] = ['GPU-0', 'GPU-1']
    clock, origin, active_value, selected = 100., 100., None, []
    limited_at, restored_at = None, None

    def read(args):
        pressure = max(0., min(clock, restored_at if restored_at is not None else clock)
                       - limited_at) if limited_at is not None else 0.
        metrics = {'cpu': {'cpu_seconds': clock * .4, 'throttled_periods': int(pressure)},
                   'memory_high': {'memory_current_bytes': 100 * 2**20, 'memory_high_events': int(pressure)},
                   'network_rate': {'tx_bytes': clock * 10000, 'overlimits': int(pressure)},
                   'gpu_clock': {}}[config['resource']]
        devices = []
        if config['resource'] == 'gpu_clock':
            for index in range(2):
                identity = f'GPU-{index}'
                if args.get('gpu_ids') and identity not in args['gpu_ids']:
                    continue
                devices.append({'id': identity,
                                'clock_mhz': active_value if active_value is not None and identity in selected else 2000,
                                'supported_clock_mhz': [300, 600, 900, 1200, 1500, 1800, 2100],
                                'utilization_percent': 60})
        return {'resource': config['resource'], 'scope': {'target': 'controlled'},
                'settings': {'value': active_value, 'raw': {'value': active_value}},
                'metrics': metrics, 'devices': devices,
                'processes': [{'pid': 12, 'start_time': 5}], 'monotonic_seconds': clock}

    async def resource_read(args, ctx):
        if clock == missing_at:
            raise OSError('controlled resource observation unavailable')
        return read(args)

    async def limit(args, ctx):
        nonlocal active_value, limited_at, selected
        before = read(args)
        active_value, limited_at = args['value'], clock
        selected = args.get('gpu_ids', [])
        return {'handle_id': 'restriction', 'resource': config['resource'],
                'before': before, 'after': read(args), 'requested': deepcopy(args)}

    async def restore(args, ctx):
        nonlocal active_value, restored_at
        if restore_failure:
            raise OSError('controlled restoration failed')
        selector = {'gpu_ids': selected}
        before = read(selector)
        active_value, restored_at = None, clock
        return {'resource': config['resource'], 'restored': True, 'before': before, 'after': read(selector)}

    async def load(args, ctx):
        return {'handle_id': 'load', 'started_at': origin,
                'end_at': origin + args['duration_seconds'],
                'planned_count': int(args['duration_seconds'] * args['requests_per_second'])}

    async def collect(args, ctx):
        requests = []
        count = int(config['duration_seconds'] * config['requests_per_second'])
        for index in range(count):
            at = origin + index / config['requests_per_second']
            latency = .5 if at < limited_at else (2. if restored_at is None or at < restored_at else .75)
            requests.append({'index': index, 'scheduled_at': at, 'sent_at': at,
                             'first_output_at': at + .125, 'end_at': at + latency,
                             'budget': 64, 'rid': f'request-{index}', 'status_code': 200,
                             'prompt_tokens': 12, 'completion_tokens': 64, 'rid_consistent': True,
                             'done': True, 'ended': True, 'finish_type': 'length', 'error': None,
                             'output_events': [{'at': at + .125, 'completion_tokens': 32},
                                               {'at': at + latency - .125, 'completion_tokens': 64}],
                             'not_sent_reason': None})
        return {'handle_id': 'load', 'started_at': origin, 'end_at': origin + config['duration_seconds'],
                'ended_at': clock, 'planned_count': count, 'sent_count': count,
                'stopped': True, 'requests': requests}

    async def sleep(args, ctx):
        nonlocal clock
        clock += args['seconds']
        await asyncio.sleep(0)

    async def now(args, ctx):
        return {'monotonic_seconds': clock}

    async def stop(args, ctx):
        return args

    handlers = {'harness.resource.read': resource_read, 'harness.resource.limit': limit,
                'harness.resource.restore': restore, 'inference.load.start': load,
                'inference.load.collect': collect, 'inference.load.stop': stop,
                'kernel.sleep': sleep, 'kernel.clock': now}
    mocks = {key: replace(op, handler=handlers[key], implementation={'id': f'fixture.{key}', 'kind': 'mock'})
             if key in handlers else op for key, op in bindings.items()}
    record = await execute(plan, mocks, None)
    evaluate(plan['criteria'], record)
    return plan, record, bindings


async def recalculate(plan, record, bindings):
    runs = record['runs']
    args = {'value': {'config': runs['configuration'][0]['output'], 'load': runs['load_end'][0]['output'],
                      'limit': runs['limit'][0]['output'], 'restore': runs['restore'][0]['output']},
            'jq': plan['tasks']['service_values']['arguments']['jq']}
    output = await bindings['kernel.transform'].handler(args, None)
    runs['service_values'][0].update(arguments=deepcopy(args), output=output)
    if 'service_values' in record['rounds']:
        record['rounds']['service_values'][0] = deepcopy(output)
    return evaluate(plan['criteria'], record)


def counterexample(name, source):
    record = deepcopy(source)
    runs = record['runs']
    resource = runs['configuration'][0]['output']['resource']
    pressure_at = runs['limit'][0]['output']['before']['monotonic_seconds']
    recovery_at = runs['restore'][0]['output']['after']['monotonic_seconds']
    pressure = next(row for row in runs['load_end'][0]['output']['requests']
                    if pressure_at < row['sent_at'] < recovery_at)
    recovery = next(row for row in runs['load_end'][0]['output']['requests'] if row['sent_at'] >= recovery_at)
    if name == 'no_effect':
        if resource == 'gpu_clock':
            for sample in runs['pressure']:
                for device in sample['output']['devices']:
                    device['clock_mhz'] = 2000
        else:
            field = {'cpu': 'throttled_periods', 'memory_high': 'memory_high_events',
                     'network_rate': 'overlimits'}[resource]
            start = 'after' if resource == 'network_rate' else 'before'
            value = runs['limit'][0]['output'][start]['metrics'][field]
            for sample in runs['pressure']:
                sample['output']['metrics'][field] = value
    elif name == 'short_delivery':
        pressure['completion_tokens'] = 63
        pressure['output_events'][-1]['completion_tokens'] = 63
    elif name == 'pressure_stall':
        pressure.update(end_at=pressure['sent_at'] + 30, first_output_at=None, done=False, ended=False,
                        completion_tokens=0, finish_type=None, output_events=[],
                        error={'type': 'TimeoutError', 'message': 'controlled wait exceeded'})
    elif name == 'no_recovery':
        recovery['end_at'] = recovery['sent_at'] + 3
        recovery['output_events'][-1]['at'] = recovery['end_at'] - .125
    elif name == 'missing':
        runs['pressure'][0].pop('output')
    elif name == 'identity':
        runs['pressure'][0]['output']['processes'][0]['start_time'] += 1
    else:
        raise ValueError(name)
    return record


class ExternalResourceCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = {case: asyncio.run(controlled(case)) for case in IDS}

    def scored(self, record, verdict):
        with TemporaryDirectory() as temporary:
            path = Path(temporary)
            result = {'record': record, 'verdict': verdict}
            (path / 'result.json').write_text(json.dumps(result), encoding='utf-8')
            self.assertEqual(replay(result)['verdict'], verdict)
            return score({'runs': [{'result': 'result.json'}]}, path)

    def test_all_five_cases_execute_one_continuous_load_and_restore_before_recovery(self):
        for case, (plan, record, _) in self.records.items():
            with self.subTest(case=case):
                self.assertIsNone(record['error'])
                self.assertIs(evaluate(plan['criteria'], record), True)
                self.assertEqual(self.scored(record, True)['passed'], 1)
                runs = record['runs']
                self.assertEqual(len(runs['load']), 1)
                self.assertEqual(runs['load_end'][0]['output']['planned_count'], 60)
                self.assertEqual([len(runs[name]) for name in ('baseline','pressure','recovery')], [30,60,30])
                self.assertLess(runs['restore'][0]['output']['after']['monotonic_seconds'],
                                runs['recovery'][0]['output']['monotonic_seconds'])
                self.assertEqual(runs['service_values'][0]['output']['pressure_limit_seconds'], 5.)
                self.assertEqual(runs['service_values'][0]['output']['recovery_limit_seconds'], 1.)
                self.assertEqual(runs['service_values'][0]['output']['actual_limit_seconds'], 60.)
                self.assertEqual(runs['service_values'][0]['output']['recovery_seconds'], 30.)

    def test_each_effect_delivery_stall_recovery_missing_and_identity_counterexample_scores_zero(self):
        decisive = {'no_effect': 'pressure_effect', 'short_delivery': 'complete_load',
                    'pressure_stall': 'pressure_service', 'no_recovery': 'recovery_service',
                    'missing': 'continuous', 'identity': 'continuous'}
        for case, (plan, original, bindings) in self.records.items():
            for scenario, criterion in decisive.items():
                with self.subTest(case=case, scenario=scenario):
                    record = counterexample(scenario, original)
                    verdict = asyncio.run(recalculate(plan, record, bindings))
                    self.assertIs(record['criterion_results'][criterion]['value'], None if scenario == 'missing' else False)
                    summary = self.scored(record, verdict)
                    self.assertEqual((summary['total'], summary['passed']), (1, 0))
                    if scenario == 'no_effect':
                        self.assertIsNone(record['error'])
                        self.assertIs(record['criterion_results']['complete_load']['value'], True)
                        self.assertIs(record['criterion_results']['restored']['value'], True)

    def test_control_values_come_from_measured_baseline_and_supported_gpu_clocks(self):
        expected = {'c2-cpu-quota': .2, 'c2-memory-reclaim': int(100 * 2**20 * .95),
                    'c2-network-bandwidth': 96000, 'c2-device-clock': 900, 'c2-slow-device': 900}
        for case, (_, record, _) in self.records.items():
            with self.subTest(case=case):
                args = record['runs']['limit'][0]['arguments']
                self.assertAlmostEqual(args['value'], expected[case])
                self.assertIs(args['exclusive'], True)
                if case in ('c2-device-clock', 'c2-slow-device'):
                    self.assertEqual(args['restore_clock'], 'default')
                    self.assertEqual(args['gpu_ids'], ['GPU-0'] if case == 'c2-slow-device' else ['GPU-0','GPU-1'])

    def test_early_removed_limit_cannot_pass_on_an_earlier_counter_increment(self):
        fields = {'c2-cpu-quota': 'throttled_periods', 'c2-memory-reclaim': 'memory_high_events',
                  'c2-network-bandwidth': 'overlimits'}
        for case, field in fields.items():
            plan, original, bindings = self.records[case]
            for stage in ('pressure', 'restore_before'):
                with self.subTest(case=case, stage=stage):
                    record = deepcopy(original)
                    runs = record['runs']
                    limit = runs['limit'][0]['output']
                    start = 'after' if case == 'c2-network-bandwidth' else 'before'
                    for sample in runs['pressure']:
                        sample['output']['metrics'][field] = limit[start]['metrics'][field] + 1
                    if stage == 'pressure':
                        for sample in runs['pressure'][1:]:
                            sample['output']['settings'] = deepcopy(limit['before']['settings'])
                    else:
                        runs['restore'][0]['output']['before']['settings'] = deepcopy(limit['before']['settings'])
                    verdict = asyncio.run(recalculate(plan, record, bindings))
                    self.assertIs(record['criterion_results']['pressure_effect']['value'], False)
                    self.assertIs(record['criterion_results']['complete_load']['value'], True)
                    self.assertIs(record['criterion_results']['restored']['value'], True)
                    self.assertEqual(self.scored(record, verdict)['passed'], 0)

    def test_read_failure_does_not_skip_explicit_restore(self):
        plan, record, _ = asyncio.run(controlled('c2-cpu-quota', missing_at=150.))
        self.assertIs(record['runs']['restore'][0]['output']['restored'], True)
        self.assertIs(evaluate(plan['criteria'], record), None)
        self.assertEqual(self.scored(record, None)['passed'], 0)

    def test_reclaim_during_the_limit_write_counts_as_an_observed_effect(self):
        plan, original, bindings = self.records['c2-memory-reclaim']
        record = deepcopy(original)
        record['runs']['limit'][0]['output']['after']['metrics']['memory_high_events'] = 1
        for run in record['runs']['pressure']:
            run['output']['metrics']['memory_high_events'] = 1
        self.assertIs(asyncio.run(recalculate(plan, record, bindings)), True)

    def test_failed_restore_is_a_missing_observation_and_cannot_earn_a_point(self):
        plan, record, _ = asyncio.run(controlled('c2-cpu-quota', restore_failure=True))
        self.assertNotIn('output', record['runs']['restore'][0])
        verdict = evaluate(plan['criteria'], record)
        self.assertIs(record['criterion_results']['restored']['value'], None)
        self.assertEqual(self.scored(record, verdict)['passed'], 0)

    def test_request_already_inflight_at_injection_cannot_inflate_baseline_or_escape_pressure_check(self):
        for case, (plan, original, bindings) in self.records.items():
            with self.subTest(case=case):
                record = deepcopy(original)
                runs = record['runs']
                boundary = runs['limit'][0]['output']['before']['monotonic_seconds']
                request = [r for r in runs['load_end'][0]['output']['requests'] if r['sent_at'] < boundary][-1]
                request['end_at'] = request['sent_at'] + 10
                request['output_events'][-1]['at'] = request['end_at'] - .125
                verdict = asyncio.run(recalculate(plan, record, bindings))
                observed = runs['service_values'][0]['output']
                self.assertEqual(observed['baseline_max_seconds'], .5)
                self.assertEqual(observed['pressure_limit_seconds'], 5.)
                self.assertTrue(any(r['at'] == request['sent_at'] for r in observed['pressure']))
                self.assertIs(record['criterion_results']['complete_load']['value'], True)
                self.assertIs(record['criterion_results']['pressure_service']['value'], False)
                self.assertEqual(self.scored(record, verdict)['passed'], 0)

    def test_reported_limit_and_recovery_durations_use_observed_control_times(self):
        plan, original, bindings = self.records['c2-cpu-quota']
        record = deepcopy(original)
        record['runs']['limit'][0]['output']['after']['monotonic_seconds'] += 2
        record['runs']['restore'][0]['output']['after']['monotonic_seconds'] += 3
        asyncio.run(recalculate(plan, record, bindings))
        result = record['runs']['service_values'][0]['output']
        self.assertEqual(result['actual_limit_seconds'], 58.)
        self.assertEqual(result['recovery_seconds'], 27.)
