import json
import unittest

import httpx

from inference_guard import Code, ProviderFailure
from inference_guard.http import ChatEndpoint, _retry_after


def envelope(content, *, finish="stop", **extra):
    return {"choices": [{"finish_reason": finish, "message": {"content": content, **extra}}]}


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, handler, **kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as client:
            return await ChatEndpoint(client, "https://provider.example/v1/chat/completions", "fixture", **kwargs)("invoice")

    async def test_json_contract_without_stream_or_tools(self):
        async def handler(request):
            body = json.loads(request.content)
            self.assertEqual(request.method, "POST")
            self.assertEqual(body["messages"], [{"role": "user", "content": "invoice"}])
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertEqual(body["stream"], False)
            self.assertNotIn("tools", body)
            return httpx.Response(200, json=envelope('{}'))

        self.assertEqual(await self.invoke(handler), '{}')

    async def test_statuses_are_classified_without_echoing_body(self):
        for status, code in [(429, Code.RATE_LIMIT), (503, Code.UNAVAILABLE),
                             (403, Code.DENIED), (302, Code.DENIED)]:
            with self.subTest(status=status):
                async def handler(_):
                    return httpx.Response(status, text="PRIVATE_FIXTURE", headers={"Retry-After": "30",
                                           "Location": "https://unexpected.example"})

                with self.assertRaises(ProviderFailure) as caught:
                    await self.invoke(handler)
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("PRIVATE_FIXTURE", str(caught.exception))
                if status == 429:
                    self.assertEqual(caught.exception.retry_after, 30)

    async def test_refusal_partial_tool_and_oversize(self):
        cases = [(envelope(None, refusal="no"), Code.REFUSED),
                 (envelope('{}', finish="content_filter"), Code.REFUSED),
                 (envelope('{}', finish="length"), Code.INVALID),
                 (envelope(None, finish="tool_calls", tool_calls=[{}]), Code.DENIED),
                 (envelope(' ' * 600), Code.INVALID)]
        for data, code in cases:
            async def handler(_):
                return httpx.Response(200, json=data)

            with self.assertRaises(ProviderFailure) as caught:
                await self.invoke(handler, max_response_bytes=256)
            self.assertEqual(caught.exception.code, code)

    async def test_duplicate_envelope_keys_are_not_trusted(self):
        async def handler(_):
            return httpx.Response(200, content=b'{"choices":[],"choices":[]}')

        with self.assertRaises(ProviderFailure) as caught:
            await self.invoke(handler)
        self.assertEqual(caught.exception.code, Code.INVALID)

    def test_retry_after_parsing_is_bounded(self):
        self.assertEqual(_retry_after("999999999999"), 86400)
        self.assertEqual(_retry_after("-1"), 1)
        self.assertEqual(_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 0)
