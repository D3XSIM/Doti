from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from doti.core.messages import Image, Message, ToolCall
from doti.engine.catalog import EngineError
from doti.providers import local
from doti.providers.base import (
    Completed,
    ErrorKind,
    GenOptions,
    ProviderError,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallStarted,
    ToolSpec,
)
from doti.providers.local import (
    ChatCompletionsProvider,
    is_private_url,
    normalize_base_url,
    parse_arguments,
)

KEY = "gizli-anahtar-123"
WRITE = ToolSpec(
    "dosya_yaz",
    "Dosya yazar",
    {
        "type": "object",
        "properties": {
            "yol": {"type": "string"},
            "satir": {"type": "integer"},
            "ustune": {"type": "boolean"},
            "etiketler": {"type": "array", "items": {"type": "string"}},
            "not": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
    },
)
ASK = [Message("user", "merhaba")]


class FakeEngine:
    def __init__(self, *, vision: bool = True, running: bool = True) -> None:
        self.model_id = "qwen3.5-9b"
        self.base_url = "http://127.0.0.1:5555/v1"
        self.api_key = KEY
        self.context_length = 32768
        self.vision = vision
        self.is_running = running
        self.starts = 0
        self.error: str = ""

    async def ensure_running(self) -> None:
        self.starts += 1
        if self.error:
            raise EngineError(self.error)

    async def enable_vision(self) -> bool:
        if self.error:
            raise EngineError(self.error)
        self.vision = True
        return True


def sse(*chunks: dict[str, Any] | str, done: bool = True) -> bytes:
    lines = [chunk if isinstance(chunk, str) else json.dumps(chunk, ensure_ascii=False) for chunk in chunks]
    if done:
        lines.append("[DONE]")
    return "".join(f"data: {line}\n\n" for line in lines).encode()


def delta(finish: str | None = None, **fields: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": fields, "finish_reason": finish}]}


def call_delta(
    index: int, *, id: str | int = "", name: str = "", arguments: str | None = None
) -> dict[str, Any]:
    function = {"name": name} if name else {}
    if arguments is not None:
        function["arguments"] = arguments
    return delta(tool_calls=[{"index": index, **({"id": id} if id else {}), "function": function}])


class Script:
    """Sıradaki yanıtı veren, gelen istekleri saklayan sahte sunucu."""

    def __init__(self, *replies: bytes | httpx.Response | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, content=reply)

    @property
    def payload(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


def engine_provider(
    handler: Callable[[httpx.Request], httpx.Response], server: FakeEngine | None = None
) -> ChatCompletionsProvider:
    return ChatCompletionsProvider(
        provider_id="yerel",
        model="qwen3.5-9b",
        server=server or FakeEngine(),
        transport=httpx.MockTransport(handler),
        retry_delay=0,
    )


def url_provider(
    handler: Callable[[httpx.Request], httpx.Response], base_url: str = "https://api.ornek.com/v1"
) -> ChatCompletionsProvider:
    return ChatCompletionsProvider(
        provider_id="uyumlu",
        model="m",
        base_url=base_url,
        api_key=KEY,
        transport=httpx.MockTransport(handler),
        retry_delay=0,
    )


async def collect(
    provider: ChatCompletionsProvider,
    messages: list[Message] | None = None,
    tools: list[ToolSpec] | None = None,
    options: GenOptions | None = None,
) -> list[StreamEvent]:
    stream = provider.stream(messages or ASK, tools or [], options or GenOptions())
    return [event async for event in stream]


async def finish(*args: Any, **kwargs: Any) -> Completed:
    last = (await collect(*args, **kwargs))[-1]
    assert isinstance(last, Completed)
    return last


async def fail(provider: ChatCompletionsProvider) -> ProviderError:
    with pytest.raises(ProviderError) as caught:
        await collect(provider)
    return caught.value


# --- akış ----------------------------------------------------------------------------------


async def test_text_thinking_and_usage() -> None:
    script = Script(
        b": ping\n\n"
        + sse(
            delta(role="assistant", content=None),
            delta(reasoning_content="düşün"),
            delta(content="Mer\u2028"),
            delta(content="haba"),
            delta("stop"),
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 4,
                    "prompt_tokens_details": {"cached_tokens": 6},
                },
                "timings": {"predicted_per_second": 42.5, "prompt_n": 4, "cache_n": 6, "predicted_n": 4},
            },
        )
    )
    provider = engine_provider(script)
    events = await collect(provider)
    assert events[:3] == [ThinkingDelta("düşün"), TextDelta("Mer\u2028"), TextDelta("haba")]
    done = events[-1]
    assert isinstance(done, Completed)
    assert (done.message.text, done.stop_reason) == ("Mer\u2028haba", "end")
    assert (done.usage.input_tokens, done.usage.output_tokens, done.usage.cached_tokens) == (10, 4, 6)
    assert provider.tokens_per_second == 42.5
    assert script.requests[0].headers["Authorization"] == f"Bearer {KEY}"


async def test_bytes_split_anywhere() -> None:
    body = sse(delta(content="ğüşıöç"), delta("stop"))

    async def one_by_one():
        for index in range(len(body)):
            yield body[index : index + 1]

    done = await finish(engine_provider(lambda _: httpx.Response(200, content=one_by_one())))
    assert done.message.text == "ğüşıöç"


async def test_tool_call_fragments_are_joined_by_index() -> None:
    script = Script(
        sse(
            call_delta(0, id="a", name="dosya_yaz", arguments=""),
            call_delta(0, arguments='{"yol": '),
            call_delta(1, id="b", name="dosya_oku", arguments='{"yol":'),
            call_delta(0, arguments='"x.txt"}'),
            call_delta(1, arguments='"y"}'),
            delta("tool_calls"),
        )
    )
    events = await collect(engine_provider(script), tools=[WRITE])
    assert events[:2] == [ToolCallStarted("dosya_yaz"), ToolCallStarted("dosya_oku")]
    done = events[-1]
    assert done.stop_reason == "tool_calls"
    assert [(call.id, call.name, call.arguments) for call in done.message.tool_calls] == [
        ("a", "dosya_yaz", {"yol": "x.txt"}),
        ("b", "dosya_oku", {"yol": "y"}),
    ]


async def test_distinct_calls_sharing_index_zero() -> None:
    script = Script(
        sse(
            call_delta(0, id="a", name="dosya_yaz", arguments='{"yol":"1"}'),
            call_delta(0, id="b", name="dosya_yaz", arguments='{"yol":"2"}'),
            delta("stop"),
        )
    )
    done = await finish(url_provider(script), tools=[WRITE])
    assert [call.arguments["yol"] for call in done.message.tool_calls] == ["1", "2"]
    assert done.stop_reason == "tool_calls"


async def test_truncated_call_is_not_repaired() -> None:
    script = Script(sse(call_delta(0, id="a", name="dosya_yaz", arguments='{"yol": "yar'), delta("length")))
    done = await finish(engine_provider(script), tools=[WRITE])
    assert done.stop_reason == "max_tokens"
    assert done.message.tool_calls[0].arguments == {}
    assert "kesildi" in (done.message.tool_calls[0].parse_error or "")


async def test_stream_cut_before_finish_is_an_error() -> None:
    error = await fail(engine_provider(Script(sse(delta(content="yar"), done=False))))
    assert error.kind is ErrorKind.NETWORK


@pytest.mark.parametrize(
    "chunk",
    [
        {"choices": ["metin"]},
        {"choices": [{"delta": "metin"}]},
        {"usage": "yok"},
        delta(tool_calls=[{"index": 0, "function": {"name": 7}}]),
        delta(tool_calls=[{"index": [1], "id": "a", "function": {"name": "oku"}}]),
        "[" * 100_000,
    ],
)
async def test_misshapen_reply_is_explained(chunk: dict[str, Any] | str) -> None:
    error = await fail(url_provider(Script(sse(chunk))))
    assert (error.kind, error.message) == (ErrorKind.SERVER, "Sunucudan anlaşılmayan bir yanıt geldi.")


async def test_harmless_oddities_do_not_stop_the_reply() -> None:
    calls = [call_delta(i, id=i + 1, name="oku", arguments="{}") for i in range(2)]  # sayı olan kimlik
    odd = {"usage": {"prompt_tokens": "12", "completion_tokens": 3}}
    done = await finish(url_provider(Script(sse(*calls, odd, delta(["tool_calls"])))))
    assert [call.id for call in done.message.tool_calls] == ["1", "2"]
    assert (done.usage.input_tokens, done.usage.output_tokens) == (12, 3)


@pytest.mark.parametrize(
    ("sent", "counted"), [(6000.0, 6000), ("7", 7), ("çok", 0), (-5, 0), (float("inf"), 0), ([1], 0)]
)
async def test_strange_token_counts_are_understood_or_ignored(sent: Any, counted: int) -> None:
    done = await finish(url_provider(Script(sse({"usage": {"prompt_tokens": sent}}, delta(["stop"])))))
    assert done.usage.input_tokens == counted


async def test_calls_sharing_an_id_are_told_apart() -> None:
    calls = [call_delta(i, id="call_0", name="oku", arguments=f'{{"yol": "{i}"}}') for i in range(2)]
    done = await finish(url_provider(Script(sse(*calls, delta("tool_calls")))))
    first, second = done.message.tool_calls
    assert first.id == "call_0" != second.id and second.arguments == {"yol": "1"}


async def test_error_inside_stream() -> None:
    body = sse(
        {"error": {"code": 400, "type": "exceed_context_size_error", "message": "too big"}}, done=False
    )
    assert (await fail(engine_provider(Script(body)))).kind is ErrorKind.CONTEXT_OVERFLOW


async def test_cancel_closes_connection() -> None:
    closed = asyncio.Event()

    async def endless():
        try:
            yield sse(delta(content="a"), done=False)
            await asyncio.sleep(60)
        finally:
            closed.set()

    provider = engine_provider(lambda _: httpx.Response(200, content=endless()))
    first = asyncio.Event()

    async def consume() -> None:
        async for _ in provider.stream(ASK, [], GenOptions()):
            first.set()

    task = asyncio.create_task(consume())
    await asyncio.wait_for(first.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(closed.wait(), 5)


# --- istek ---------------------------------------------------------------------------------

DONE = sse(delta("stop"))


async def test_options_for_engine() -> None:
    script = Script(DONE)
    options = GenOptions(max_tokens=100, thinking=False, temperature=0.2, allow_tools=False)
    await collect(engine_provider(script), tools=[WRITE], options=options)
    payload = script.payload
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["tool_choice"] == "none"
    assert payload["tools"][0]["function"]["name"] == "dosya_yaz"
    assert (payload["max_tokens"], payload["temperature"]) == (100, 0.2)
    assert payload["stream_options"] == {"include_usage": True}


async def test_engine_only_fields_are_not_sent_elsewhere() -> None:
    script = Script(DONE, DONE)
    await collect(url_provider(script), options=GenOptions(thinking=True))
    assert "chat_template_kwargs" not in script.payload
    await collect(engine_provider(script))
    assert script.payload["chat_template_kwargs"] == {"enable_thinking": True}  # varsayılan açık
    assert "tool_choice" not in script.payload


async def test_images_of_consecutive_tool_results_follow_all_of_them() -> None:
    jpeg = Image(b"\xff\xd8\xff\xe0veri", "image/png")
    script = Script(DONE)
    await collect(
        engine_provider(script),
        [
            Message("system", "a"),
            Message("system", "b"),
            Message("user", "bak"),
            Message("assistant", tool_calls=[ToolCall("ekran", {"n": 1}, "1"), ToolCall("ekran", {}, "2")]),
            Message("tool", "tamam", images=[jpeg], tool_call_id="1", tool_name="ekran"),
            Message("tool", "olmadı", tool_call_id="2", tool_name="ekran", is_error=True),
            Message("system", "sonradan"),
        ],
    )
    sent = script.payload["messages"]
    assert [message["role"] for message in sent] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "user",
        "user",
    ]
    assert sent[0]["content"] == "a\n\nb"
    assert sent[2]["tool_calls"][0]["function"] == {"name": "ekran", "arguments": '{"n": 1}'}
    assert sent[4]["content"] == "HATA: olmadı"
    assert sent[5]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


async def test_images_are_replaced_when_model_cannot_see() -> None:
    script = Script(DONE)
    provider = engine_provider(script, FakeEngine(vision=False))
    await collect(provider, [Message("user", "bak", images=[Image(b"x")])])
    assert "görüntü göremiyor" in script.payload["messages"][0]["content"]


async def test_images_are_replaced_when_restart_drops_vision() -> None:
    class RestartedBlind(FakeEngine):
        async def ensure_running(self) -> None:
            await super().ensure_running()
            self.vision = self.starts < 2

    script, server = Script(_error(503), DONE), RestartedBlind()
    await collect(engine_provider(script, server), [Message("user", "bak", images=[Image(b"x")])])
    first, second = (json.loads(request.content)["messages"][0]["content"] for request in script.requests)
    assert first[1]["type"] == "image_url"  # yeniden deneme eski isteği yollamaz
    assert "görüntü göremiyor" in second


async def test_vision_is_enabled_on_demand() -> None:
    script, server = Script(DONE), FakeEngine(vision=False)
    provider = engine_provider(script, server)
    assert await provider.enable_vision()
    await collect(provider, [Message("user", "bak", images=[Image(b"x")])])
    assert script.payload["messages"][0]["content"][1]["type"] == "image_url"
    server.error = "Bellek yetmedi."
    assert not await provider.enable_vision()
    assert await url_provider(Script()).enable_vision()


async def test_thinking_returns_only_within_current_task() -> None:
    call = call_delta(0, id="a", name="dosya_yaz", arguments="{}")
    script = Script(sse(delta(reasoning_content="plan"), call, delta("tool_calls")), DONE, DONE)
    provider = engine_provider(script)
    reply = (await finish(provider, tools=[WRITE])).message
    history = [*ASK, reply, Message("tool", "ok", tool_call_id="a")]
    await collect(provider, history)
    assert script.payload["messages"][1]["reasoning_content"] == "plan"
    await collect(provider, [*history, Message("user", "yeni")])
    assert "reasoning_content" not in script.payload["messages"][1]


# --- sızan çağrılar ------------------------------------------------------------------------

XML = (
    "<tool_call>\n<function=dosya_yaz>\n<parameter=yol>\nC:\\Yeni\\a.txt\n</parameter>\n"
    "<parameter=satir>\n12\n</parameter>\n<parameter=ustune>\nTrue\n</parameter>\n"
    '<parameter=etiketler>\n["a"]\n</parameter>\n<parameter=not>\n5\n</parameter>\n</function>\n</tool_call>'
)
HERMES = '<tool_call>\n{"name": "dosya_yaz", "arguments": {"yol": "a", "satir": 1}}\n</tool_call>'


async def leak(text: str, *, step: int = 3, tools: list[ToolSpec] | None = None, **options: Any):
    chunks = [delta(content=text[start : start + step]) for start in range(0, len(text), step)]
    events = await collect(
        engine_provider(Script(sse(*chunks, delta("stop")))),
        tools=[WRITE] if tools is None else tools,
        options=GenOptions(**options),
    )
    shown = "".join(event.text for event in events if isinstance(event, TextDelta))
    assert events[-1].message.text == shown
    return shown, events[-1]


@pytest.mark.parametrize("step", [1, 5, 1000])
async def test_stray_think_end_is_hidden_and_the_answer_is_what_follows(step: int) -> None:
    text = "Dosyayı oluşturdum.\n</think> \r\n\nDosyayı oluşturdum."
    chunks = [delta(content=text[i : i + step]) for i in range(0, len(text), step)]
    events = await collect(engine_provider(Script(sse(*chunks, delta("stop")))), tools=[WRITE])
    shown = "".join(event.text for event in events if isinstance(event, TextDelta))
    assert "think" not in shown and events[-1].message.text == "Dosyayı oluşturdum."


@pytest.mark.parametrize("step", [1, 5, 1000])
@pytest.mark.parametrize(
    "text",
    [
        "Düşünme `</think>` ile biter.",
        "```\n</think>\n```\nböyle",
        "Cevap </thi",
        "Sonra\n</think> satırı gelir.",
        "<think>\nkısa cevap\n</think>\n\nMerhaba!",
    ],
)
async def test_think_end_that_is_part_of_the_answer_stays(text: str, step: int) -> None:
    shown, _ = await leak(text, step=step)
    assert shown == text


@pytest.mark.parametrize("tail", ["\n</think>", "\n</think> ", "\n</think>\r\n"])
async def test_answer_before_a_final_think_end_is_kept(tail: str) -> None:
    text = "Sileyim mi?" + tail
    events = await collect(engine_provider(Script(sse(delta(content=text), delta("stop")))), tools=[WRITE])
    assert events[-1].message.text.strip() == "Sileyim mi?"


async def test_think_end_inside_a_leaked_call_is_written_as_it_is() -> None:
    call = XML.replace("\n5\n", "\n<think>\n\n</think>\n\nMerhaba\n")
    _, done = await leak(call)
    assert done.message.tool_calls[0].arguments["not"] == "<think>\n\n</think>\n\nMerhaba"


@pytest.mark.parametrize("step", [1, 7, 1000])
async def test_leaked_xml_call_is_recovered_and_hidden(step: int) -> None:
    shown, done = await leak(f"Yazıyorum. {XML}", step=step)
    assert shown == "Yazıyorum. "
    assert done.stop_reason == "tool_calls"
    assert done.message.tool_calls[0].arguments == {
        "yol": "C:\\Yeni\\a.txt",
        "satir": 12,
        "ustune": True,
        "etiketler": ["a"],
        "not": "5",
    }


async def test_leaked_hermes_calls_are_recovered() -> None:
    shown, done = await leak(HERMES + "\n" + HERMES.replace('"a"', '"b"'))
    assert shown == "\n"
    assert [call.arguments["yol"] for call in done.message.tool_calls] == ["a", "b"]


async def test_missing_close_tag_is_tolerated_when_call_is_complete() -> None:
    assert (await leak(XML.removesuffix("\n</tool_call>")))[1].message.tool_calls
    shown, done = await leak(XML[:60])
    assert shown == XML[:60]
    assert done.message.tool_calls == []


@pytest.mark.parametrize(
    "text",
    [
        HERMES.replace("dosya_yaz", "bilinmeyen"),
        "```\n" + HERMES + "\n```",
        "a < b ve <tool_ca",
        "<tool_call>saçma</tool_call>",
        "<tool_call><function=dosya_yaz><parameter=yol>a</function></tool_call>",
        "<tool_call><function=dosya_yaz></function><function=dosya_yaz></function></tool_call>",
    ],
)
async def test_other_text_is_left_alone(text: str) -> None:
    shown, done = await leak(text)
    assert shown == text
    assert done.message.tool_calls == []
    assert done.stop_reason == "end"


async def test_unknown_calls_stay_visible_as_text() -> None:
    assert (await leak(HERMES, tools=[]))[0] == HERMES


async def test_forbidden_call_is_hidden_but_reported() -> None:
    shown, done = await leak(HERMES, allow_tools=False)
    assert shown == ""
    assert [call.name for call in done.message.tool_calls] == ["dosya_yaz"]


async def test_leaked_copy_of_real_call_is_dropped() -> None:
    real = call_delta(0, id="a", name="dosya_yaz", arguments='{"yol": "a", "satir": 1}')
    script = Script(sse(delta(content=HERMES), real, delta("tool_calls")))
    done = await finish(engine_provider(script), tools=[WRITE])
    assert [call.id for call in done.message.tool_calls] == ["a"]


# --- argüman onarımı -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", {}),
        ('{"a": 1}', {"a": 1}),
        ('{"a": "satır\nsonu"}', {"a": "satır\nsonu"}),
        ('{"a": [1, 2,], }', {"a": [1, 2]}),
        ('{"a": {"b": "c', {"a": {"b": "c"}}),
        ('{"a": "x \\" y', {"a": 'x " y'}),
        ('{"a": "b\\\\", }', {"a": "b\\"}),
        ('{"a": "virgül, }"', {"a": "virgül, }"}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ("{'a': 'b', 'c': None, 'd': True}", {"a": "b", "c": None, "d": True}),
        ('"{\\"a\\": 1}"', {"a": 1}),
    ],
)
def test_arguments_are_repaired(raw: str, expected: dict[str, Any]) -> None:
    assert parse_arguments(raw) == (expected, None)


@pytest.mark.parametrize(
    "raw",
    [
        "[1]",
        "42",
        "merhaba",
        '{"a":',
        '{"a": 1, "b"',
        '{"p": "C:\\Users"}',
        "{'p': 'C:\\Dosya'}",
        "{1: 2}",
        '{"a": ' + "9" * 5000 + "}",
    ],
)
def test_hopeless_arguments_are_reported(raw: str) -> None:
    arguments, error = parse_arguments(raw)
    assert arguments == {}
    assert error


# --- hatalar -------------------------------------------------------------------------------


def _error(status: int, message: str = "", **fields: Any) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, **fields}})


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_error(401, f"bad key {KEY}"), ErrorKind.AUTH),
        (_error(402), ErrorKind.QUOTA),
        (_error(429, code="insufficient_quota"), ErrorKind.QUOTA),
        (_error(400, "request (9 tokens) exceeds the available context size"), ErrorKind.CONTEXT_OVERFLOW),
        (_error(400, code="context_length_exceeded"), ErrorKind.CONTEXT_OVERFLOW),
        (_error(404, "no model"), ErrorKind.BAD_REQUEST),
        (_error(422), ErrorKind.BAD_REQUEST),
        (httpx.Response(302, headers={"Location": "https://baska.com"}), ErrorKind.BAD_REQUEST),
        (httpx.Response(500, text="<html>"), ErrorKind.SERVER),
    ],
)
async def test_http_errors_are_classified(response: httpx.Response, kind: ErrorKind) -> None:
    script = Script(response)
    error = await fail(url_provider(script))
    assert error.kind is kind
    assert KEY not in error.message
    assert len(script.requests) == 1


async def test_temporary_errors_are_retried_before_first_event() -> None:
    script = Script(_error(503), httpx.ConnectError("yok"), DONE)
    assert await collect(url_provider(script))
    assert len(script.requests) == 3

    script = Script(*[_error(429)] * 3)
    assert (await fail(url_provider(script))).kind is ErrorKind.RATE_LIMIT


async def test_no_retry_after_text_started() -> None:
    async def broken():
        yield sse(delta(content="a"), done=False)
        raise httpx.ReadError("koptu")

    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=broken())

    assert (await fail(engine_provider(handler))).kind is ErrorKind.NETWORK
    assert calls == 1


async def test_engine_start_failure_is_shown() -> None:
    server = FakeEngine()
    server.error = "Bellek yetmedi."
    error = await fail(engine_provider(Script(), server))
    assert (error.kind, error.message) == (ErrorKind.SERVER, "Bellek yetmedi.")


# --- diğer uçlar ---------------------------------------------------------------------------


async def test_list_models_and_tokenize() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        return httpx.Response(200, json={"data": [{"id": "m", "max_model_len": 4096}]})

    engine = engine_provider(handler)
    assert await engine.count_tokens("merhaba") == 3
    assert [(m.id, m.context_length, m.vision) for m in await engine.list_models()] == [("m", 32768, True)]
    remote = url_provider(handler)
    assert await remote.count_tokens("merhaba") is None
    assert (await remote.list_models())[0].context_length == 4096


async def test_stopped_engine_is_not_started_for_side_requests() -> None:
    server = FakeEngine(running=False)
    provider = engine_provider(Script(), server)
    assert await provider.count_tokens("a") is None
    assert (await provider.list_models())[0].id == "qwen3.5-9b"
    assert server.starts == 0


@pytest.mark.parametrize(
    ("url", "private"),
    [
        ("http://localhost:1234", True),
        ("http://127.0.0.1", True),
        ("http://192.168.1.5:8000", True),
        ("http://[::1]:80", True),
        ("http://[::ffff:10.0.0.1]", True),
        ("http://8.8.8.8", False),
        ("http://[::ffff:8.8.8.8]", False),
        ("https://localhost.kotu.com", False),
        ("https://192.168.1.5.kotu.com", False),
        ("https://localhost@kotu.com", False),
        ("http://172.32.0.1", False),
    ],
)
def test_cloud_detection(url: str, private: bool) -> None:
    assert is_private_url(url) is private
    assert ChatCompletionsProvider.for_url(url, "m").is_cloud is not private


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("localhost:1234", "http://localhost:1234/v1"),
        (" http://localhost:1234/v1/ ", "http://localhost:1234/v1"),
        ("https://api.x.com/v1/chat/completions", "https://api.x.com/v1"),
        ("https://x.com/openai/v2", "https://x.com/openai/v2"),
        ("api.x.com", "https://api.x.com/v1"),
    ],
)
def test_base_url_is_normalized(typed: str, expected: str) -> None:
    assert normalize_base_url(typed) == expected


@pytest.mark.parametrize(
    "typed",
    ["ftp://x", "http://", "http://[bozuk", "http://x:abc", "http://x:99999", "http://x:", "http:/x:1234/v1",
     "http//x:1234/v1", "http://yerel makine:1234", "localhost;1234", "http://<IP>:1234/v1"],
)  # fmt: skip
def test_bad_address_is_explained(typed: str) -> None:
    with pytest.raises(ProviderError, match="geçersiz"):
        normalize_base_url(typed)


# --- pencere boyu, içerik reddi, parça parça içerik ------------------------------------------

MODELS = {"data": [{"id": "m", "max_model_len": 8192}]}


async def test_window_is_asked_again_when_the_server_comes_up() -> None:
    script = Script(httpx.ConnectError("yok"), httpx.Response(200, json=MODELS))
    provider = url_provider(script)
    with pytest.raises(ProviderError):
        await provider.prepare()
    await provider.prepare()
    assert provider.context_length == 8192
    await provider.prepare()
    assert len(script.requests) == 2


async def _never(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(60)
    raise AssertionError


@pytest.mark.parametrize("status", [429, 500, 503, None])
async def test_failing_model_list_is_not_asked_at_every_step(status, monkeypatch) -> None:
    monkeypatch.setattr(local, "_PREPARE_TIMEOUT", 0.05)
    script = Script(*[httpx.Response(status or 200, text="x")] * 2)
    provider = url_provider(script if status else _never)
    with pytest.raises(ProviderError):
        await provider.prepare()
    for _ in range(5):
        await provider.prepare()  # ara bitene kadar sormadan döner
    assert len(script.requests) == (1 if status else 0)
    provider._ask_after = 0.0
    with pytest.raises(ProviderError):
        await provider.prepare()


@pytest.mark.parametrize(
    ("message", "window"),
    [
        ("This model's maximum context length is 40960 tokens. However, you requested 41200", 40960),
        ("request (9000 tokens) exceeds the available context size (8192 tokens), try increasing it", 8192),
        ("the model is loaded with context length of only 4096 tokens", 4096),
        ("maximum context length is 128,000 tokens.", 128_000),
        ("maximum context length is 128 tokens", None),
        ("context_length_exceeded: 9000 tokens", None),
    ],
)
async def test_window_named_in_an_overflow_error_is_kept(message: str, window: int | None) -> None:
    provider = url_provider(Script(httpx.Response(400, json={"error": {"message": message}})))
    with pytest.raises(ProviderError) as caught:
        await collect(provider)
    assert caught.value.kind is ErrorKind.CONTEXT_OVERFLOW
    assert provider.context_length == window


async def test_server_without_a_model_list_is_asked_once() -> None:
    script = Script(httpx.Response(404, text="yok"))
    provider = url_provider(script)
    with pytest.raises(ProviderError):
        await provider.prepare()
    await provider.prepare()
    assert len(script.requests) == 1


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (
            403,
            {"code": 403, "message": "Your chosen model requires moderation and your input was flagged"},
            ErrorKind.REFUSAL,
        ),
        (
            403,
            {"code": 403, "message": "Request blocked: prompt injection patterns detected"},
            ErrorKind.REFUSAL,
        ),
        (400, {"code": "content_filter", "message": "The response was filtered"}, ErrorKind.REFUSAL),
        (403, {"code": 403, "message": "Key has no access to this model"}, ErrorKind.AUTH),
        (401, {"code": 401, "message": "User not found"}, ErrorKind.AUTH),
    ],
)
async def test_rejected_content_is_not_blamed_on_the_key(
    status: int, error: dict[str, Any], kind: ErrorKind
) -> None:
    script = Script(httpx.Response(status, json={"error": error}))
    assert (await fail(url_provider(script))).kind is kind


@pytest.mark.parametrize("tools", [[], [WRITE]])
async def test_content_sent_as_a_list_of_parts(tools: list[ToolSpec]) -> None:
    thinking = {"type": "thinking", "thinking": [{"type": "text", "text": "düş"}]}
    script = Script(
        sse(
            delta(content=[thinking]),
            delta(content=[thinking, {"type": "text", "text": "se"}, {"type": "reference", "ids": [1]}]),
            delta(content="lam"),
            delta(finish="stop"),
        )
    )
    events = await collect(url_provider(script), tools=tools)
    assert [e.text for e in events if isinstance(e, ThinkingDelta)] == ["düş", "düş"]
    assert events[-1].message.text == "selam"
