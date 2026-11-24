import asyncio
import json
import unittest

from reliability_harness import streaming
from reliability_harness.environment import Target
from reliability_harness.execution import HandleTable, RunContext, _AttemptHandles


class StreamObservations(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.disconnected = asyncio.Event()
        self.handles = HandleTable()

        async def serve(reader, writer):
            try:
                headers = (await reader.readuntil(b"\r\n\r\n")).decode().splitlines()
                length = next(int(h.split(":")[1]) for h in headers if h.lower().startswith("content-length:"))
                body = json.loads(await reader.readexactly(length))
                self.requests.append((headers[0], body))
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
                active = {"meta_info": {"id": body["rid"], "dp_rank": 3, "completion_tokens": 1},
                          "output_ids": [27]}
                writer.write(f"data: {json.dumps(active)}\n\n".encode())
                if body["text"] == "close early":
                    await writer.drain()
                    await reader.read()
                else:
                    terminal = {"meta_info": {"id": body["rid"], "completion_tokens": 2,
                                              "finish_reason": {"type": "length"}}}
                    if body["text"] == "terminal ids":
                        terminal["output_ids"] = [27, 31]
                    writer.write(f"data: {json.dumps(terminal)}\n\ndata: [DONE]\n\n".encode())
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
                self.disconnected.set()

        self.server = await asyncio.start_server(serve, "127.0.0.1", 0)
        target = Target(f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}")
        self.context = RunContext(target, _AttemptHandles(self.handles, None))

    async def asyncTearDown(self):
        await self.handles.close_all()
        self.server.close()
        await self.server.wait_closed()

    async def test_close_disconnects_the_original_request_without_collect_or_abort(self):
        started = await streaming.start({"text": "close early", "dp_rank": 0, "max_new_tokens": 4,
                                         "ignore_eos": False}, self.context)
        handle = {"handle_id": started["handle_id"]}
        first = await streaming.await_tokens({**handle, "min_tokens": 1}, self.context)
        self.assertEqual(first["dp_rank"], 3)
        self.assertIsNone(first["terminal_output_ids"])
        self.assertEqual(await streaming.close(handle, self.context), handle)
        await asyncio.wait_for(self.disconnected.wait(), 2)
        with self.assertRaises(KeyError):
            self.context.handles.get(handle["handle_id"])
        self.assertEqual([path for path, _ in self.requests], ["POST /generate HTTP/1.1"])
        self.assertIs(self.requests[0][1]["sampling_params"]["ignore_eos"], False)

    async def test_collect_reports_ids_only_from_the_terminal_event(self):
        for prompt, expected in (("terminal ids", [27, 31]), ("missing ids", None)):
            with self.subTest(prompt=prompt):
                started = await streaming.start({"text": prompt, "max_new_tokens": 2}, self.context)
                end = await streaming.collect({"handle_id": started["handle_id"]}, self.context)
                self.assertIsNone(end["dp_rank"])
                self.assertEqual(end["terminal_output_ids"], expected)
                self.assertIs(self.requests[-1][1]["sampling_params"]["ignore_eos"], True)
