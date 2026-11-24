"""Assign fault and survivor roles from the scheduler inventory captured by a case."""
from itertools import groupby
from operator import itemgetter

from reliability_harness.operations import object_schema


async def rank_layout(args, ctx):
    rows = args["rows"]
    if any(row["dp_rank"] is None for row in rows):
        raise ValueError("scheduler inventory contains a worker with unknown dp_rank")
    if len({(row["pgid"], row["pid"]) for row in rows}) != len(rows):
        raise ValueError("scheduler inventory contains a duplicate process")
    ordered = sorted(rows, key=itemgetter("dp_rank", "pid"))
    workers = {rank: list(group) for rank, group in groupby(ordered, itemgetter("dp_rank"))}
    ranks = list(workers)
    rounds = []
    for index, victim in enumerate(ranks[1:], start=1):
        removed = ranks[1:index + 1]
        survivors = ranks[:1] + ranks[index + 1:]
        dead = set(removed)
        rounds.append({
            "victim": workers[victim][0], "victim_rows": workers[victim],
            "removed": removed, "survivors": survivors,
            "remaining_rows": [row for rank in survivors for row in workers[rank]],
            "incident": {str(r): "dead" if r in dead else "unhealthy" for r in ranks},
            "recovered": {str(r): "dead" if r in dead else "healthy" for r in ranks},
        })
    return {"ranks": ranks, "rows": ordered, "healthy": {str(r): "healthy" for r in ranks}, "rounds": rounds}


def register(registry):
    number = {"type": "integer", "minimum": 0}
    row = object_schema({"dp_rank": {"type": ["integer", "null"], "minimum": 0},
                         "pid": number, "pgid": number, "title": {"type": "string"}})
    rows = {"type": "array", "items": row}
    ranks = {"type": "array", "items": number}
    states = {"type": "object", "additionalProperties": {"type": "string"}}
    stage = object_schema({"victim": row, "victim_rows": rows, "removed": ranks, "survivors": ranks,
                           "remaining_rows": rows, "incident": states, "recovered": states})
    registry.add("benchmark.rank_layout", object_schema({"rows": rows}),
                 object_schema({"ranks": ranks, "rows": rows, "healthy": states,
                                "rounds": {"type": "array", "items": stage}}),
                 "Order observed logical DP IDs, reserve the first for inference, and describe each "
                 "successive removal and its expected membership using the initial worker identities.",
                 rank_layout)
