"""The model client sends one request per call, keeps the key safe and never guesses."""

import gzip
import json
import socket
import threading
import time
import traceback
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from janus_agents import llm
from janus_agents.llm import AskError, Client, CutOff, Paused, Reply, SetupError

KEY = "sk-test-not-a-real-key"
KEYS = {"OPENROUTER_API_KEY": KEY, "GROQ_API_KEY": KEY}


def answer(text="fine", **changes) -> dict:
    choice = {"message": {"content": text}, "finish_reason": "stop"} | changes
    usage = {"prompt_tokens": 5, "completion_tokens": 2}
    return {"model": "used/model", "choices": [choice], "usage": usage}


class Service:
    """Stands in for OpenRouter or Groq."""

    def __init__(self, reply, name="nemotron", **changes) -> None:
        self.reply, self.requests, self.slept = reply, [], []
        model = llm.load(name, KEYS)
        self.client = Client(
            llm.Model(**vars(model) | changes),
            httpx.MockTransport(self.handle),
            llm.Pace(self.slept.append),
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        if isinstance(self.reply, httpx.Response):
            return self.reply
        return httpx.Response(200, content=json.dumps(self.reply))

    def fails(self, kind, match=None) -> Exception:
        with pytest.raises(kind, match=match) as caught:
            self.client.ask("system", "question")
        assert KEY not in "".join(traceback.format_exception(caught.value))
        assert len(self.requests) == 1  # never a second request that nobody counts
        return caught.value


def test_a_question_is_sent_and_the_reply_comes_back():
    service = Service(answer("नमस्ते\n"))
    assert service.client.ask("be brief", "q é") == Reply("नमस्ते\n", "used/model", 5, 2)
    [request] = service.requests
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["model"] == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "q é"},
    ]
    assert (body["max_tokens"], body["temperature"]) == (32000, 0)
    assert request.headers["accept-encoding"] == "identity"


def test_a_service_that_sends_the_key_back():
    body = answer(f"it is {KEY}") | {"model": KEY}
    reply = Service(body).client.ask("s", "q")
    assert (reply.text, reply.model) == ("it is [key]", "[key]")
    Service(answer(finish_reason=KEY)).fails(AskError, r"\[key\]")
    Service({"error": {"message": "x" * 190 + KEY}}).fails(AskError)


def test_a_question_with_broken_letters_can_be_sent():
    service = Service(answer())
    assert service.client.ask("s", "\ud800").text == "fine"


# Failures


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError(KEY), httpx.ReadTimeout(KEY), httpx.RemoteProtocolError(KEY)],
)
def test_no_answer_can_be_tried_again(error):
    Service(error).fails(AskError, "no answer")


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, SetupError), (401, SetupError), (402, SetupError), (403, SetupError),
        (404, SetupError), (413, SetupError), (302, SetupError), (204, SetupError),
        (408, AskError), (409, AskError), (425, AskError), (498, AskError),
        (499, AskError), (500, AskError), (502, AskError), (503, AskError),
    ],
)  # fmt: skip
def test_each_status_has_its_kind_of_error(status, kind):
    body = {"error": {"message": f"bad\x1b[2J {KEY}"}}
    error = Service(httpx.Response(status, json=body)).fails(kind, f"error {status}")
    assert "[key]" in str(error)
    assert "\x1b" not in str(error)


def test_a_redirect_is_not_followed():
    away = httpx.Response(307, headers={"location": "https://evil.example/"})
    Service(away).fails(SetupError)


@pytest.mark.parametrize(
    ("headers", "wait"),
    [
        ({"retry-after": "7"}, 7), ({}, 30), ({"retry-after": "soon"}, 30),
        ({"retry-after": "nan"}, 30), ({"retry-after": "-5"}, 1),
        ({"x-ratelimit-reset": "nan"}, 30), ({"x-ratelimit-reset": "0"}, 1),
    ],
)  # fmt: skip
def test_a_short_limit_says_how_long_to_wait(headers, wait):
    reply = httpx.Response(429, headers=headers, json={})
    assert Service(reply).fails(AskError, "429").wait == wait


def test_the_daily_limit_pauses():
    reset = datetime.now(UTC) + timedelta(hours=5)
    headers = {"x-ratelimit-reset": str(int(reset.timestamp() * 1000))}
    error = Service(httpx.Response(429, headers=headers, json={})).fails(Paused)
    assert abs(error.until - reset) < timedelta(seconds=5)
    for value in ("121", "3600", "1e300", "inf", format_datetime(reset)):
        reply = httpx.Response(429, headers={"retry-after": value}, json={})
        until = Service(reply).fails(Paused, "Go on after").until
        assert until < datetime.now(UTC) + timedelta(days=1, seconds=5)


@pytest.mark.parametrize("status", [429, 200])
def test_the_daily_limit_can_be_inside_the_answer(status):
    reset = datetime.now(UTC) + timedelta(hours=5)
    inside = {"X-RateLimit-Reset": str(int(reset.timestamp() * 1000))}
    error = {"code": 429, "message": "a day", "metadata": {"headers": inside}}
    reply = httpx.Response(status, headers={"retry-after": "x"}, json={"error": error})
    assert abs(Service(reply).fails(Paused).until - reset) < timedelta(seconds=5)


@pytest.mark.parametrize("metadata", [None, 5, {"headers": 5}, {"headers": {"a": 1}}])
def test_strange_details_of_a_limit(metadata):
    reply = httpx.Response(429, json={"error": {"metadata": metadata}})
    assert Service(reply).fails(AskError).wait == 30


@pytest.mark.parametrize(
    ("status", "kind"), [(401, SetupError), (429, Paused), (200, AskError)]
)
def test_a_status_counts_even_if_the_rest_is_broken(status, kind):
    def parts():
        yield b"{"
        raise httpx.ReadError("gone")

    headers = {"retry-after": "9999"}
    Service(httpx.Response(status, headers=headers, content=parts())).fails(kind)


@pytest.mark.parametrize(
    "reason", ["error", "content_filter", "tool_calls", None, "LENGTH", 5, "\x1b[2J"]
)
def test_only_a_finished_reply_counts(reason):
    error = Service(answer("half", finish_reason=reason)).fails(
        AskError, "not finished"
    )
    assert "\x1b" not in str(error)


@pytest.mark.parametrize("code", [0, -1, 200, "x", None, 1e999, [], 10**40])
def test_a_strange_code_inside_an_answer_can_be_tried_again(code):
    text = json.dumps({"error": {"code": code, "message": "m" * 9999}})
    error = Service(httpx.Response(200, content=text)).fails(AskError, "error 500")
    assert len(str(error)) <= 500


@pytest.mark.parametrize(
    ("body", "kind", "message"),
    [
        ({"error": {"code": 502, "message": "upstream"}}, AskError, "upstream"),
        ({"error": {"code": 401, "message": "no"}}, SetupError, "error 401"),
        ({"error": "odd"}, AskError, "odd"),
        ({"error": {"code": "x", "message": 5}}, AskError, "no details"),
        (
            answer("half", error={"code": 500, "message": "stopped"}),
            AskError,
            "stopped",
        ),
        (answer(message={"content": "x", "error": "bad"}), AskError, "bad"),
        ({"error": {"code": "401"}}, SetupError, "error 401"),
        (answer("half", finish_reason="length"), CutOff, "cut off"),
        (answer(""), AskError, "empty"),
        (answer(" \n"), AskError, "empty"),
        (answer(None), AskError, "empty"),
        (answer([{"type": "text"}]), AskError, "empty"),
        (answer(message=None), AskError, "expected form"),
        ({"choices": []}, AskError, "expected form"),
        ({"choices": {"a": 1}}, AskError, "expected form"),
        ({"choices": ["x"]}, AskError, "expected form"),
        ([], AskError, "expected form"),
        (None, AskError, "expected form"),
    ],
)
def test_an_answer_that_is_not_usable_is_an_error(body, kind, message):
    Service(body).fails(kind, message)


@pytest.mark.parametrize("raw", [b"", b"<html>", b"[" * 100_000, b"\xff\xfe"])
def test_an_answer_that_is_not_json(raw):
    Service(httpx.Response(200, content=raw)).fails(AskError, "expected form")
    Service(httpx.Response(500, content=raw)).fails(AskError, "no details")


def test_strange_details_do_no_harm():
    for usage in ({"prompt_tokens": "many"}, 5, None):
        reply = Service(answer("fine") | {"usage": usage}).client.ask("s", "q")
        assert (reply.tokens_in, reply.tokens_out) == (None, None)
    for model in (None, ""):
        reply = Service(answer("fine") | {"model": model}).client.ask("s", "q")
        assert reply.model == "nvidia/nemotron-3-ultra-550b-a55b:free"
    reply = Service(answer("fine") | {"model": "a\n\x1b\ud800b"}).client.ask("s", "q")
    assert reply.model == "a   b"


def test_a_huge_answer_is_not_read_to_its_end(monkeypatch):
    monkeypatch.setattr(llm, "LARGEST_REPLY", 1000)
    read = []

    def parts():
        for _ in range(100):
            read.append(1)
            yield b"x" * 100

    Service(httpx.Response(200, content=parts())).fails(AskError, "too large")
    assert len(read) < 20


def test_an_answer_that_trickles_in_is_given_up():
    def parts():
        for _ in range(100):
            time.sleep(0.02)
            yield b" "

    began = time.monotonic()
    slow = Service(httpx.Response(200, content=parts()), seconds=0.1)
    slow.fails(AskError, "too long")
    assert time.monotonic() - began < 1


def test_a_compressed_reply_is_refused():
    packed = gzip.compress(json.dumps(answer()).encode())
    headers = {"content-encoding": "gzip"}

    def parts():
        yield packed

    reply = httpx.Response(200, headers=headers, content=parts())
    Service(reply).fails(AskError, "compressed")


# A real connection to a service on this computer that behaves badly


def drip(connection, first: bytes, again: bytes, done: threading.Event) -> None:
    connection.sendall(first)
    while not done.wait(0.05):
        connection.sendall(again)


OK = b"HTTP/1.1 200 OK\r\n"
CHUNKED = OK + b"Transfer-Encoding: chunked\r\n\r\n"


@pytest.mark.parametrize(
    ("first", "again"),
    [
        (b"", b""),  # silence
        (OK + b"X-A: ", b"a"),
        (b"", b"HTTP/1.1 103 Early Hints\r\n\r\n"),
        (CHUNKED + b"5;", b"a"),
        (CHUNKED, b"1\r\n \r\n"),
        (OK + b"Content-Length: 999\r\n\r\n", b" "),
    ],
)
def test_a_call_always_comes_back(first, again, monkeypatch):
    # A proxy from this computer must not be used. This one does not exist.
    for name in ("HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    connections, done = [], threading.Event()

    def serve() -> None:
        with suppress(OSError):
            while True:
                connection, _ = server.accept()
                with connection, suppress(OSError):
                    connections.append(connection.recv(65536))
                    drip(connection, first, again, done)

    with socket.create_server(("127.0.0.1", 0)) as server:
        service = threading.Thread(target=serve, daemon=True)
        service.start()
        url = f"http://127.0.0.1:{server.getsockname()[1]}/"
        model = llm.Model(**vars(llm.load("glm", KEYS)) | {"url": url, "seconds": 2})
        began = time.monotonic()
        try:
            with pytest.raises(AskError, match="too long|no answer"):
                Client(model, pace=llm.Pace()).ask("s", "q")
            assert time.monotonic() - began < 6
            time.sleep(0.2)  # a second request would show up now
            assert len(connections) == 1
        finally:  # leave nothing running that could disturb another test
            done.set()
    service.join(5)
    assert not service.is_alive()


def test_all_models_of_a_service_share_its_pace():
    slept = []
    pace = llm.Pace(slept.append)
    for name in ("nemotron", "glm", "qwen", "intellect"):
        pace.wait(llm.load(name, KEYS))
    assert [round(wait) for wait in slept] == [0, 3, 0, 6]


def test_requests_are_spread_over_the_minute():
    service = Service(answer(), name="qwen")
    for _ in range(3):
        service.client.ask("s", "q")
    assert [round(wait) for wait in service.slept] == [0, 6, 12]


# Settings and keys


def test_every_model_in_the_config_can_be_loaded():
    models = [llm.load(n, KEYS) for n in ("nemotron", "glm", "intellect", "qwen")]
    assert KEY not in repr(models)
    assert [model.per_minute for model in models] == [20, 20, 20, 10]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            ("nemotron-3-ultra-550b-a55b:free", "nemotron-3-ultra-550b-a55b"),
            "not a free",
        ),
        (("https://openrouter", "http://openrouter"), "not the safe address"),
        (
            ("https://openrouter.ai", "https://openrouter.ai.evil.example"),
            "not the safe",
        ),
        (
            ("https://openrouter.ai", "https://openrouter.ai@evil.example"),
            "not the safe",
        ),
        (('"openrouter"', '"other"'), "not usable"),
        (("per_minute = 20", "per_minute = 0"), "strange limit"),
        (("seconds = 600", "seconds = 999999"), "strange limit"),
        (("max_tokens = 32000", 'max_tokens = "many"'), "not usable"),
        (("[models.nemotron]", "[models.nemotron"), "not usable"),
    ],
)
def test_a_config_that_could_cost_money_or_leak_the_key_is_refused(
    tmp_path, change, message
):
    config = tmp_path / "llm.toml"
    config.write_text(llm.CONFIG.read_text("utf-8").replace(*change), "utf-8")
    with pytest.raises(SetupError, match=message):
        llm.load("nemotron", KEYS, config)


@pytest.mark.parametrize("key", ["", "two words", "नम", "a\nb"])
def test_a_missing_or_broken_key_is_explained_but_not_shown(key):
    with pytest.raises(SetupError, match="OPENROUTER_API_KEY") as caught:
        llm.load("nemotron", {"OPENROUTER_API_KEY": key})
    assert not key or key not in str(caught.value)


def test_an_unknown_model_is_refused():
    with pytest.raises(SetupError, match="Known: nemotron"):
        llm.load("gpt", KEYS)


def test_keys_are_read_from_a_file(tmp_path):
    path = tmp_path / ".env"
    assert llm.read_env(path) == {}
    path.write_text("\ufeff# A=1\nB = 'two' \n\nC=x=y\nnothing\n", "utf-8")
    assert llm.read_env(path) == {"B": "two", "C": "x=y"}


def test_a_file_in_another_encoding_is_explained_but_not_shown(tmp_path):
    (tmp_path / ".env").write_text(f"GROQ_API_KEY={KEY}", "utf-16")
    with pytest.raises(SetupError, match="saved as UTF-8") as caught:
        llm.read_env(tmp_path / ".env")
    assert caught.value.__context__ is None


def test_the_check_command_reports_each_model(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(f"OPENROUTER_API_KEY={KEY}\n", "utf-8")

    def ask(self, system, question):
        if self._model.name == "intellect":
            raise Paused("used up मॉडल", datetime.now(UTC))
        return Reply("OK\x1b[2J नमस्ते", "used/model", 1, 1)

    monkeypatch.setattr(Client, "ask", ask)
    assert llm.main([]) == 1
    printed = capsys.readouterr().out
    assert printed.count("works") == 2 and printed.isascii()
    assert "intellect: failed. used up" in printed
    assert "qwen: failed. GROQ_API_KEY is missing" in printed
    assert KEY not in printed and "\x1b" not in printed
    assert llm.main(["glm"]) == 0
