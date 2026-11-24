"""Engine operation contracts shared by all deployment adapters."""

from .operations import object_schema


def declare(registry):
    from . import load
    load.declare(registry)
    count = {"type": "integer", "minimum": 0}
    positive = {"type": "integer", "minimum": 1}
    string = {"type": "string"}
    identifier = {"type": "string", "minLength": 1}
    nullable_text = {"type": ["string", "null"]}
    nullable_count = {"type": ["integer", "null"], "minimum": 0}
    token_ids = {"type": ["array", "null"], "items": count}
    boolean = {"type": "boolean"}
    seconds = {"type": "number", "exclusiveMinimum": 0}
    states = {"type": "object", "additionalProperties": string}
    http_result = {"status_code": count, "body": {}}
    rank_state = {"id": count, "status": string}
    process = {"pid": count, "pgid": count, "dp_rank": nullable_count, "title": string}

    def operation(name, inputs, outputs, completion, required=None):
        registry.declare(name, object_schema(inputs, required), object_schema(outputs), completion)

    gauges = {"type": "array", "items": object_schema({"labels": string, "value": {"type": "number", "minimum": 0}})}
    operation("inference.metrics", {},
              {"monotonic_seconds": {"type": "number", "minimum": 0},
               "running": gauges, "waiting": gauges, "kv_used_ratio": gauges},
              "Read one public /metrics snapshot. Preserve each running/waiting/KV utilization series "
              "and its raw labels without summing ranks. Missing series are empty arrays, not zero. "
              "KV utilization is the engine-reported pool ratio, not physical GPU memory usage.")

    operation("ft.status", {"dp_rank": count}, rank_state,
              "Read the topology once and return the entry for the requested DP rank.")
    operation("ft.wait_status", {"dp_rank": count, "until_status": string, "wait_seconds": seconds},
              rank_state, "Poll one DP rank until the requested state or deadline and return its last state.")
    operation("ft.wait_topology", {"states": states, "request_id": identifier, "wait_seconds": seconds},
              {"states": states, "last_ft_request_id": nullable_text, "ft_error": {},
               "error_kind": {"enum": ["no_failed_rank", None]},
               "body": {"type": "object"}, "matched": boolean},
              "Match the whole topology and optional control request ID. Return the last observation; "
              "a correlated control error or unmet deadline yields matched=false. no_failed_rank denotes "
              "a removal rejected because there was no outstanding rank failure.", ["states", "wait_seconds"])
    operation("rank.schedulers", {}, {"count": count, "rows": {"type": "array", "items": object_schema(process)}},
              "List live scheduler processes scoped to the target, ordered by DP rank then PID; unknown ranks last.")
    operation("rank.kill", {"dp_rank": count}, {**process, "signal": {"const": "SIGKILL"}},
              "Resolve the specified DP rank to one live scheduler in this target and send SIGKILL.")
    operation("rank.kill_group", {"dp_rank": count},
              {"dp_rank": count, "signal": {"const": "SIGKILL"},
               "rows": {"type": "array", "minItems": 1, "items": object_schema(process)},
               "signalled_pids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": positive}},
              "Resolve all live scheduler workers of one DP rank in this target. Return the selected rows in "
              "PID order and the PIDs actually signalled; at least one delivery is required.")
    operation("ft.submit_scale_down",
              {"removed_dp_ranks": {"type": "array", "minItems": 1, "uniqueItems": True, "items": count}},
              {**http_result, "request_id": identifier, "acknowledged_request_id": nullable_text},
              "Submit one scale-down. Record the sent request ID and the ID actually returned by the service.")
    operation("inference.generate", {"dp_rank": count, "text": string, "max_new_tokens": count,
                                     "temperature": {"type": "number", "minimum": 0}},
              {**http_result, "dp_rank": nullable_count, "completion_tokens": nullable_count,
               "output_ids": token_ids, "error_reason": nullable_text,
               "error_kind": {"enum": ["paused", "inactive_rank", None]}, "error_dp_rank": nullable_count},
              "Return the routed generation response, reporting rank, token IDs and rejection details "
              "from the reply. Unreported values are null.")

    stream = {"rid": identifier, "rid_consistent": boolean, "completion_tokens": count,
              "events": count, "nonempty_text": boolean, "done": boolean, "ended": boolean,
              "finish_type": nullable_text, "error": {}, "terminal_meta": {"type": ["object", "null"]},
              "dp_rank": nullable_count, "terminal_output_ids": token_ids}
    operation("stream.start", {"text": identifier, "max_new_tokens": positive,
                               "dp_rank": count, "ignore_eos": boolean},
              {"rid": nullable_text, "handle_id": nullable_text, "status_code": count,
               "content_type": string, "error_body": nullable_text},
              "Open a generation stream with a fresh request ID. Retain a handle on HTTP 200 SSE. "
              "A rejected request without a reported ID returns rid=null.",
              ["text", "max_new_tokens"])
    operation("stream.await_tokens", {"handle_id": identifier, "min_tokens": positive}, stream,
              "Read through the token threshold, terminal event, DONE, or EOF.")
    operation("stream.collect", {"handle_id": identifier}, stream,
              "Read through DONE or EOF and close the client connection.")
    operation("stream.close", {"handle_id": identifier}, {"handle_id": identifier},
              "Close the local stream and remove its handle without a control request.")
    operation("stream.abort", {"rid": identifier}, http_result,
              "Request cancellation of the specified request ID and return the control response.")
