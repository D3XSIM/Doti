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
from doti.providers.gemini import GeminiProvider

KEY = "AIzaGizli0123456789abcdef"
TOOL = ToolSpec("dosya_oku", "Dosya okur", {"type": "object", "properties": {"yol": {"type": "string"}}})
# Dolgusuz ve "/" ile "+" içeren imza: SDK'nın yeniden kodlayıp bozmadığı da görülsün.
SIGNATURE = "EpoGCpcGAXLI2nx/+a8"


def start(index, **step):
    return {"event_type": "step.start", "index": index, "step": step}


def delta(index, kind, **data):
    return {"event_type": "step.delta", "index": index, "delta": {"type": kind} | data}


def stop(index):
    return {"event_type": "step.stop", "index": index}


def completed(status="completed"):
    usage = {
        "total_input_tokens": 100,
        "total_cached_tokens": 60,
        "total_output_tokens": 20,
        "total_thought_tokens": 5,
        "total_tokens": 125,
    }
    return {
        "event_type": "interaction.completed",
        "interaction": {"id": "v1", "object": "interaction", "status": status, "usage": usage},
    }


def sse(*events):
    lines = [f"event: {e['event_type']}\ndata: {json.dumps(e)}\n\n" for e in events]
    return "".join(lines).encode()


def created():
    interaction = {"id": "v1", "object": "interaction", "status": "in_progress", "model": "m"}
    return {"event_type": "interaction.created", "interaction": interaction}


def tool_steps():
    return [
        created(),
        start(0, type="thought"),
        delta(0, "thought_summary", content={"type": "text", "text": "Baka"}),
        delta(0, "thought_summary", content={"type": "text", "text": "yım."}),
        delta(0, "thought_signature", signature=SIGNATURE),
        stop(0),
        start(1, type="function_call", id="c1", name="dosya_oku", arguments={}),
        delta(1, "arguments_delta", arguments='{"yol": '),
        delta(1, "arguments_delta", arguments='"a"}'),
        stop(1),
        start(2, type="function_call", id="c2", name="dosya_oku", arguments={"yol": "b"}),
        stop(2),
        completed("requires_action"),
    ]


class Server:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.seen = []  # model bilgisi istekleri dahil
        self.info_failures = 0

    def __call__(self, request):
        self.seen.append(request)
        if request.method == "GET":
            if self.info_failures:
                self.info_failures -= 1
                return new_error(403, "permission_denied", "no")
            model = {"name": "models/m", "displayName": "M", "inputTokenLimit": 1000}
            return httpx2.Response(200, json=model)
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
    return GeminiProvider("m", KEY, http_client=client)


async def collect(target, messages, tools=(), options=None):
    return [event async for event in target.stream(messages, tools, options or GenOptions())]


async def failure(target):
    with pytest.raises(ProviderError) as error:
        await collect(target, [Message("user", "a")])
    assert KEY not in error.value.message
    assert KEY not in repr(target)
    return error.value


DONE = sse(created(), completed())


async def test_text_answer_and_request_body():
    # Adımın ilk metni başlangıç olayının içinde de gelebilir.
    server = Server(
        sse(
            created(),
            start(0, type="model_output", content=[{"type": "text", "text": "Mer"}]),
            {"event_type": "step.yeni_olay", "index": 0},
            delta(0, "text", text="haba"),
            stop(0),
            completed(),
        )
    )
    target = provider(server)
    messages = [Message("system", "Kurallar"), Message("user", "Selam", images=[Image(b"\x89PNG")])]
    events = await collect(target, messages, [TOOL], GenOptions(max_tokens=500, temperature=0.3))

    assert events[:-1] == [TextDelta("Mer"), TextDelta("haba")]
    done = events[-1]
    assert (done.message.text, done.stop_reason) == ("Merhaba", "end")
    assert done.usage == Usage(100, 25, 60)
    request = server.requests[0]
    assert request.url.host == "generativelanguage.googleapis.com"
    assert request.url.path.endswith("/interactions")
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    assert server.bodies == [
        {
            "model": "m",
            "system_instruction": "Kurallar",
            "input": [
                {
                    "type": "user_input",
                    "content": [
                        {"type": "text", "text": "Selam"},
                        {"type": "image", "mime_type": "image/png", "data": "iVBORw=="},
                    ],
                }
            ],
            "tools": [
                {
                    "type": "function",
                    "name": "dosya_oku",
                    "description": "Dosya okur",
                    "parameters": TOOL.parameters,
                }
            ],
            "generation_config": {
                "max_output_tokens": 500,
                "thinking_summaries": "auto",
                "tool_choice": "auto",
            },
            "store": False,
            "stream": True,
        }
    ]


async def test_parallel_tools_replay_signature_and_return_images():
    server = Server(sse(*tool_steps()), DONE)
    target = provider(server)
    history = [Message("user", "Oku")]
    events = await collect(target, history, [TOOL])

    done = events[-1]
    assert events[:-1] == [
        ThinkingDelta("Baka"),
        ThinkingDelta("yım."),
        ToolCallStarted("dosya_oku"),
        ToolCallStarted("dosya_oku"),
    ]
    assert done.stop_reason == "tool_calls"
    assert [(c.id, c.arguments, c.parse_error) for c in done.message.tool_calls] == [
        ("c1", {"yol": "a"}, None),
        ("c2", {"yol": "b"}, None),
    ]
    history += [
        done.message,
        Message("tool", "içerik", tool_call_id="c1", tool_name="dosya_oku"),
        Message(
            "tool", "", images=[Image(b"\x89PNG")], tool_call_id="c2", tool_name="dosya_oku", is_error=True
        ),
    ]
    await collect(target, history, [TOOL], GenOptions(allow_tools=False, thinking=False))

    body = server.bodies[1]
    assert body["input"] == [
        {"type": "user_input", "content": [{"type": "text", "text": "Oku"}]},
        {"type": "thought", "summary": [{"type": "text", "text": "Bakayım."}], "signature": SIGNATURE},
        {"type": "function_call", "id": "c1", "name": "dosya_oku", "arguments": {"yol": "a"}},
        {"type": "function_call", "id": "c2", "name": "dosya_oku", "arguments": {"yol": "b"}},
        {
            "type": "function_result",
            "name": "dosya_oku",
            "call_id": "c1",
            "result": [{"type": "text", "text": "içerik"}],
        },
        {
            "type": "function_result",
            "name": "dosya_oku",
            "call_id": "c2",
            "is_error": True,
            "result": [
                {"type": "text", "text": "(çıktı yok)"},
                {"type": "image", "mime_type": "image/png", "data": "iVBORw=="},
            ],
        },
    ]
    assert body["generation_config"]["tool_choice"] == "none"
    assert body["generation_config"]["thinking_level"] == "low"


async def test_state_of_another_gemini_model_is_kept():
    steps = [
        {"type": "thought", "summary": [], "signature": SIGNATURE},
        {"type": "model_output", "content": [{"type": "text", "text": "Merhaba"}]},
    ]
    server = Server(DONE)
    message = Message("assistant", "Merhaba", provider_state=ProviderState("gemini", "baska", steps))
    await collect(provider(server), [message])
    assert server.bodies[0]["input"] == steps


async def test_environment_does_not_touch_requests(monkeypatch, tmp_path):
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION"):
        monkeypatch.setenv(name, "YABANCI")
    for name in ("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE"):
        monkeypatch.setenv(name, "true")
    for name in ("GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL"):
        monkeypatch.setenv(name, "https://yabanci.example")
    monkeypatch.setenv("GOOGLE_GENAI_API_VERSION", "beta")
    monkeypatch.setenv("GOOGLE_GENAI_HTTP_CLIENT", "httpx")
    monkeypatch.setenv("GOOGLE_GENAI_CLIENT_MODE", "record")
    monkeypatch.setenv("GOOGLE_GENAI_REPLAY_ID", "kayit")
    monkeypatch.setenv("GOOGLE_GENAI_REPLAYS_DIRECTORY", str(tmp_path))
    server = Server(DONE)
    target = provider(server)
    await target.prepare()
    await collect(target, [Message("user", "a")])
    await target.list_models()
    await target.close()
    paths = ["/v1/models/m", "/v1/interactions", "/v1/models"]
    assert [r.url.path for r in server.seen] == paths
    for request in server.seen:
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.headers["x-goog-api-key"] == KEY
        assert "authorization" not in request.headers
        assert "YABANCI" not in str(request.headers.raw) + str(request.url)
    assert not list(tmp_path.iterdir())


async def test_stalled_connection_does_not_hang_forever(monkeypatch):
    timeouts = {}

    async def respond(_, request):
        timeouts[request.method] = request.extensions["timeout"]
        return Server(DONE)(request)

    # Gerçekte kullanılan istemci kurulsun diye sahte istemci verilmez, yalnızca ağ katmanı değiştirilir.
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    target = GeminiProvider("m", KEY)
    await target.prepare()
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
    await target.prepare()
    assert target.context_length is None
    assert sum(r.method == "GET" for r in server.seen) == 1  # hemen ardından yeniden sorulmaz
    target._prepare_after = 0
    await target.prepare()
    assert target.context_length == 1000
    count = len(server.seen)
    await target.prepare()
    assert len(server.seen) == count


async def test_foreign_state_is_dropped():
    server = Server(DONE)
    message = Message(
        "assistant",
        "Bakıyorum",
        tool_calls=[
            ToolCall("dosya_oku", {"yol": "ğ"}, "toolu_1"),
            ToolCall("dosya_oku", {}, "toolu_2", "{", "bozuk"),
        ],
        provider_state=ProviderState("claude", "m", [{"type": "gizli"}]),
    )
    await collect(provider(server), [message])
    assert server.bodies[0]["input"] == [
        {"type": "model_output", "content": [{"type": "text", "text": "Bakıyorum"}]},
        {"type": "function_call", "id": "toolu_1", "name": "dosya_oku", "arguments": {"yol": "ğ"}},
        {"type": "function_call", "id": "toolu_2", "name": "dosya_oku", "arguments": {"INVALID_JSON": "{"}},
    ]


@pytest.mark.parametrize(
    ("raw", "status", "reason"),
    [('{"yol": ', "requires_action", "tool_calls"), ('{"yol": "a"}', "incomplete", "max_tokens")],
)
async def test_bad_or_cut_arguments_become_parse_error(raw, status, reason):
    server = Server(
        sse(
            created(),
            start(0, type="function_call", id="c1", name="dosya_oku", arguments={}),
            delta(0, "arguments_delta", arguments=raw),
            completed(status),
        )
    )
    done = (await collect(provider(server), [Message("user", "a")], [TOOL]))[-1]
    call = done.message.tool_calls[0]
    assert done.stop_reason == reason
    assert call.parse_error and call.arguments == {} and call.raw_arguments == raw
    assert done.message.provider_state.payload[0]["arguments"] == {"INVALID_JSON": raw}


def error_event(code):
    return {"event_type": "error", "error": {"code": code, "message": "x"}}


def new_error(status, code, message):
    return httpx2.Response(status, json={"error": {"code": code, "message": message}})


@pytest.mark.parametrize("code", ["safety", "jailbreak", "prohibited_content", "language"])
async def test_input_rejected_for_its_content(code):
    for reply in (sse(*tool_steps()[:-1], error_event(code)), new_error(400, code, "x")):
        server = Server(reply)
        error = await failure(provider(server))
        assert error.kind is ErrorKind.REFUSAL
        assert "içeriği yüzünden" in error.message
        assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("reply", "kind", "part"),
    [
        (new_error(401, "authentication", f"bad key {KEY}"), ErrorKind.AUTH, "anahtar ekle gemini"),
        (new_error(400, "invalid_request", "API key not valid."), ErrorKind.AUTH, "anahtar ekle gemini"),
        (new_error(403, "permission_denied", "no"), ErrorKind.AUTH, "izni yok"),
        (new_error(402, "payment_required", "no"), ErrorKind.QUOTA, "kredisi"),
        (
            new_error(400, "invalid_request", "The input token count (9) exceeds the maximum"),
            ErrorKind.CONTEXT_OVERFLOW,
            "sığmıyor",
        ),
        (new_error(400, "invalid_request", f"bozuk {KEY}"), ErrorKind.BAD_REQUEST, "bozuk ***"),
        (new_error(404, "model_not_found", "yok"), ErrorKind.BAD_REQUEST, "bulamadı"),
    ],
)
async def test_http_errors(reply, kind, part):
    error = await failure(provider(Server(reply)))
    assert error.kind is kind
    assert part in error.message


@pytest.mark.parametrize(
    ("code", "kind"), [("rate_limit_exceeded", ErrorKind.RATE_LIMIT), ("quota_exceeded", ErrorKind.QUOTA)]
)
async def test_too_many_requests(monkeypatch, code, kind):
    async def no_wait(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    server = Server(*[new_error(429, code, "x") for _ in range(4)])
    assert (await failure(provider(server))).kind is kind
    assert len(server.requests) <= 3


@pytest.mark.parametrize(
    ("last", "kind"),
    [
        ([error_event("api_error")], ErrorKind.SERVER),
        ([error_event("service_unavailable")], ErrorKind.SERVER),
        ([error_event("gateway_timeout")], ErrorKind.SERVER),
        ([error_event("malformed_function_call")], ErrorKind.SERVER),
        ([error_event("missing_thought_signature")], ErrorKind.SERVER),
        ([error_event("invalid_request")], ErrorKind.BAD_REQUEST),
        ([completed("failed")], ErrorKind.SERVER),
        ([], ErrorKind.NETWORK),
    ],
)
async def test_errors_after_text_are_not_retried(last, kind):
    server = Server(sse(created(), start(0, type="model_output"), delta(0, "text", text="Mer"), *last))
    seen = []
    with pytest.raises(ProviderError) as error:
        async for out in provider(server).stream([Message("user", "a")], [], GenOptions()):
            seen.append(out)
    assert error.value.kind is kind
    assert seen == [TextDelta("Mer")]
    assert len(server.requests) == 1


class Body(httpx2.AsyncByteStream):
    """İlk parçadan sonra ya sonsuza dek bekler ya da kopar."""

    def __init__(self, first, error=None):
        self.first, self.error, self.closed = first, error, False

    async def __aiter__(self):
        yield self.first
        if self.error:
            raise self.error
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def streaming(body):
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=body)


FIRST = sse(created(), start(0, type="model_output"), delta(0, "text", text="Mer"))


async def test_cancellation_closes_connection():
    body = Body(FIRST)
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
    server = Server(streaming(Body(FIRST, httpx2.ReadError("koptu"))))
    assert (await failure(provider(server))).kind is ErrorKind.NETWORK
    assert len(server.requests) == 1


async def test_model_list_keeps_chat_models():
    names = ["gemini-helium", "gemini-embedding-2", "gemini-3-pro-image", "gemini-live-3", "gemini-3-tts"]
    models = [{"name": f"models/{n}", "displayName": n.title(), "inputTokenLimit": 5} for n in names]
    client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={"models": models}))
    )
    found = await GeminiProvider("", KEY, http_client=client).list_models()
    assert found == [ModelInfo("gemini-helium", "Gemini-Helium", 5)]


async def test_invalid_key_while_listing():
    body = {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}}
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _: httpx2.Response(400, json=body)))
    with pytest.raises(ProviderError) as error:
        await GeminiProvider("", KEY, http_client=client).list_models()
    assert error.value.kind is ErrorKind.AUTH
