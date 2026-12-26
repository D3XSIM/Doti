import asyncio
import json

import httpx2
import pytest

from doti.core.messages import Image, Message, ProviderState, ToolCall, Usage
from doti.providers.base import (
    ErrorKind,
    GenOptions,
    ModelInfo,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCallStarted,
    ToolSpec,
)
from doti.providers.claude import ClaudeProvider

KEY = "sk-ant-gizli-0123456789abcdef"
TOOL = ToolSpec("dosya_oku", "Dosya okur", {"type": "object", "properties": {"yol": {"type": "string"}}})
WIRE_TOOL = {
    "name": "dosya_oku",
    "description": "Dosya okur",
    "input_schema": TOOL.parameters,
    "eager_input_streaming": True,
}
WIRE_IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw=="}}


def model_json(adaptive=True, model_id="m"):
    def ability(value):
        return {"supported": value}

    return {
        "type": "model",
        "id": model_id,
        "display_name": "Claude M",
        "created_at": "2026-01-01T00:00:00Z",
        "max_input_tokens": 1000000,
        "max_tokens": 128000,
        "capabilities": {
            "image_input": ability(True),
            "thinking": {
                "supported": True,
                "types": {"adaptive": ability(adaptive), "enabled": ability(False)},
            },
            "effort": {"supported": adaptive, "low": ability(adaptive)},
        },
    }


def sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def start():
    usage = {
        "input_tokens": 10,
        "cache_creation_input_tokens": 30,
        "cache_read_input_tokens": 60,
        "output_tokens": 1,
    }
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "m",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    return {"type": "message_start", "message": message}


def block(index, content, *deltas):
    return [
        {"type": "content_block_start", "index": index, "content_block": content},
        *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
        {"type": "content_block_stop", "index": index},
    ]


def text(index, *parts):
    return block(index, {"type": "text", "text": ""}, *({"type": "text_delta", "text": p} for p in parts))


def thinking(index, content, signature="EqQBCg/imza+=="):
    signed = [{"type": "signature_delta", "signature": signature}] if signature else []
    opening = {"type": "thinking", "thinking": "", "signature": ""}
    return block(index, opening, {"type": "thinking_delta", "thinking": content}, *signed)


def tool(index, call_id, *parts):
    opening = {"type": "tool_use", "id": call_id, "name": "dosya_oku", "input": {}}
    return block(index, opening, *({"type": "input_json_delta", "partial_json": p} for p in parts))


def end(reason):
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 20},
        },
        {"type": "message_stop"},
    ]


class Server:
    def __init__(self, *replies, model=None):
        self.replies = list(replies)
        self.requests = []
        self.seen = []  # model bilgisi istekleri dahil
        self.info_failures = 0
        self.model = model or model_json()

    def __call__(self, request):
        self.seen.append(request)
        if request.method == "GET":
            if self.info_failures:
                self.info_failures -= 1
                return error_reply(403, "permission_error")
            return httpx2.Response(200, json=self.model)
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, bytes):
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=reply)
        return reply

    @property
    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def provider(server):
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    return ClaudeProvider("m", KEY, http_client=client)


async def collect(target, messages, tools=(), options=None):
    return [event async for event in target.stream(messages, tools, options or GenOptions())]


async def failure(target):
    with pytest.raises(ProviderError) as error:
        await collect(target, [Message("user", "a")])
    assert KEY not in error.value.message
    assert KEY not in repr(target)
    return error.value


def error_reply(status, kind, message="x", code=None):
    error = {"type": kind, "message": message}
    if code:
        error["details"] = {"error_code": code}
    return httpx2.Response(
        status, json={"type": "error", "error": error}, headers={"x-should-retry": "false"}
    )


DONE = sse(start(), *text(0, "Tamam"), *end("end_turn"))


async def test_text_answer_and_request_body():
    server = Server(sse(start(), *thinking(0, "Bakayım."), *text(1, "Mer", "haba"), *end("end_turn")))
    target = provider(server)
    messages = [Message("system", "Kurallar"), Message("user", "Selam", images=[Image(b"\x89PNG")])]
    events = await collect(target, messages, [TOOL], GenOptions(max_tokens=200_000, temperature=0.3))

    assert events[:-1] == [ThinkingDelta("Bakayım."), TextDelta("Mer"), TextDelta("haba")]
    done = events[-1]
    assert (done.message.text, done.stop_reason) == ("Merhaba", "end")
    assert done.usage == Usage(100, 20, 60)
    assert target.context_length == 1_000_000
    assert str(server.requests[0].url) == "https://api.anthropic.com/v1/messages"
    assert server.bodies == [
        {
            "model": "m",
            "max_tokens": 128000,
            "system": "Kurallar",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "Selam"}, WIRE_IMAGE]}],
            "tools": [WIRE_TOOL],
            "tool_choice": {"type": "auto"},
            "thinking": {"type": "adaptive", "display": "summarized"},
            "cache_control": {"type": "ephemeral"},
            "stream": True,
        }
    ]


async def test_parallel_tools_replay_thinking_and_share_one_user_message():
    server = Server(
        sse(
            start(),
            *thinking(0, "Bakayım."),
            *block(1, {"type": "redacted_thinking", "data": "c2lmcmVsaQ=="}),
            *tool(2, "toolu_a", "", '{"yol"', ': "a"}'),
            *tool(3, "toolu_b"),
            *end("tool_use"),
        ),
        DONE,
    )
    target = provider(server)
    history = [Message("user", "Oku")]
    events = await collect(target, history, [TOOL])

    done = events[-1]
    assert events[1:-1] == [ToolCallStarted("dosya_oku"), ToolCallStarted("dosya_oku")]
    assert done.stop_reason == "tool_calls"
    assert [(c.id, c.arguments, c.parse_error) for c in done.message.tool_calls] == [
        ("toolu_a", {"yol": "a"}, None),
        ("toolu_b", {}, None),
    ]
    history += [
        done.message,
        Message("tool", "ekran", images=[Image(b"\x89PNG")], tool_call_id="toolu_a", tool_name="dosya_oku"),
        Message("tool", "", tool_call_id="toolu_b", tool_name="dosya_oku", is_error=True),
        Message("user", "Sonra?"),
    ]
    await collect(target, history, [TOOL], GenOptions(allow_tools=False, thinking=False))

    body = server.bodies[1]
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "Oku"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "Bakayım.", "signature": "EqQBCg/imza+=="},
                {"type": "redacted_thinking", "data": "c2lmcmVsaQ=="},
                {"type": "tool_use", "id": "toolu_a", "name": "dosya_oku", "input": {"yol": "a"}},
                {"type": "tool_use", "id": "toolu_b", "name": "dosya_oku", "input": {}},
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_a",
                    "content": [{"type": "text", "text": "ekran"}, WIRE_IMAGE],
                    "is_error": False,
                },
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_b",
                    "content": [{"type": "text", "text": "(çıktı yok)"}],
                    "is_error": True,
                },
                {"type": "text", "text": "Sonra?"},
            ],
        },
    ]
    assert body["tool_choice"] == {"type": "none"}
    assert body["output_config"] == {"effort": "low"}
    assert "thinking" not in body


async def test_state_of_another_claude_model_is_kept():
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "EqQBCg/imza+=="},
        {"type": "text", "text": "Merhaba"},
    ]
    message = Message("assistant", "Merhaba", provider_state=ProviderState("claude", "baska", blocks))
    server = Server(DONE)
    await collect(provider(server), [Message("user", "a"), message, Message("user", "b")])
    assert server.bodies[0]["messages"][1] == {"role": "assistant", "content": blocks}


async def test_environment_does_not_touch_requests(monkeypatch):
    for name in ("API_KEY", "AUTH_TOKEN", "PROFILE", "ORGANIZATION_ID", "WORKSPACE_ID", "IDENTITY_TOKEN"):
        monkeypatch.setenv(f"ANTHROPIC_{name}", "YABANCI")
    monkeypatch.setenv("ANTHROPIC_FEDERATION_RULE_ID", "YABANCI")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://yabanci.example")
    monkeypatch.setenv(
        "ANTHROPIC_CUSTOM_HEADERS", "Authorization: Bearer YABANCI\nX-Api-Key: YABANCI\nX-Gizli: YABANCI"
    )
    server = Server(DONE)
    await collect(provider(server), [Message("user", "a")])
    assert [r.method for r in server.seen] == ["GET", "POST"]
    for request in server.seen:
        assert request.url.host == "api.anthropic.com"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert not {"x-api-key", "x-gizli"} & set(request.headers)
        assert "YABANCI" not in str(request.headers.raw)


async def test_stalled_connection_does_not_hang_forever(monkeypatch):
    timeouts = {}

    async def respond(_, request):
        timeouts[request.method] = request.extensions["timeout"]
        return Server(DONE)(request)

    # Gerçekte kullanılan istemci kurulsun diye sahte istemci verilmez, yalnızca ağ katmanı değiştirilir.
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    target = ClaudeProvider("m", KEY)
    await collect(target, [Message("user", "a")])
    await target.close()
    assert timeouts["POST"] == {"connect": 10, "read": 600, "write": 600, "pool": 600}
    assert timeouts["GET"] == {"connect": 30, "read": 30, "write": 30, "pool": 30}


async def test_prepare_loads_the_context_length_once():
    server = Server(DONE)
    server.info_failures = 1
    target = provider(server)
    with pytest.raises(ProviderError) as error:
        await target.prepare()
    assert error.value.kind is ErrorKind.AUTH
    await collect(target, [Message("user", "a")])
    assert target.context_length is None
    assert not {"thinking", "output_config"} & set(server.bodies[0])
    await target.prepare()
    assert target.context_length is None
    assert sum(r.method == "GET" for r in server.seen) == 1  # hemen ardından yeniden sorulmaz
    target._prepare_after = 0
    await target.prepare()
    assert target.context_length == 1_000_000
    count = len(server.seen)
    await target.prepare()
    assert len(server.seen) == count


async def test_usage_of_repeated_message_delta_is_not_added_up():
    early, stop = end("tool_use")
    late = {"type": "message_delta", "delta": {"stop_reason": None}, "usage": {"output_tokens": 50}}
    server = Server(sse(start(), *tool(0, "toolu_a"), early, late, stop))
    done = (await collect(provider(server), [Message("user", "a")]))[-1]
    assert (done.usage, done.stop_reason) == (Usage(100, 50, 60), "tool_calls")


async def test_foreign_state_is_dropped():
    server = Server(DONE)
    message = Message(
        "assistant",
        "Bakıyorum",
        tool_calls=[
            ToolCall("dosya_oku", {"yol": "ğ"}, "call.1:x"),
            ToolCall("dosya_oku", {}, "c2", "{", "bozuk"),
        ],
        provider_state=ProviderState("openai", "m", [{"type": "gizli"}]),
    )
    result = Message("tool", "tamam", tool_call_id="call.1:x", tool_name="dosya_oku")
    await collect(provider(server), [Message("user", "a"), message, result])
    _, assistant, user = server.bodies[0]["messages"]
    assert assistant["content"] == [
        {"type": "text", "text": "Bakıyorum"},
        {"type": "tool_use", "id": "call_1_x", "name": "dosya_oku", "input": {"yol": "ğ"}},
        {"type": "tool_use", "id": "c2", "name": "dosya_oku", "input": {"INVALID_JSON": "{"}},
    ]
    assert user["content"][0]["tool_use_id"] == "call_1_x"


async def test_model_without_adaptive_thinking():
    server = Server(DONE, DONE, model=model_json(adaptive=False))
    target = provider(server)
    await collect(target, [Message("user", "a")])
    await collect(target, [Message("user", "a")], options=GenOptions(thinking=False))
    for body in server.bodies:
        assert "thinking" not in body and "output_config" not in body


@pytest.mark.parametrize(
    ("parts", "stop", "reason"),
    [
        (['{"yol": '], "tool_use", "tool_calls"),
        (['{"yol": "a"}'], "max_tokens", "max_tokens"),
        ([], "max_tokens", "max_tokens"),
    ],
)
async def test_bad_or_cut_arguments_become_parse_error(parts, stop, reason):
    server = Server(sse(start(), *tool(0, "toolu_a", *parts), *end(stop)))
    done = (await collect(provider(server), [Message("user", "a")], [TOOL]))[-1]
    call = done.message.tool_calls[0]
    raw = "".join(parts)
    assert done.stop_reason == reason
    assert call.parse_error and call.arguments == {} and call.raw_arguments == raw
    assert done.message.provider_state.payload[0]["input"] == {"INVALID_JSON": raw}


@pytest.mark.parametrize(("stop", "reason"), [("refusal", "refusal"), ("schema_enforcement_failed", "other")])
async def test_rejected_answers_never_carry_tool_calls(stop, reason):
    server = Server(sse(start(), *text(0, "Ama"), *tool(1, "toolu_a", "{}"), *end(stop)))
    done = (await collect(provider(server), [Message("user", "a")]))[-1]
    assert (done.stop_reason, done.message.text, done.message.tool_calls) == (reason, "Ama", [])
    assert done.message.provider_state.payload == [{"type": "text", "text": "Ama"}]


async def test_unfinished_thinking_is_not_replayed():
    server = Server(sse(start(), *thinking(0, "Yarım", signature=""), *end("max_tokens")))
    done = (await collect(provider(server), [Message("user", "a")]))[-1]
    assert done.stop_reason == "max_tokens"
    assert done.message.provider_state is None


async def test_paused_turn_is_resumed():
    server = Server(
        sse(start(), *text(0, "Bir "), *end("pause_turn")),
        sse(start(), *text(0, "iki"), *end("end_turn")),
    )
    events = await collect(provider(server), [Message("user", "Say")])
    done = events[-1]
    assert (done.message.text, done.stop_reason, done.usage) == ("Bir iki", "end", Usage(200, 40, 120))
    assert server.bodies[1]["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "Say"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Bir "}]},
    ]


async def test_thinking_of_a_changed_history_is_dropped_by_the_server():
    message = (
        "messages.1.content.0: Invalid `signature` in `thinking` block. "
        "The block is bound to a different conversation. Remove the block, or ..."
    )
    server = Server(error_reply(400, "invalid_request_error", message), DONE, DONE)
    target = provider(server)
    for _ in range(2):
        assert (await collect(target, [Message("user", "a")]))[-1].stop_reason == "end"
    betas = [r.headers.get("anthropic-beta") for r in server.requests]
    assert betas == [None, *["thinking-binding-controls-2026-08-01"] * 2]
    assert server.bodies[2]["thinking"] == {
        "type": "adaptive",
        "display": "summarized",
        "block_binding": {"prefix_mismatch_behavior": "drop_block"},
    }


@pytest.mark.parametrize(
    ("reply", "kind", "part"),
    [
        (error_reply(401, "authentication_error", f"bad {KEY}"), ErrorKind.AUTH, "anahtar ekle claude"),
        (error_reply(403, "permission_error"), ErrorKind.AUTH, "izni yok"),
        (error_reply(402, "billing_error"), ErrorKind.QUOTA, "kredisi"),
        (
            error_reply(400, "invalid_request_error", "Your credit balance is too low"),
            ErrorKind.QUOTA,
            "kredisi",
        ),
        (error_reply(429, "rate_limit_error"), ErrorKind.RATE_LIMIT, "hız sınırı"),
        (
            error_reply(429, "rate_limit_error", code="enforced_spend_limit_reached"),
            ErrorKind.QUOTA,
            "kredisi",
        ),
        (
            error_reply(400, "invalid_request_error", "prompt is too long: 9 tokens > 8 maximum"),
            ErrorKind.CONTEXT_OVERFLOW,
            "sığmıyor",
        ),
        (
            error_reply(400, "invalid_request_error", "Output blocked by content filtering policy"),
            ErrorKind.REFUSAL,
            "içeriği yüzünden",
        ),
        (error_reply(529, "overloaded_error"), ErrorKind.SERVER, "Birazdan"),
        (error_reply(400, "invalid_request_error", f"bozuk {KEY}"), ErrorKind.BAD_REQUEST, "bozuk ***"),
    ],
)
async def test_http_errors(reply, kind, part):
    error = await failure(provider(Server(reply)))
    assert error.kind is kind
    assert part in error.message


@pytest.mark.parametrize(
    ("last", "kind"),
    [
        ([{"type": "error", "error": {"type": "overloaded_error", "message": "x"}}], ErrorKind.SERVER),
        ([], ErrorKind.NETWORK),
    ],
)
async def test_errors_after_text_are_not_retried(last, kind):
    server = Server(sse(start(), *text(0, "Mer"), *last))
    seen = []
    with pytest.raises(ProviderError) as error:
        async for out in provider(server).stream([Message("user", "a")], [], GenOptions()):
            seen.append(out)
    assert error.value.kind is kind
    assert seen == [TextDelta("Mer")]
    assert len(server.requests) == 1


class Body(httpx2.AsyncByteStream):
    """İlk parçadan sonra ya sonsuza dek bekler ya da kopar."""

    def __init__(self, error=None):
        self.error, self.closed = error, False

    async def __aiter__(self):
        yield sse(start(), *text(0, "Mer"))
        if self.error:
            raise self.error
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def streaming(body):
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=body)


async def test_cancellation_closes_connection():
    body = Body()
    started = asyncio.Event()

    async def consume():
        async for _ in provider(Server(streaming(body))).stream([Message("user", "a")], [], GenOptions()):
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
    server = Server(streaming(Body(httpx2.ReadError("koptu"))))
    assert (await failure(provider(server))).kind is ErrorKind.NETWORK


async def test_model_list_reports_capabilities():
    page = {
        "data": [model_json(model_id="claude-opus-5-6")],
        "has_more": False,
        "first_id": "a",
        "last_id": "a",
    }
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=page)))
    models = await ClaudeProvider("", KEY, http_client=client).list_models()
    assert models == [ModelInfo("claude-opus-5-6", "Claude M", 1_000_000, vision=True, tools=True)]
