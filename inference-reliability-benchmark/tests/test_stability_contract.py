"""Raw-observation counterexamples for the declared stability contract."""
import asyncio
from copy import deepcopy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reliability_benchmark.scoring import score
from test_sustained_load import (configuration, controlled, counterexample, phase, recalculate,
                                 resource_samples, set_device_windows, set_metric_windows,
                                 set_process_windows)


class StabilityContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan, cls.record, cls.bindings = asyncio.run(controlled())
        if cls.record["error"]:
            raise AssertionError(cls.record["error"])

    def recalculate(self, record, criterion=None):
        return asyncio.run(recalculate(self.plan, record, self.bindings, criterion))

    def elapsed(self, record, sample):
        return sample["metric_times"]["io_write_bytes"] - phase(record)[0]

    def resource(self, record, name):
        return record["runs"]["resource_values"][0]["output"][name]

    def counts(self):
        cfg = configuration(self.record)
        return cfg["baseline_windows"], cfg["scoring_seconds"] // cfg["window_seconds"]

    def score(self, record):
        with TemporaryDirectory() as directory:
            Path(directory, "run.json").write_text(json.dumps({"record": record, "verdict": None}), encoding="utf-8")
            return score({"runs": [{"result": "run.json"}]}, directory)

    def test_counter_uses_elapsed_weight_not_average_of_rates(self):
        changed = deepcopy(self.record)
        start = phase(changed)[2] - phase(changed)[0]
        for sample in resource_samples(changed):
            at = self.elapsed(changed, sample)
            sample["metrics"]["io_write_bytes"] = max(0, min(at - start - 1, 9)) * 100
        changed["runs"]["sample"] = [row for row in changed["runs"]["sample"]
                                      if not start + 1 < self.elapsed(changed, row["output"]) < start + 10]
        self.recalculate(changed, "storage_io")
        self.assertAlmostEqual(self.resource(changed, "storage_io")["windows"][0], 90)

    def test_counter_interval_is_split_at_window_boundary(self):
        changed = deepcopy(self.record)
        boundary = phase(changed)[2] - phase(changed)[0] + configuration(changed)["window_seconds"]
        for sample in resource_samples(changed):
            at = self.elapsed(changed, sample)
            sample["metrics"]["io_write_bytes"] = max(0, min(at - boundary + 1, 2)) * 100
        changed["runs"]["sample"] = [row for row in changed["runs"]["sample"]
                                      if self.elapsed(changed, row["output"]) != boundary]
        self.recalculate(changed, "storage_io")
        self.assertEqual(self.resource(changed, "storage_io")["windows"][:2], [10, 10])

    def test_slow_later_collector_does_not_change_actual_counter_intervals(self):
        changed = deepcopy(self.record)
        for index, sample in enumerate(resource_samples(changed)):
            sample["monotonic_seconds"] += .8 if index % 2 else .1
            sample["metric_times"]["cpu_seconds"] += 10 if index % 2 else .5
        self.recalculate(changed)
        for name in ("storage_io", "cpu"):
            self.assertEqual(self.resource(changed, name)["windows"], self.resource(self.record, name)["windows"])

    def test_each_process_cpu_uses_its_own_read_time_and_missing_time_has_no_fallback(self):
        changed = deepcopy(self.record)
        for sample in resource_samples(changed, idle=True):
            process = sample["processes"][0]
            at = process["cpu_sampled_at"] + (.25 if int(process["cpu_sampled_at"]) % 2 else .5)
            process["cpu_sampled_at"] = at
            process["cpu_seconds"] = at * .125
        self.assertIs(self.recalculate(changed, "cpu")["cpu"], True)
        for value in self.resource(changed, "cpu")["windows"]:
            self.assertAlmostEqual(value, .25)
        resource_samples(changed)[100]["processes"][0].pop("cpu_sampled_at")
        self.assertIsNone(self.recalculate(changed, "cpu")["cpu"])
        self.assertEqual(self.resource(changed, "cpu")["calibration_reason"], "missing_process_cpu_samples")

    def test_baseline_is_six_window_median_and_excludes_warmup(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        rates = [10, 20, 30, 40, 50, 10000]
        self.assertEqual(nb, len(rates))
        set_metric_windows(changed, "io_write_bytes", rates, [10] * ns, True)
        self.recalculate(changed, "storage_io")
        result = self.resource(changed, "storage_io")
        self.assertEqual(result["baseline"], 35)
        self.assertEqual(result["windows"], [10] * ns)

    def test_baseline_and_delta_are_frozen_before_formal_growth(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        base = 100.
        set_metric_windows(changed, "anonymous_memory_bytes", [base] * nb, [base * 10] * ns)
        self.assertIs(self.recalculate(changed, "host_memory")["host_memory"], True)
        values = self.resource(changed, "host_memory")
        self.assertEqual(values["baseline"], base)
        self.assertEqual(values["delta"], base * configuration(changed)["resource_specs"]["host_memory"]["margin"])
        self.assertEqual(values["noise"], 0)

    def test_unstable_baseline_is_not_replaced_with_formal_values(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        base = 100.
        fraction = configuration(changed)["resource_specs"]["host_memory"]["baseline_stability_fraction"]
        baseline = [base * (1 + 10 * fraction * index) for index in range(nb)]
        set_metric_windows(changed, "anonymous_memory_bytes", baseline, [baseline[-1]] * ns)
        self.assertIsNone(self.recalculate(changed, "host_memory")["host_memory"])
        result = self.resource(changed, "host_memory")
        self.assertEqual(result["calibration_reason"], "baseline_unstable")
        self.assertEqual(result["baseline_windows"], baseline)

    def test_accumulation_distinguishes_jitter_step_trend_magnitude_and_both(self):
        nb, ns = self.counts()
        cfg = configuration(self.record)
        base = 100.
        delta = base * cfg["resource_specs"]["host_memory"]["margin"]
        jitter = [base, base * 1.001, base * .999, base, base * 1.0005, base * .9995]
        cases = {
            "normal_jitter": (jitter, (jitter * math.ceil(ns / len(jitter)))[:ns], True),
            "one_expansion": ([base] * nb, [base] * 3 + [base * 4] * (ns - 3), True),
            "high_plateau": ([base] * nb, [base * 4] * ns, True),
            "trend_only": ([base] * nb, [base + index * delta / (2 * ns) for index in range(ns)], True),
            "trend_and_magnitude": ([base] * nb, [base + index * delta / 2 for index in range(ns)], False),
            "recovered_spike_then_growth": ([base] * nb,
                [base, base + 10 * delta, base] + [base + index * delta / 2 for index in range(1, ns - 2)], False),
        }
        for name, (baseline, scoring, expected) in cases.items():
            with self.subTest(name=name):
                changed = deepcopy(self.record)
                set_metric_windows(changed, "anonymous_memory_bytes", baseline, scoring)
                self.assertIs(self.recalculate(changed, "host_memory")["host_memory"], expected)

    def test_expansion_and_normal_micro_noise_do_not_exhaust_jump_deduction(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        self.assertEqual((nb, ns), (6, 12))
        baseline = [100, 101, 99, 100, 100.5, 99.5]
        scoring = [200, 198, 200, 198, 200, 198, 200, 200.001, 200.002, 200.003, 200.004, 200.005]
        set_metric_windows(changed, "anonymous_memory_bytes", baseline, scoring)
        self.assertIs(self.recalculate(changed, "host_memory")["host_memory"], True)
        result = self.resource(changed, "host_memory")
        self.assertGreater(result["window_checks"][-1]["amplitude"], result["delta"])
        self.assertGreater(result["trend_deadband"], 0)
        self.assertEqual(result["window_checks"][-1]["tau"], 0)

    def test_increment_mad_removes_baseline_linear_drift(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        baseline = [100, 101.1, 102, 103.2, 104, 105.1]
        self.assertEqual(nb, len(baseline))
        set_metric_windows(changed, "anonymous_memory_bytes", baseline, [105.1] * ns)
        self.recalculate(changed, "host_memory")
        result = self.resource(changed, "host_memory")
        self.assertAlmostEqual(result["jitter"], .1)
        self.assertAlmostEqual(result["trend_deadband"], .1 * configuration(changed)["noise_multiplier"])

    def test_slow_growth_can_accumulate_beyond_one_six_window_span(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        cfg, base = configuration(changed), 100.
        delta = base * cfg["resource_specs"]["host_memory"]["margin"]
        step = delta / (ns - 4)
        values = [base + index * step for index in range(ns)]
        set_metric_windows(changed, "anonymous_memory_bytes", [base] * nb, values)
        self.assertIs(self.recalculate(changed, "host_memory")["host_memory"], False)
        result = self.resource(changed, "host_memory")
        self.assertFalse(result["window_checks"][cfg["trend_windows"] - 1]["trigger"])
        self.assertLess(values[-1] - values[-cfg["trend_windows"]], result["delta"])
        self.assertTrue(result["window_checks"][-1]["trigger"])

    def test_rate_plateau_fails_without_requiring_an_accumulation_trend(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        normal = self.resource(changed, "storage_io")
        set_metric_windows(changed, "io_write_bytes", [normal["baseline"]] * nb,
                           [normal["baseline"] + 2 * normal["delta"]] * ns, True)
        self.assertIs(self.recalculate(changed, "storage_io")["storage_io"], False)
        self.assertEqual(self.resource(changed, "storage_io")["window_checks"][-1]["tau"], 0)

    def test_zero_rate_staying_zero_passes_but_positive_unscaled_rate_is_unknown(self):
        nb, ns = self.counts()
        for formal, expected in ((0, True), (1, None)):
            with self.subTest(formal=formal):
                changed = deepcopy(self.record)
                set_metric_windows(changed, "io_read_bytes", [0] * nb, [formal] * ns, True)
                self.assertIs(self.recalculate(changed, "storage_io")["storage_io"], expected)
                if formal:
                    self.assertEqual(self.resource(changed, "storage_read")["calibration_reason"], "unscaled_nonzero_rate")

    def test_missing_actual_read_time_cannot_earn_the_selected_point(self):
        changed = deepcopy(self.record)
        resource_samples(changed)[100]["metric_times"].pop("io_write_bytes")
        values = self.recalculate(changed)
        self.assertIsNone(values["storage_io"])
        summary = self.score(changed)
        self.assertEqual(summary["total"], 18)
        self.assertEqual(next(item["points"] for item in summary["items"] if item["criterion"] == "storage_io"), 0)

    def test_missing_selected_result_never_shrinks_denominator(self):
        changed = deepcopy(self.record)
        self.recalculate(changed)
        changed["criterion_results"].pop("device_transfer")
        summary = self.score(changed)
        self.assertEqual((summary["total"], summary["passed"], summary["undetermined"]), (18, 17, 1))

    def test_one_process_growth_cannot_be_cancelled_by_another_process(self):
        nb, ns = self.counts()
        for criterion, field in (("descriptors", "fds"), ("mappings", "mapping_count")):
            with self.subTest(criterion=criterion):
                changed = deepcopy(self.record)
                base = resource_samples(changed)[0]["processes"][0][field]
                step = max(1, math.ceil(base * configuration(changed)["resource_specs"][criterion]["margin"] / 2))
                set_process_windows(changed, field, [base] * nb, [base + index * step for index in range(ns)])
                releasing_base = base * 10
                set_process_windows(changed, field, [releasing_base] * nb,
                                    [releasing_base - index * step for index in range(ns)], index=1)
                self.assertIs(self.recalculate(changed, criterion)[criterion], False)
                aggregate = self.resource(changed, criterion)
                self.assertEqual(len(set(aggregate["windows"])), 1)

    def test_two_gpu_memory_changes_cannot_cancel(self):
        changed = deepcopy(self.record)
        nb, ns = self.counts()
        base = 8 * 1024 ** 3
        step = math.ceil(base * configuration(changed)["resource_specs"]["device_memory"]["margin"] / 2)
        set_device_windows(changed, [base] * nb, [base + index * step for index in range(ns)])
        set_device_windows(changed, [base] * nb, [base - index * step for index in range(ns)], index=1)
        self.assertIs(self.recalculate(changed, "device_memory")["device_memory"], False)
        self.assertEqual(len(set(self.resource(changed, "device_memory")["windows"])), 1)

    def test_backlog_uses_request_intervals_instead_of_polling_phase(self):
        changed = deepcopy(self.record)
        for row in changed["runs"]["status"]:
            row["output"].update(inflight=0, oldest_age_seconds=0)
        self.assertIs(self.recalculate(changed, "backlog")["backlog"], True)
        overlapped, _ = counterexample("backlog", changed)
        self.assertIs(self.recalculate(overlapped, "backlog")["backlog"], False)
        summary = overlapped["runs"]["service_values"][0]["output"]["backlog"]
        self.assertEqual(summary["inflight"]["source"], "request_intervals")

    def test_half_open_request_intervals_do_not_count_touching_endpoints_twice(self):
        changed = deepcopy(self.record)
        for row in changed["runs"]["load_end"][0]["output"]["requests"]:
            row["end_at"] = row["sent_at"] + 1
        self.assertIs(self.recalculate(changed, "backlog")["backlog"], True)
        summary = changed["runs"]["service_values"][0]["output"]["backlog"]
        self.assertTrue(all(value == 1 for value in summary["inflight"]["baseline_windows"] + summary["inflight"]["windows"]))

    def test_drain_limit_comes_from_baseline_latency_and_not_the_final_poll(self):
        changed = deepcopy(self.record)
        _, _, _, end = phase(changed)
        original = changed["runs"]["service_values"][0]["output"]["backlog"]
        self.assertEqual(original["drain_limit_seconds"], changed["runs"]["service_values"][0]["output"]["timing"]["latency"]["request_limit"])
        changed["runs"]["load_end"][0]["output"]["requests"][-1]["end_at"] = end + original["drain_limit_seconds"] * 2
        changed["runs"]["status_after"][0]["output"].update(inflight=0, oldest_age_seconds=0, finished=True)
        self.assertIs(self.recalculate(changed, "backlog")["backlog"], False)
        after = changed["runs"]["idle_after"][0]["output"]
        self.assertGreaterEqual(after["started_at"] - end, configuration(changed)["settle_seconds"])

    def test_service_warmup_observation_is_not_a_formal_request_limit_failure(self):
        changed = deepcopy(self.record)
        row = changed["runs"]["load_end"][0]["output"]["requests"][0]
        row["first_output_at"] += .5
        row["end_at"] += .5
        for event in row["output_events"]:
            event["at"] += .5
        self.assertIs(self.recalculate(changed, "ttft")["ttft"], True)
        timing = changed["runs"]["service_values"][0]["output"]["timing"]["ttft"]
        self.assertEqual(timing["baseline_request_maximum"], .125)
        self.assertEqual(timing["maximum"], .125)
