import asyncio
import json

import httpx2
import pytest

from doti.core.messages import Image, Message, ProviderState, ToolCall, Usage
from doti.providers import cloud
from doti.providers.base import (
    Completed,
    ErrorKind,
    GenOptions,
    ModelInfo,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCallStarted,
    ToolSpec,
)
from doti.providers.cloud import CLOUD_SERVICES, create_cloud_provider, default_model
from doti.providers.openai import ResponsesProvider

KEY = "sk-gizli-0123456789abcdef"
TOOL = ToolSpec("dosya_oku", "Dosya okur", {"type": "object", "properties": {"yol": {"type": "string"}}})
WIRE_TOOL = {
    "type": "function",
    "name": "dosya_oku",
    "description": "Dosya okur",
    "parameters": TOOL.parameters,
}
REASONING = {
    "id": "rs_1",
    "type": "reasoning",
    "summary": [{"type": "summary_text", "text": "Bakayım."}],
    "encrypted_content": "gAAAA+sifreli/veri==",
}


def message_item(text, **extra):
    content = [{"type": "output_text", "text": text, "annotations": []}]
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": content,
    } | extra


def call_item(call_id, arguments, status="completed"):
    return {
        "id": f"fc_{call_id}",
        "type": "function_call",
        "status": status,
        "call_id": call_id,
        "name": "dosya_oku",
        "arguments": arguments,
    }


def response(status="completed", output=(), usage=True, **extra):
    counts = {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 60},
        "output_tokens": 20,
        "output_tokens_details": {"reasoning_tokens": 5},
        "total_tokens": 120,
    }
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "m",
        "status": status,
        "output": list(output),
        "usage": counts if usage else None,
    } | extra


def sse(*events):
    lines = []
    for number, event in enumerate(events):
        lines.append(f"event: {event['type']}\ndata: {json.dumps(event | {'sequence_number': number})}\n\n")
    return "".join(lines).encode()


def item_events(*items):
    """Öğeler tamamlandıkça gelen "added" ve "done" olayları."""
    events = []
    for index, item in enumerate(items):
        opening = item | ({"arguments": ""} if item["type"] == "function_call" else {})
        events.append({"type": "response.output_item.added", "output_index": index, "item": opening})
        events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    return events


def text_delta(text):
    return {
        "type": "response.output_text.delta",
        "item_id": "msg_1",
        "output_index": 0,
        "content_index": 0,
        "delta": text,
        "logprobs": [],
    }


class Server:
    """İstekleri kaydeder, sıradaki hazır cevabı verir."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.seen = []  # model bilgisi istekleri dahil
        self.info_failures = 0

    def __call__(self, request):
        self.seen.append(request)
        if request.url.path.startswith("/v1/models/"):
            if self.info_failures:
                self.info_failures -= 1
                return error_reply(403)
            return httpx2.Response(
                200,
                json={"id": "m", "object": "model", "created": 1, "owned_by": "x", "context_length": 256000},
            )
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, bytes):
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=reply)
        return reply

    @property
    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def provider(server, provider_id="openai", model="m"):
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    return ResponsesProvider(provider_id, model, KEY, http_client=client)


def error_reply(status, code=None, message="x", kind="invalid_request_error", param=None):
    # x-should-retry: SDK'nın bekleyerek yeniden denemesi testi yavaşlatmasın.
    body = {"error": {"message": message, "type": kind, "param": param, "code": code}}
    return httpx2.Response(status, json=body, headers={"x-should-retry": "false"})


async def collect(target, messages, tools=(), options=None):
    return [event async for event in target.stream(messages, tools, options or GenOptions())]


async def failure(target):
    with pytest.raises(ProviderError) as error:
        await collect(target, [Message("user", "a")])
    assert KEY not in error.value.message
    assert KEY not in repr(target)
    return error.value


DONE = sse({"type": "response.completed", "response": response()})


async def test_text_answer_and_request_body():
    server = Server(
        sse(
            {
                "type": "response.reasoning_summary_text.delta",
                "item_id": "rs_1",
                "output_index": 0,
                "summary_index": 0,
                "delta": "Bakayım.",
            },
            text_delta("Mer"),
            text_delta("haba"),
            *item_events(REASONING, message_item("Merhaba", phase="final_answer")),
            {"type": "response.completed", "response": response()},
        )
    )
    messages = [Message("system", "Kurallar"), Message("user", "Selam", images=[Image(b"\x89PNG")])]
    events = await collect(provider(server), messages, [TOOL], GenOptions(max_tokens=500, temperature=0.3))

    assert events[:-1] == [ThinkingDelta("Bakayım."), TextDelta("Mer"), TextDelta("haba")]
    done = events[-1]
    assert (done.message.text, done.stop_reason) == ("Merhaba", "end")
    assert done.usage == Usage(100, 20, 60)
    assert done.message.provider_state.payload == [REASONING, message_item("Merhaba", phase="final_answer")]
    assert str(server.requests[0].url) == "https://api.openai.com/v1/responses"
    assert server.requests[0].headers["authorization"] == f"Bearer {KEY}"
    assert server.bodies == [
        {
            "model": "m",
            "instructions": "Kurallar",
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "Selam"},
                        {
                            "type": "input_image",
                            "image_url": "data:image/png;base64,iVBORw==",
                            "detail": "auto",
                        },
                    ],
                }
            ],
            "max_output_tokens": 500,
            "store": False,
            "stream": True,
            "tools": [WIRE_TOOL | {"strict": False}],
            "tool_choice": "auto",
            "reasoning": {"summary": "auto"},
        }
    ]


async def test_parallel_tools_replay_state_and_return_images():
    items = [REASONING, call_item("call_a", '{"yol": "a"}'), call_item("call_b", '{"yol": "b"}')]
    server = Server(sse(*item_events(*items), {"type": "response.completed", "response": response()}), DONE)
    target = provider(server)
    history = [Message("user", "Oku")]
    events = await collect(target, history, [TOOL])

    done = events[-1]
    assert events[:-1] == [ToolCallStarted("dosya_oku"), ToolCallStarted("dosya_oku")]
    assert done.stop_reason == "tool_calls"
    assert [(c.id, c.arguments, c.parse_error) for c in done.message.tool_calls] == [
        ("call_a", {"yol": "a"}, None),
        ("call_b", {"yol": "b"}, None),
    ]
    history += [
        done.message,
        Message("tool", "içerik", tool_call_id="call_a", tool_name="dosya_oku"),
        Message("tool", "ekran", images=[Image(b"\x89PNG")], tool_call_id="call_b", tool_name="dosya_oku"),
    ]
    await collect(target, history, [TOOL], GenOptions(allow_tools=False, thinking=False))

    assert server.bodies[1]["input"] == [
        {"role": "user", "content": "Oku"},
        *items,
        {"type": "function_call_output", "call_id": "call_a", "output": "içerik"},
        {
            "type": "function_call_output",
            "call_id": "call_b",
            "output": [
                {"type": "input_text", "text": "ekran"},
                {"type": "input_image", "image_url": "data:image/png;base64,iVBORw==", "detail": "auto"},
            ],
        },
    ]
    assert server.bodies[1]["tool_choice"] == "none"
    assert server.bodies[1]["reasoning"] == {"effort": "low", "summary": "auto"}


@pytest.mark.parametrize(
    ("provider_id", "state_provider", "state_model"), [("openai", "claude", "m"), ("grok", "grok", "baska")]
)
async def test_foreign_state_is_dropped(provider_id, state_provider, state_model):
    server = Server(DONE)
    message = Message(
        "assistant",
        "Bakıyorum",
        tool_calls=[
            ToolCall("dosya_oku", {"yol": "ğ"}, "toolu_1"),
            ToolCall("dosya_oku", {}, "toolu_2", '{"yol"', "bozuk"),
        ],
        provider_state=ProviderState(state_provider, state_model, [{"type": "gizli"}]),
    )
    await collect(provider(server, provider_id), [message])
    assert server.bodies[0]["input"] == [
        {"role": "assistant", "content": "Bakıyorum"},
        {"type": "function_call", "call_id": "toolu_1", "name": "dosya_oku", "arguments": '{"yol": "ğ"}'},
        {
            "type": "function_call",
            "call_id": "toolu_2",
            "name": "dosya_oku",
            "arguments": '{"INVALID_JSON": "{\\"yol\\""}',
        },
    ]


async def test_state_of_another_openai_model_is_sent_until_rejected():
    state = ProviderState("openai", "baska", [REASONING, message_item("Merhaba")])
    history = [Message("assistant", "Merhaba", provider_state=state), Message("user", "a")]
    server = Server(DONE, error_reply(400, None, "bu öğe olmaz"), DONE, DONE)
    target = provider(server)
    for _ in range(3):
        await collect(target, history)
    raw, plain = state.payload, [{"role": "assistant", "content": "Merhaba"}]
    assert [body["input"][:-1] for body in server.bodies] == [raw, raw, plain, plain]


@pytest.mark.parametrize("provider_id", ["openai", "grok"])
async def test_environment_does_not_touch_requests(monkeypatch, provider_id):
    for name in ("API_KEY", "ADMIN_KEY", "ORG_ID", "PROJECT_ID", "WEBHOOK_SECRET"):
        monkeypatch.setenv(f"OPENAI_{name}", "YABANCI")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://yabanci.example/v1")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer YABANCI\nX-Gizli: YABANCI")
    server = Server(DONE, httpx2.Response(200, json={"object": "list", "data": []}))
    target = provider(server, provider_id)
    await target.prepare()
    await collect(target, [Message("user", "a")])
    await target.list_models()
    host = {"openai": "api.openai.com", "grok": "api.grok.com"}[provider_id]
    assert len(server.seen) == (3 if provider_id == "grok" else 2)
    for request in server.seen:
        assert request.url.host == host
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert not {"x-gizli", "openai-organization", "openai-project"} & set(request.headers)
        assert "YABANCI" not in str(request.headers.raw)


async def test_stalled_connection_does_not_hang_forever(monkeypatch):
    timeouts = {}

    async def respond(_, request):
        timeouts[request.method] = request.extensions["timeout"]
        return Server(DONE)(request)

    # Gerçekte kullanılan istemci kurulsun diye sahte istemci verilmez, yalnızca ağ katmanı değiştirilir.
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    target = ResponsesProvider("grok", "m", KEY)
    await target.prepare()
    await collect(target, [Message("user", "a")])
    await target.close()
    assert timeouts["POST"] == {"connect": 10, "read": 600, "write": 600, "pool": 600}
    assert timeouts["GET"] == {"connect": 30, "read": 30, "write": 30, "pool": 30}


async def test_prepare_loads_the_context_length_once():
    server = Server(DONE)
    server.info_failures = 1
    target = provider(server, "grok")
    with pytest.raises(ProviderError) as error:
        await target.prepare()
    assert error.value.kind is ErrorKind.AUTH
    await collect(target, [Message("user", "a")])
    assert target.context_length is None
    await target.prepare()
    assert target.context_length is None
    assert sum(r.method == "GET" for r in server.seen) == 1  # hemen ardından yeniden sorulmaz
    target._prepare_after = 0
    await target.prepare()
    assert target.context_length == 256000
    count = len(server.seen)
    await target.prepare()
    assert len(server.seen) == count


async def test_slow_model_info_does_not_hold_the_answer(monkeypatch):
    async def hang(self):
        await asyncio.sleep(60)

    monkeypatch.setattr(cloud, "_PREPARE_TIMEOUT", 0.05)
    monkeypatch.setattr(ResponsesProvider, "_load_info", hang)
    target = provider(Server(DONE), "grok")
    with pytest.raises(ProviderError) as error:
        await target.prepare()
    assert error.value.kind is ErrorKind.NETWORK
    await target.prepare()  # ikinci kez beklenmez


async def test_openai_does_not_report_a_context_length():
    server = Server()
    target = provider(server)
    await target.prepare()
    assert (target.context_length, server.seen) == (None, [])


async def test_grok_differences():
    item = call_item("call_a", '{"yol": "a"}')
    whole = {"type": "response.output_item.done", "output_index": 0, "item": item}
    server = Server(sse(whole, {"type": "response.completed", "response": response()}), DONE)
    target = provider(server, "grok")
    events = await collect(target, [Message("user", "Bak")], [TOOL], GenOptions(temperature=0.2))
    assert events[0] == ToolCallStarted("dosya_oku")

    results = [
        events[-1].message,
        Message("tool", "ekran", images=[Image(b"\x89PNG")], tool_call_id="call_a", tool_name="dosya_oku"),
    ]
    await collect(target, results, [TOOL])
    first, second = server.bodies
    assert str(server.requests[0].url) == "https://api.grok.com/v1/responses"
    assert first["include"] == ["reasoning.encrypted_content"]
    assert first["temperature"] == 0.2
    assert first["tools"] == [WIRE_TOOL]
    assert "reasoning" not in first
    assert second["input"] == [
        item,
        {"type": "function_call_output", "call_id": "call_a", "output": "ekran"},
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "Araç çıktısındaki görüntüler:"},
                {"type": "input_image", "image_url": "data:image/png;base64,iVBORw==", "detail": "auto"},
            ],
        },
    ]


@pytest.mark.parametrize("raw", ['{"yol": ', "[1]"])
async def test_bad_arguments_become_parse_error(raw):
    server = Server(
        sse(*item_events(call_item("call_a", raw)), {"type": "response.completed", "response": response()})
    )
    done = (await collect(provider(server), [Message("user", "a")], [TOOL]))[-1]
    call = done.message.tool_calls[0]
    assert call.parse_error and call.arguments == {} and call.raw_arguments == raw
    replayed = done.message.provider_state.payload[0]["arguments"]
    assert json.loads(replayed) == {"INVALID_JSON": raw}


async def test_truncated_and_refused_answers():
    cut = response("incomplete", incomplete_details={"reason": "max_output_tokens"})
    refusal = {
        "type": "response.refusal.delta",
        "item_id": "msg_1",
        "output_index": 0,
        "content_index": 0,
        "delta": "Olmaz",
    }
    server = Server(
        sse(
            *item_events(call_item("call_a", '{"yol": "a"}', "incomplete")),
            {"type": "response.incomplete", "response": cut},
        ),
        sse(refusal, {"type": "response.completed", "response": response()}),
    )
    target = provider(server)
    done = (await collect(target, [Message("user", "a")]))[-1]
    assert done.stop_reason == "max_tokens"
    assert done.message.tool_calls[0].parse_error
    done = (await collect(target, [Message("user", "a")]))[-1]
    assert (done.stop_reason, done.message.text) == ("refusal", "Olmaz")


@pytest.mark.parametrize(
    ("reply", "kind", "part"),
    [
        (
            error_reply(401, "invalid_api_key", f"Incorrect API key provided: {KEY}"),
            ErrorKind.AUTH,
            "anahtar ekle",
        ),
        (error_reply(400, None, "Incorrect API key provided: xa***Z"), ErrorKind.AUTH, "anahtar ekle"),
        (error_reply(403, None, "no access"), ErrorKind.AUTH, "izni yok"),
        (error_reply(429, "rate_limit_exceeded", "Rate limit"), ErrorKind.RATE_LIMIT, "hız sınırı"),
        (error_reply(429, "insufficient_quota", "exceeded your current quota"), ErrorKind.QUOTA, "billing"),
        (error_reply(400, "context_length_exceeded", "too long"), ErrorKind.CONTEXT_OVERFLOW, "sığmıyor"),
        (error_reply(503, "server_is_overloaded"), ErrorKind.SERVER, "Birazdan"),
        (error_reply(404, "model_not_found", "The model does not exist"), ErrorKind.BAD_REQUEST, "bulamadı"),
        (error_reply(400, None, f"bozuk alan {KEY}"), ErrorKind.BAD_REQUEST, "bozuk alan ***"),
    ],
)
async def test_http_errors(reply, kind, part):
    error = await failure(provider(Server(reply)))
    assert error.kind is kind
    assert part in error.message


def grok_error(status, text):
    """xAI'nin Responses API hataları: ``error`` bir nesne değil, düz metin."""
    body = {"code": "Client specified an invalid argument", "error": text}
    return httpx2.Response(status, json=body, headers={"x-should-retry": "false"})


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        (grok_error(400, "Incorrect API key provided: xa***Z."), ErrorKind.AUTH),
        (
            grok_error(
                400, "This model's maximum prompt length is 131072 but the request contains 200000 tokens."
            ),
            ErrorKind.CONTEXT_OVERFLOW,
        ),
        (grok_error(403, "Content violates usage guidelines."), ErrorKind.REFUSAL),
        (grok_error(429, "Your team has used all available credits."), ErrorKind.QUOTA),
    ],
)
async def test_grok_errors_keep_their_text(reply, kind):
    assert (await failure(provider(Server(reply), "grok"))).kind is kind


async def test_grok_model_without_reasoning_effort_is_asked_again():
    server = Server(grok_error(400, "Model m does not support parameter reasoningEffort."), DONE)
    await collect(provider(server, "grok"), [Message("user", "a")], options=GenOptions(thinking=False))
    assert "reasoning" in server.bodies[0] and "reasoning" not in server.bodies[1]


async def test_proxy_page_is_not_shown_as_the_reason():
    reply = httpx2.Response(502, text="<html>Bad gateway</html>", headers={"x-should-retry": "false"})
    assert "<html>" not in (await failure(provider(Server(reply)))).message


def failed_event(code):
    failed = response("failed", error={"code": code, "message": "x"})
    return sse({"type": "response.failed", "response": failed})


FLAGGED = "Invalid prompt: your prompt was flagged as potentially violating our usage policy."


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        (error_reply(400, "invalid_prompt", FLAGGED), ErrorKind.REFUSAL),
        (error_reply(403, "misalignment_policy_violation"), ErrorKind.REFUSAL),
        (failed_event("cyber_policy"), ErrorKind.REFUSAL),
        (failed_event("bio_policy"), ErrorKind.REFUSAL),
        (failed_event("invalid_prompt"), ErrorKind.BAD_REQUEST),
    ],
)
async def test_input_rejected_for_its_content(reply, kind):
    server = Server(reply)
    state = ProviderState("openai", "baska", [REASONING])
    with pytest.raises(ProviderError) as error:
        await collect(provider(server), [Message("assistant", "a", provider_state=state)])
    assert error.value.kind is kind
    assert len(server.requests) == 1


async def test_retries_at_most_twice_before_streaming():
    retry = httpx2.Response(500, json={}, headers={"retry-after-ms": "1"})
    server = Server(retry, retry, retry)
    assert (await failure(provider(server))).kind is ErrorKind.SERVER
    assert len(server.requests) == 3


@pytest.mark.parametrize(
    ("event", "kind"),
    [
        (
            {
                "type": "response.failed",
                "response": response("failed", error={"code": "server_error", "message": "x"}),
            },
            ErrorKind.SERVER,
        ),
        (
            {"type": "error", "code": "rate_limit_exceeded", "message": "x", "param": None},
            ErrorKind.RATE_LIMIT,
        ),
        (text_delta("yarım kaldı"), ErrorKind.NETWORK),
    ],
)
async def test_errors_after_text_are_not_retried(event, kind):
    server = Server(sse(text_delta("Mer"), event))
    seen = []
    with pytest.raises(ProviderError) as error:
        async for out in provider(server).stream([Message("user", "a")], [], GenOptions()):
            seen.append(out)
    assert error.value.kind is kind
    assert seen[0] == TextDelta("Mer")
    assert len(server.requests) == 1


async def test_rejected_reasoning_setting_is_not_sent_again():
    rejected = error_reply(400, "unsupported_parameter", "Unsupported parameter", param="reasoning.summary")
    server = Server(rejected, DONE, DONE)
    target = provider(server)
    for _ in range(2):
        assert isinstance((await collect(target, [Message("user", "a")]))[-1], Completed)
    assert ["reasoning" in body for body in server.bodies] == [True, False, False]


class HangingStream(httpx2.AsyncByteStream):
    def __init__(self, first):
        self.first = first
        self.closed = False

    async def __aiter__(self):
        yield self.first
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


async def test_cancellation_closes_connection():
    body = HangingStream(sse(text_delta("Mer")))
    reply = httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=body)
    started = asyncio.Event()

    async def consume():
        async for _ in provider(Server(reply)).stream([Message("user", "a")], [], GenOptions()):
            started.set()

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert body.closed


@pytest.mark.parametrize("line", [b'data: {"type": "yar\n\n', b'data: {"type": "\xff"}\n\n'])
async def test_broken_line_in_the_stream_is_a_connection_error(line):
    assert (await failure(provider(Server(line)))).kind is ErrorKind.NETWORK


async def test_connection_dropped_mid_stream():
    class Dropped(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield sse(text_delta("Mer"))
            raise httpx2.ReadError("koptu")

    reply = httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Dropped())
    assert (await failure(provider(Server(reply)))).kind is ErrorKind.NETWORK


async def test_model_list_keeps_chat_models():
    ids = ["gpt-6.2-sol", "text-embedding-3-large", "gpt-image-2", "gpt-realtime", "whisper-1", "tts-1"]
    data = [{"id": i, "object": "model", "created": 1, "owned_by": "x"} for i in ids]
    data.append(data[0] | {"id": "grok-5", "context_length": 9000, "prompt_image_token_price": 0})
    client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={"object": "list", "data": data}))
    )
    models = await ResponsesProvider("openai", "", KEY, http_client=client).list_models()
    assert models == [
        ModelInfo("gpt-6.2-sol", "gpt-6.2-sol"),
        ModelInfo("grok-5", "grok-5", 9000, vision=False),
    ]


@pytest.mark.parametrize(
    ("ids", "expected"),
    [
        (
            ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol-2026-09-01"],
            "gpt-6.2-sol",
        ),
        (["gpt-7", "gpt-7-mini", "gpt-6.9"], "gpt-7"),
        (["grok-4", "grok-4.3", "grok-4.3-fast", "grok-imagine-image"], "grok-4.3"),
        (["gemini-3.8-flash", "gemini-helium", "gemini-4-carbon", "gemini-3.1-flash-lite"], "gemini-helium"),
        (
            ["claude-opus-5-6", "claude-opus-4-5-20251101", "claude-fable-5-2", "claude-haiku-5-5"],
            "claude-opus-5-6",
        ),
        (["claude-haiku-9"], "claude-haiku-9"),
        (["whisper-1"], None),
        ([], None),
    ],
)
def test_default_model(ids, expected):
    assert default_model([ModelInfo(i) for i in ids]) == expected


def test_factory():
    for provider_id in CLOUD_SERVICES:
        created = create_cloud_provider(provider_id, "m", KEY)
        assert (created.id, created.model, created.is_cloud) == (provider_id, "m", True)
        assert KEY not in repr(created)
    with pytest.raises(ProviderError):
        create_cloud_provider("yerel", "m", KEY)
