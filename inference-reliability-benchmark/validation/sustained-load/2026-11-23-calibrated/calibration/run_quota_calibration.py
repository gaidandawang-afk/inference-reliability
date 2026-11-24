"""Collect fixed-input calibration phases through the installed Harness API.

This is an observation experiment, not a scored benchmark. A phase may request
a temporary CPU quota on the dedicated vLLM container; the original is restored
in finally. Source revisions and production cases are unchanged.
"""
import argparse
from contextlib import nullcontext
import hashlib
from importlib import metadata, resources
import json
import math
from pathlib import Path
import statistics
import time

import yaml

from host_cpu_observer import HostObserver
from quota_guard import QuotaGuard
from reliability_harness import Harness
from reliability_harness.api import default_registry
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators
from reliability_harness.planning import build


DEFAULT_PHASES = [
    {"name": "fixed-low", "duration_seconds": 600, "requests_per_second": 1,
     "max_new_tokens": 64, "concurrency": 16, "request_timeout_seconds": 30},
    *[{"name": "sampler-" + state, "duration_seconds": 60, "requests_per_second": 1,
       "max_new_tokens": 64, "concurrency": 16, "request_timeout_seconds": 30,
       "sample_resources": state == "on"} for state in ("off", "on")],
    *[{"name": f"saturation-{rate}", "duration_seconds": 60,
       "requests_per_second": rate, "max_new_tokens": 512,
       "concurrency": 64, "request_timeout_seconds": 120} for rate in (2, 4, 8)],
]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def deployment_for(engine, resource_dir):
    relative = "sglang/airr20/native-tp2.yaml" if engine == "sglang" else "vllm/airr20/pp2.yaml"
    source = resources.files("reliability_harness").joinpath("templates/" + relative)
    template = yaml.safe_load(source.read_text(encoding="utf-8"))
    devices = ["4", "5"] if engine == "sglang" else ["6", "7"]
    template["launch"]["env"].update(CUDA_VISIBLE_DEVICES=",".join(devices), TMPDIR=resource_dir)
    if engine == "vllm":
        template["launch"]["container"] = "reliability-vllm-load-20261122"
        template["launch"]["endpoint"] = "http://{container_ip}:6357"
        argv = template["launch"]["argv"]
        argv[argv.index("--max-model-len") + 1] = "4096"
        argv.extend(["--max-num-seqs", "8", "--num-gpu-blocks-override", "360"])
    return template, devices


def phase_case(phase, resource_args):
    interval = phase.get("sample_seconds", 1)
    duration = phase["duration_seconds"]
    timeout = phase["request_timeout_seconds"]
    args = {name: phase[name] for name in (
        "duration_seconds", "requests_per_second", "max_new_tokens", "concurrency",
        "request_timeout_seconds")}
    args.update(source=phase.get("source", "small_text"), pattern="constant_rate")
    handle = {"handle_id": {"ref": "/current/load/output/handle_id"}}
    tasks = {
        "load": {"operation_id": "inference.load.start", "arguments": args, "timeout": 30},
        "sample": {"operation_id": "harness.resources.sample", "arguments": resource_args, "timeout": 120},
        "pressure": {"operation_id": "inference.metrics", "arguments": {}, "timeout": 30},
        "status": {"operation_id": "inference.load.status", "arguments": handle, "timeout": 30},
        "spacing": {"operation_id": "kernel.sleep", "arguments": {"seconds": interval}, "timeout": 30},
        "load_end": {"operation_id": "inference.load.collect", "arguments": handle,
                     "timeout": duration + timeout + 60},
        "settle": {"operation_id": "kernel.sleep", "arguments": {"seconds": phase.get("settle_seconds", 5)},
                   "timeout": phase.get("settle_seconds", 5) + 30},
        "drain_spacing": {"operation_id": "kernel.sleep", "arguments": {"seconds": 1}, "timeout": 30},
        "drain": {"operation_id": "inference.metrics", "arguments": {}, "timeout": 30},
    }
    sample_resources = phase.get("sample_resources", True)
    sample_steps = ["sample"] if sample_resources else []
    if not sample_resources:
        del tasks["sample"]
    flow = [*sample_steps, "load", {"repeat": {
        "until": {"ref": "/current/status/output/finished"},
        "max": math.ceil((duration + timeout + 60) / interval) + 5,
        "do": [*sample_steps, "pressure", "spacing", "status"],
    }}, "load_end", {"repeat": {
        "until": {"jq": ".current.drain.output as $m | ($m.running|length)>0 and ($m.waiting|length)>0 "
                  "and all($m.running[];.value==0) and all($m.waiting[];.value==0)"},
        "max": 120, "do": ["drain_spacing", "drain"],
    }}, "settle", *sample_steps]
    return {"schema_version": 1, "id": "calibration-" + phase["name"],
            "metadata": {"experiment": "fixed-input-observation", "phase": phase},
            "engine_policy": "require_ready", "tasks": tasks, "flow": flow,
            "criteria": {"observations_collected": {"jq":
                ".runs.load_end[0].output != null and .runs.drain[0].output != null"}}}


def summary(result):
    runs = result["record"]["runs"]
    finished = runs.get("load_end", [])
    if not finished or "output" not in finished[0]:
        return {"error": result["record"]["error"], "verdict": result["verdict"]}
    load = finished[0]["output"]
    rows = load["requests"]
    sent = [r for r in rows if r["sent_at"] is not None]
    complete = [r for r in sent if r["status_code"] == 200 and r["done"] and r["ended"]
                and r["error"] is None and r["completion_tokens"] == r["budget"]]
    latencies = [r["end_at"] - r["sent_at"] for r in sent if r["end_at"] is not None]
    metrics = [r["output"] for r in runs.get("pressure", []) if "output" in r]
    active_seconds = load["ended_at"] - load["started_at"]
    steady = [r for r in complete if load["started_at"] + 10 <= r["end_at"] <= load["end_at"]]
    return {"planned": load["planned_count"], "sent": load["sent_count"], "complete": len(complete),
            "started_at": load["started_at"], "end_at": load["end_at"], "ended_at": load["ended_at"],
            "unsent": sum(r["sent_at"] is None for r in rows),
            "elapsed_seconds": active_seconds,
            "completion_tokens_per_second_including_drain": sum(r["completion_tokens"] for r in sent) / active_seconds,
            "completion_tokens_per_second_last_send_interval": sum(r["completion_tokens"] for r in steady) /
                max(1, load["end_at"] - load["started_at"] - 10),
            "latency_median_seconds": statistics.median(latencies) if latencies else None,
            "latency_max_seconds": max(latencies, default=None),
            "max_running": max((x["value"] for r in metrics for x in r["running"]), default=None),
            "max_waiting": max((x["value"] for r in metrics for x in r["waiting"]), default=None),
            "resource_samples": len(runs.get("sample", [])), "engine_samples": len(metrics),
            "final_engine_gauges": runs["drain"][-1].get("output"),
            "record_error": result["record"]["error"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("sglang", "vllm"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--resource-dir", default="/tmp/reliability-load-20261123",
                        help="Pre-existing service-owned directory in the container")
    parser.add_argument("--phases", type=Path, help="JSON array replacing the fixed default phases")
    parser.add_argument("--prepare-only", action="store_true", help="Write and validate inputs without launching a service")
    parser.add_argument("--ready-wait-seconds", type=float, default=5,
                        help="Allow external host observer to attach after ready.json is written")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    inputs = out / "inputs"
    inputs.mkdir()
    phases = json.loads(args.phases.read_text(encoding="utf-8")) if args.phases else DEFAULT_PHASES
    assert phases and len({p["name"] for p in phases}) == len(phases)
    quota_requested = any("cpu_quota_cores" in phase for phase in phases)
    if quota_requested and args.engine != "vllm":
        raise ValueError("CPU quota phases require the dedicated vLLM deployment")
    template, devices = deployment_for(args.engine, args.resource_dir)
    deployment = out / "deployment.yaml"
    deployment.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
    registry = default_registry(operation_adapter=args.engine)
    write_json(out / "operations.json", registry.definitions())
    paths = []
    resource_args = {"paths": [args.resource_dir], "gpu_ids": devices,
                     "exclusive_cgroup": True, "exclusive_netns": True}
    for index, phase in enumerate(phases):
        case = phase_case(phase, resource_args)
        path = inputs / f"{index + 1:02d}-{phase['name']}.yaml"
        path.write_text(yaml.safe_dump(case, sort_keys=False), encoding="utf-8")
        build(path, registry)
        paths.append(path)
    manifest = {"engine": args.engine, "packages": {name: metadata.version(name) for name in (
        "inference-reliability-harness", "inference-reliability-benchmark")},
        "template_sha256": hashlib.sha256(deployment.read_bytes()).hexdigest(),
        "phases": [{**phase, "resource_arguments": resource_args,
                    "sample_resources": phase.get("sample_resources", True)} for phase in phases],
        "inputs": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths},
        "purpose": "calibration; no benchmark scores"}
    write_json(out / "manifest.json", manifest)
    if args.prepare_only:
        print(json.dumps({"prepared": str(out), "cases": len(paths)}), flush=True)
        return
    session = {"runs": [], "deployment": manifest["template_sha256"]}
    harness = None
    quotas = None
    try:
        if quota_requested:
            quotas = QuotaGuard(template["launch"]["container"], out / "quota-control.json")
        print(json.dumps({"stage": "starting", "engine": args.engine}), flush=True)
        harness = Harness.start(deployment)
        target = harness.environment.target
        write_json(out / "ready.json", {"monotonic_seconds": time.monotonic(), "endpoint": target.endpoint,
                   "container": target.container, "pgid": target.pgid})
        print(json.dumps({"stage": "ready", "pgid": target.pgid}), flush=True)
        time.sleep(args.ready_wait_seconds)
        for index, (path, phase) in enumerate(zip(paths, phases)):
            print(json.dumps({"stage": "phase_start", "phase": phase, "monotonic_seconds": time.monotonic()}), flush=True)
            quota_context = (quotas.phase(phase["name"], phase["cpu_quota_cores"])
                             if "cpu_quota_cores" in phase else nullcontext())
            with quota_context:
                observer = HostObserver(target.container, target.pgid).start()
                try:
                    result = harness.run(path)
                finally:
                    write_json(out / f"{index + 1:02d}-{phase['name']}-host.json", observer.stop())
            name = f"{index + 1:02d}-{phase['name']}.json"
            write_json(out / name, result)
            validators()["result"].validate(result)
            assert replay(result) == result
            report = summary(result)
            report.update(load_arguments=phase_case(phase, resource_args)["tasks"]["load"]["arguments"],
                          resource_arguments=resource_args, sample_resources=phase.get("sample_resources", True))
            session["runs"].append({"phase": phase["name"], "result": name, "summary": report, "replay_equal": True})
            write_json(out / "progress.json", session)
            print(json.dumps({"stage": "phase_done", "phase": phase["name"], **report}), flush=True)
            if result["record"]["error"] is not None:
                raise RuntimeError(result["record"]["error"])
    except BaseException as exc:
        session["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        try:
            if quotas is not None:
                session["quota_restore"] = quotas.restore()
        finally:
            if harness is not None:
                try:
                    harness.close()
                    session["release"] = harness.release_result
                finally:
                    session["environment"] = harness.environment.observations
                    write_json(out / "session.json", session)
            else:
                write_json(out / "session.json", session)
    assert session["release"]["remaining"] == 0
    print(json.dumps({"stage": "released", "release": session["release"]}), flush=True)


if __name__ == "__main__":
    main()
