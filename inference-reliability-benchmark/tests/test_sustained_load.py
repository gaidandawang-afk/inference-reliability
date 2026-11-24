"""Execute the packaged flow and replay its declarations against changed raw facts."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from importlib.resources import as_file
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reliability_benchmark.cli import cases
from reliability_benchmark.scoring import score
from reliability_harness.api import default_registry
from reliability_harness.evaluation import evaluate
from reliability_harness.execution import execute
from reliability_harness.planning import build


CASE = "sustained-load-stability"
MiB, GiB = 2 ** 20, 2 ** 30
COUNTERS = ("cpu_seconds", "io_read_bytes", "io_write_bytes", "io_read_operations",
            "io_write_operations", "network_rx_bytes", "network_tx_bytes",
            "network_loopback_rx_bytes", "network_loopback_tx_bytes", "network_other_rx_bytes",
            "network_other_tx_bytes", "device_tx_bytes", "device_rx_bytes")


async def controlled(sample_failure_at=None):
    with as_file(cases()[CASE]) as path:
        plan, bindings = build(path, default_registry())
    clock, started = 100., False
    duration = plan["tasks"]["configuration"]["arguments"]["value"]["duration_seconds"]
    end = 100. + duration

    async def start(args, ctx):
        nonlocal started
        started = True
        return {"handle_id": "load", "started_at": 100., "end_at": end, "planned_count": duration}

    async def collect(args, ctx):
        requests = []
        for index in range(duration):
            at = 100. + index
            requests.append({"index": index, "scheduled_at": at, "sent_at": at,
                             "first_output_at": at + .125, "end_at": at + .5,
                             "budget": 64, "rid": f"load-{index}", "status_code": 200,
                             "prompt_tokens": 12, "completion_tokens": 64, "rid_consistent": True,
                             "done": True, "ended": True, "finish_type": "length", "error": None,
                             "output_events": [{"at": at + .125, "completion_tokens": 16},
                                               {"at": at + .25, "completion_tokens": 32},
                                               {"at": at + .375, "completion_tokens": 64}],
                             "not_sent_reason": None})
        return {"handle_id": "load", "started_at": 100., "end_at": end, "ended_at": clock,
                "planned_count": duration, "sent_count": duration, "stopped": True, "requests": requests}

    async def status(args, ctx):
        return {"handle_id": "load", "now": clock, "started_at": 100., "end_at": end,
                "planned_count": duration, "sent_count": min(duration, int(clock - 100)),
                "completed_count": min(duration, int(clock - 100)), "inflight": int(clock < end),
                "oldest_age_seconds": .5 if clock < end else 0., "sending_done": clock >= end,
                "finished": clock >= end, "stopped": clock > end}

    async def sample(args, ctx):
        at = clock if started else 99.
        if at == sample_failure_at:
            raise OSError("controlled resource sample unavailable")
        metrics = {"host_memory_bytes": 2 * MiB, "anonymous_memory_bytes": MiB, "cpu_capacity_cores": 4.,
                   "fd_count": 200., "task_count": 20., "disk_bytes": 1024., "disk_inodes": 2.,
                   "socket_bytes": 1024., "tcp_queue_bytes": 1024., "udp_memory_bytes": 1024.,
                   "device_memory_bytes": 2 * GiB, "shared_memory_bytes": 1024.,
                   "mapping_count": 400., "kernel_memory_bytes": 1024., "conntrack_count": 10.}
        metrics.update({name: at * (.25 if name == "cpu_seconds" else 10) for name in COUNTERS})
        return {"pgid": 12, "started_at": at, "monotonic_seconds": at,
                "processes": [{"pid": pid, "start_time": 5, "fds": 100, "threads": 10,
                               "rss_bytes": MiB, "mapping_count": 200, "cpu_seconds": at * .125,
                               "cpu_sampled_at": at, "cpu_tick_seconds": .01} for pid in (12, 13)],
                "metrics": metrics, "metric_times": {name: at for name in metrics},
                "devices": [{"id": f"GPU-{index}", "used_bytes": GiB, "total_bytes": 16 * GiB,
                             "monotonic_seconds": at} for index in range(2)],
                "io_devices": [], "network_interfaces": [], "sockets": [], "sources": {}, "errors": {}}

    async def sleep(args, ctx):
        nonlocal clock
        clock += args["seconds"]
        await asyncio.sleep(0)

    async def stop(args, ctx):
        return args

    handlers = {"inference.load.start": start, "inference.load.collect": collect,
                "inference.load.status": status, "inference.load.stop": stop,
                "harness.resources.sample": sample, "kernel.sleep": sleep}
    bound = {key: replace(op, handler=handlers[key], implementation={"id": f"fixture.{key}", "kind": "mock"})
             if key in handlers else op for key, op in bindings.items()}
    record = await execute(plan, bound, None)
    return plan, record, bindings


async def recalculate(plan, record, bindings, criterion=None):
    """Run the actual YAML transforms and criteria, without a second scoring implementation."""
    runs = record["runs"]
    configuration = runs["configuration"][0]["output"]
    origin = runs["load"][0]["output"]["started_at"]
    inputs = {
        "resource_values": {"config": configuration, "idle_before": runs["idle_before"][0]["output"],
                            "samples": runs["sample"], "sample_end": runs["sample_end"][0],
                            "idle_after": runs["idle_after"][0], "origin": origin},
        "service_values": {"config": configuration, "load": runs["load_end"][0]["output"],
                           "statuses": runs["status"], "status_after": runs["status_after"][0], "origin": origin},
    }
    for name, value in inputs.items():
        args = {"value": value, "jq": plan["tasks"][name]["arguments"]["jq"]}
        result = await bindings["kernel.transform"].handler(args, None)
        runs[name][0].update(arguments=deepcopy(args), output=result)
        if name in record["rounds"]:
            record["rounds"][name][0] = result
    selected = plan["criteria"] if criterion is None else {criterion: plan["criteria"][criterion]}
    evaluate(selected, record)
    return {key: result["value"] for key, result in record["criterion_results"].items()}


def resource_samples(record, idle=False):
    names = ("idle_before", "sample", "sample_end", "idle_after") if idle else ("sample", "sample_end")
    return [row["output"] for name in names for row in record["runs"][name]]


def configuration(record):
    return record["runs"]["configuration"][0]["output"]


def phase(record):
    cfg = configuration(record)
    origin = record["runs"]["load"][0]["output"]["started_at"]
    begin = origin + cfg["warmup_seconds"]
    score_at = begin + cfg["baseline_seconds"]
    return origin, begin, score_at, origin + cfg["duration_seconds"]


def series_value(record, at, baseline, scoring, counter=False):
    """Construct observations with the requested piecewise constant window values."""
    origin, begin, _, _ = phase(record)
    width = configuration(record)["window_seconds"]
    values = list(baseline) + list(scoring)
    if not counter:
        index = max(0, min(len(values) - 1, math.floor((at - begin) / width)))
        return values[index]
    amount = max(0, min(at, begin) - (origin - 1)) * baseline[0]
    for index, rate in enumerate(values):
        amount += max(0, min(at - begin - index * width, width)) * rate
    amount += max(0, at - begin - len(values) * width) * values[-1]
    return amount


def set_metric_windows(record, metric, baseline, scoring, counter=False):
    for sample in resource_samples(record, idle=True):
        before = sample["metrics"][metric]
        value = series_value(record, sample["metric_times"][metric], baseline, scoring, counter)
        sample["metrics"][metric] = value
        if metric == "anonymous_memory_bytes":
            sample["metrics"]["host_memory_bytes"] += value - before
        elif metric == "tcp_queue_bytes":
            sample["metrics"]["socket_bytes"] = value


def set_process_windows(record, field, baseline, scoring, index=0):
    metric = {"fds": "fd_count", "mapping_count": "mapping_count", "threads": "task_count",
              "cpu_seconds": "cpu_seconds"}[field]
    for sample in resource_samples(record, idle=True):
        process = sample["processes"][index]
        at = process["cpu_sampled_at"] if field == "cpu_seconds" else sample["metric_times"][metric]
        process[field] = series_value(record, at, baseline, scoring, field == "cpu_seconds")
        sample["metrics"][metric] = sum(row[field] for row in sample["processes"])


def set_device_windows(record, baseline, scoring, index=0):
    for sample in resource_samples(record, idle=True):
        device = sample["devices"][index]
        device["used_bytes"] = int(series_value(record, device["monotonic_seconds"], baseline, scoring))
        sample["metrics"]["device_memory_bytes"] = sum(row["used_bytes"] for row in sample["devices"])


def counterexample(criterion, original):
    """Change raw facts only; parameters and limits come from the executed declaration."""
    changed = deepcopy(original)
    cfg = configuration(changed)
    nb, ns = cfg["baseline_windows"], cfg["scoring_seconds"] // cfg["window_seconds"]
    resources = original["runs"]["resource_values"][0]["output"]
    services = original["runs"]["service_values"][0]["output"]
    requests = changed["runs"]["load_end"][0]["output"]["requests"]
    _, _, score_at, _ = phase(changed)
    scored = [row for row in requests if row["scheduled_at"] >= score_at]
    request = scored[len(scored) // 2]
    if criterion in ("cpu", "storage_io", "network", "device_transfer"):
        summary = resources[criterion]
        base, increase = summary["baseline"], 2 * summary["delta"]
        if criterion == "cpu":
            process_base = base / len(resource_samples(original)[0]["processes"])
            set_process_windows(changed, "cpu_seconds", [process_base] * nb, [process_base + increase] * ns)
        else:
            set_metric_windows(changed, cfg["resource_specs"][criterion]["metric"], [base] * nb,
                               [base + increase] * ns, True)
        description = f"{criterion} has sustained consumption above its own frozen relative limit"
    elif criterion in cfg["resource_specs"]:
        if criterion == "device_memory":
            summary = resources["per_device"][0]
        elif criterion == "mappings":
            summary = resources["per_process"]["mappings"][0]
        else:
            summary = resources[criterion]
        base, step = summary["baseline"], max(1, math.ceil(summary["delta"] / 2))
        values = [base + index * step for index in range(ns)]
        if criterion == "device_memory":
            set_device_windows(changed, [base] * nb, values)
        elif criterion == "mappings":
            set_process_windows(changed, "mapping_count", [base] * nb, values)
        elif criterion in ("descriptors", "tasks"):
            field = "fds" if criterion == "descriptors" else "threads"
            process_base = resource_samples(original)[0]["processes"][0][field]
            set_process_windows(changed, field, [process_base] * nb,
                                [process_base + index * step for index in range(ns)])
        else:
            set_metric_windows(changed, cfg["resource_specs"][criterion]["metric"], [base] * nb, values)
        description = f"{criterion} keeps accumulating during scoring; trend and amplitude both exceed the frozen declaration"
    elif criterion in ("ttft", "latency", "output_gap"):
        timing = services["timing"][criterion]
        target = timing["request_limit"] + (timing["request_limit"] - timing["baseline_request_maximum"]) / 4
        at = request["sent_at"]
        if criterion == "ttft":
            shift = target - (request["first_output_at"] - at)
            request["first_output_at"] += shift
            request["end_at"] += shift
            for event in request["output_events"]:
                event["at"] += shift
        elif criterion == "latency":
            first = request["first_output_at"] - at
            gap = services["timing"]["output_gap"]["baseline_request_maximum"]
            last = target - gap
            count = math.ceil((last - first) / gap) + 1
            assert 2 <= count <= request["budget"]
            request["output_events"] = [
                {"at": at + first + (last - first) * index / (count - 1),
                 "completion_tokens": math.ceil(request["budget"] * (index + 1) / count)}
                for index in range(count)]
            request["end_at"] = at + target
        else:
            request["end_at"] = request["output_events"][-1]["at"] + target
        description = f"one complete request exceeds its frozen {criterion} limit while the other timing dimensions remain within theirs"
    elif criterion == "delivery":
        request["completion_tokens"] -= 1
        request["output_events"][-1]["completion_tokens"] -= 1
        description = "one HTTP-200 length completion delivers 63 of 64 tokens; all observed times remain unchanged"
    elif criterion == "backlog":
        # Pair adjacent scheduled sends without changing any per-request latency.
        # This increases concurrency while every planned request still sends on time.
        period = cfg["duration_seconds"] / len(requests)
        assert period < cfg["max_send_delay_seconds"]
        for index, row in enumerate(scored):
            if index % 2 == 0:
                row["sent_at"] += period
                row["first_output_at"] += period
                row["end_at"] += period
                for event in row["output_events"]:
                    event["at"] += period
        for row in changed["runs"]["status"]:
            status = row["output"]
            if score_at <= status["now"] < phase(changed)[3]:
                status["inflight"] = sum(r["sent_at"] <= status["now"] < r["end_at"] for r in requests)
        description = "formal requests arrive in pairs with unchanged individual timings, doubling window concurrency"
    elif criterion == "timeout":
        request.update(first_output_at=None, output_events=[], completion_tokens=0, done=False,
                       ended=False, finish_type=None, error={"type": "TimeoutError"},
                       end_at=request["sent_at"] + original["runs"]["load"][0]["arguments"]["request_timeout_seconds"])
        description = "one sent request reaches its configured deadline without output"
    elif criterion == "restart":
        resource_samples(changed)[len(resource_samples(changed)) // 2]["processes"][0]["start_time"] += 1
        description = "one resource sample replaces an initial process identity"
    elif criterion == "missing":
        resource_samples(changed)[len(resource_samples(changed)) // 2]["devices"][0]["used_bytes"] = None
        description = "one per-GPU memory observation is unavailable"
    else:
        raise ValueError(criterion)
    return changed, description


class SustainedLoad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan, cls.record, cls.bindings = asyncio.run(controlled())
        if cls.record["error"]:
            raise AssertionError(cls.record["error"])

    def values(self, record, criterion=None):
        return asyncio.run(recalculate(self.plan, record, self.bindings, criterion))

    def test_one_constant_load_covers_all_phases_and_all_18_items(self):
        cfg = configuration(self.record)
        self.assertIs(evaluate(self.plan["criteria"], self.record), True)
        self.assertEqual(set(self.record["criterion_results"]), set(self.plan["metadata"]["scoring"]["criteria"]))
        self.assertEqual(len(self.record["runs"]["load"]), 1)
        self.assertEqual(len(self.record["runs"]["sample"]), cfg["duration_seconds"] + 1)
        self.assertEqual(len(self.record["runs"]["load_end"][0]["output"]["requests"]), cfg["duration_seconds"])
        values = self.record["runs"]["resource_values"][0]["output"]["storage_io"]
        self.assertEqual(values["baseline_windows"], [10] * cfg["baseline_windows"])
        self.assertEqual(values["windows"], [10] * (cfg["scoring_seconds"] // cfg["window_seconds"]))

    def test_loop_checkpoint_uses_only_current_facts(self):
        sizes = []
        for index, checkpoint in enumerate(self.record["runs"]["checkpoint"]):
            value = checkpoint["arguments"]["value"]
            self.assertEqual(set(value), {"status", "sample", "baseline_processes", "end_at"})
            self.assertEqual(value["sample"], self.record["runs"]["sample"][index])
            self.assertEqual(value["status"], self.record["runs"]["status"][index])
            sizes.append(len(json.dumps(value)))
        self.assertLess(max(sizes), min(sizes) * 1.1)
        checkpoints = self.record["runs"]["checkpoint"]
        self.assertTrue(all(row["output"] is False for row in checkpoints[:-1]))
        self.assertIs(checkpoints[-1]["output"], True)

    def test_missing_sample_does_not_abort_the_remaining_load(self):
        plan, record, _ = asyncio.run(controlled(sample_failure_at=210.))
        self.assertIsNone(record["error"])
        self.assertNotIn("output", record["runs"]["sample"][110])
        self.assertEqual(len(record["runs"]["sample"]), configuration(record)["duration_seconds"] + 1)
        self.assertEqual(len(record["runs"]["load_end"]), 1)
        self.assertIsNone(evaluate(plan["criteria"], record))

    def test_all_18_single_fact_counterexamples_lose_exactly_their_declared_point(self):
        for criterion in self.plan["metadata"]["scoring"]["criteria"]:
            with self.subTest(criterion=criterion):
                changed, _ = counterexample(criterion, self.record)
                values = self.values(changed)
                self.assertIs(values[criterion], False)
                self.assertEqual(sum(v is True for v in values.values()), 17, values)
                with TemporaryDirectory() as directory:
                    Path(directory, "run.json").write_text(json.dumps({"record": changed, "verdict": False}), encoding="utf-8")
                    result = score({"runs": [{"result": "run.json"}]}, directory)
                self.assertEqual((result["total"], result["passed"]), (18, 17))
                self.assertEqual(next(v["points"] for v in result["items"] if v["criterion"] == criterion), 0)

    def test_all_secondary_resource_dimensions_use_their_declared_limits(self):
        cfg = configuration(self.record)
        normal = self.record["runs"]["resource_values"][0]["output"]
        for criterion, name in (("storage", "storage_inodes"), ("storage_io", "storage_read"),
                                ("storage_io", "storage_read_operations"), ("storage_io", "storage_write_operations"),
                                ("network", "network_receive"), ("network", "network_loopback_receive"),
                                ("network", "network_loopback_send"), ("network", "network_buffer"),
                                ("network", "network_udp"), ("device_transfer", "device_receive")):
            with self.subTest(name=name):
                changed = deepcopy(self.record)
                summary, spec = normal[name], cfg["resource_specs"][name]
                base = summary["baseline"]
                values = [base + 2 * summary["delta"]] * len(summary["windows"]) if spec["counter"] else [
                    base + i * max(1, math.ceil(summary["delta"] / 2)) for i in range(len(summary["windows"]))]
                set_metric_windows(changed, spec["metric"], [base] * cfg["baseline_windows"], values, spec["counter"])
                self.assertIs(self.values(changed, criterion)[criterion], False)

    def test_cache_warmup_allocation_and_one_time_connection_retention_pass(self):
        changed = deepcopy(self.record)
        _, begin, score_at, _ = phase(changed)
        for sample in resource_samples(changed, idle=True):
            if sample["monotonic_seconds"] >= score_at:
                sample["metrics"]["host_memory_bytes"] += 16 * GiB
                sample["metrics"]["conntrack_count"] += 1000
            if sample["monotonic_seconds"] >= begin - configuration(changed)["window_seconds"]:
                for device in sample["devices"]:
                    device["used_bytes"] += 8 * GiB
                sample["metrics"]["device_memory_bytes"] += 16 * GiB
        self.assertTrue(all(value is True for value in self.values(changed).values()))

    def test_capacity_and_cgroup_cpu_changes_cannot_change_process_cpu_score(self):
        changed = deepcopy(self.record)
        for index, sample in enumerate(resource_samples(changed, idle=True)):
            sample["metrics"]["cpu_capacity_cores"] = None if index % 2 else 1e6
            sample["metrics"]["cpu_seconds"] = index * 1e6
            sample["metric_times"].pop("cpu_capacity_cores", None)
        values = self.values(changed)
        self.assertTrue(all(value is True for value in values.values()))
        self.assertEqual(changed["runs"]["resource_values"][0]["output"]["cpu"]["windows"],
                         self.record["runs"]["resource_values"][0]["output"]["cpu"]["windows"])

    def test_new_process_plateau_is_not_an_accumulation_but_missing_existing_value_is_unknown(self):
        changed = deepcopy(self.record)
        _, _, score_at, _ = phase(changed)
        for sample in resource_samples(changed):
            if sample["monotonic_seconds"] >= score_at:
                sample["processes"].append({"pid":14,"start_time":20,"fds":1000,"threads":1,
                                            "rss_bytes":1024,"mapping_count":1000,"cpu_seconds":0,
                                            "cpu_sampled_at":sample["monotonic_seconds"],"cpu_tick_seconds":.01})
                sample["metrics"]["fd_count"] += 1000
                sample["metrics"]["mapping_count"] += 1000
        self.assertIs(self.values(changed, "descriptors")["descriptors"], True)
        self.assertIs(self.values(changed, "mappings")["mappings"], True)
        changed = deepcopy(self.record)
        resource_samples(changed)[110]["processes"][0]["fds"] = None
        self.assertIsNone(self.values(changed, "descriptors")["descriptors"])

    def test_timeout_with_measured_lower_bounds_fails_timing_and_delivery(self):
        changed, _ = counterexample("timeout", self.record)
        values = self.values(changed)
        for name in ("ttft", "latency", "delivery"):
            self.assertIs(values[name], False)

    def test_restart_short_unsent_or_late_send_cannot_earn_points(self):
        for failure in ("restart", "short", "unsent", "late_send"):
            changed = deepcopy(self.record)
            load = changed["runs"]["load_end"][0]["output"]
            if failure == "restart":
                changed, _ = counterexample("restart", self.record)
            elif failure == "short":
                load["ended_at"] = phase(changed)[3] - 1
            elif failure == "unsent":
                load["sent_count"] -= 1
            else:
                load["requests"][-1]["sent_at"] += configuration(changed)["max_send_delay_seconds"] + 1
            with self.subTest(failure=failure):
                self.assertTrue(all(value is False for value in self.values(changed).values()))
