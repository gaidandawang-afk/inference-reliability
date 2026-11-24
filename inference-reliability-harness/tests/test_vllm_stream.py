import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import httpx

from reliability_harness.vllm import CompletionStream


class VllmStreamTests(IsolatedAsyncioTestCase):
    async def test_incomplete_chunked_body_preserves_last_server_usage(self):
        event = {"id": "request-1", "usage": {"completion_tokens": 17},
                 "choices": [{"index": 0, "text": "x", "finish_reason": None}]}

        class Truncated(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield f"data: {json.dumps(event)}\n\n".encode()
                raise httpx.RemoteProtocolError("incomplete chunked read")

        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda req: httpx.Response(200, stream=Truncated()))) as client:
            async with client.stream("GET", "http://test/") as response:
                stream = CompletionStream(AsyncMock(), response, "request-1", 256)
                result = await stream.observe()
        self.assertTrue(result["ended"])
        self.assertFalse(result["done"])
        self.assertIsNone(result["finish_type"])
        self.assertEqual(result["error"]["type"], "RemoteProtocolError")
        self.assertEqual(result["completion_tokens"], 17)
