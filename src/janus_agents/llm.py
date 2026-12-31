"""Asks a model one question over the internet.

Each call sends exactly one request, because every request must be counted. Trying again
is the job of the flow. There are three ways to fail:

- AskError: trying again may help. The flow does that a few times.
- Paused: the free limit is used up. The run is not over and can go on later.
- SetupError: something must be repaired first, such as a wrong key.

Replies are untrusted text. The key is sent only to the address in llm.toml, and never
appears in an error.
"""

import json
import math
import os
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

CONFIG = Path(__file__).with_name("llm.toml")
LONGEST_WAIT = 120  # seconds. If the service asks for more, the run is paused
LARGEST_REPLY = 5_000_000  # bytes, with everything around the text
AGAIN = (408, 409, 425, 498, 499)  # besides 429 and 500 to 599
# The only services that may be used, and how a free model is recognised there. Groq has
# no such mark: its models cost nothing as long as the account has no payment method.
FREE = {"openrouter.ai": ":free", "api.groq.com": ""}


class AskError(RuntimeError):
    """The model gave no usable reply. wait: seconds before trying again."""

    def __init__(self, message: str, wait: float = 0) -> None:
        super().__init__(message)
        self.wait = wait


class CutOff(AskError):
    """The reply was too long. The same question would probably be cut off again."""


class Paused(RuntimeError):
    """The free limit is used up. Start the run again later."""

    def __init__(self, message: str, until: datetime) -> None:
        super().__init__(f"{message}. Go on after {until:%Y-%m-%d %H:%M} UTC")
        self.until = until


class SetupError(RuntimeError):
    """Trying again cannot help until someone repairs this."""


@dataclass(frozen=True)
class Model:
    name: str
    id: str
    url: str
    key: str = field(repr=False)
    per_minute: int
    max_tokens: int
    seconds: float


@dataclass(frozen=True)
class Reply:
    text: str
    model: str  # as reported by the service, which may differ from what was asked for
    tokens_in: int | None
    tokens_out: int | None


def read_env(path: Path) -> dict[str, str]:
    """NAME=value lines. Nothing in the file is ever shown."""
    if not path.exists():
        return {}
    try:
        text = path.read_text("utf-8-sig")
    except ValueError:
        text = None
    if text is None:  # outside of except, because that error contains the keys
        raise SetupError(f"{path.name} must be saved as UTF-8")
    found = {}
    for line in text.splitlines():
        name, equals, value = line.partition("=")
        if equals and not name.lstrip().startswith("#"):
            found[name.strip()] = value.strip().strip("\"'")
    return found


def load(name: str, keys: Mapping[str, str], config: Path = CONFIG) -> Model:
    """A model from the config. keys: from read_env, or os.environ."""
    try:
        settings = tomllib.loads(config.read_text("utf-8"))
        if name not in settings["models"]:
            known = ", ".join(settings["models"])
            raise SetupError(f"Unknown model: {name}. Known: {known}")
        model = settings["models"][name]
        service = settings["services"][model["service"]]
        key_name = service["key"]
        found = Model(
            name=name,
            id=str(model["id"]),
            url=str(service["url"]),
            key=keys.get(key_name, ""),
            per_minute=int(service["per_minute"]),
            max_tokens=int(model["max_tokens"]),
            seconds=float(model["seconds"]),
        )
        address = httpx.URL(found.url)
    except (OSError, ValueError, LookupError, TypeError, httpx.InvalidURL) as error:
        raise SetupError(f"{config.name} is not usable: {error!r}") from error
    if address.scheme != "https" or address.host not in FREE:
        raise SetupError(f"{found.url} is not the safe address of a known service")
    if not found.id.endswith(FREE[address.host]):
        raise SetupError(f"{found.id} is not a free model")
    if not (
        1 <= found.per_minute <= 60
        and 1 <= found.max_tokens <= 100_000
        and 1 <= found.seconds <= 900
    ):
        raise SetupError(f"{config.name} has a strange limit for {name}")
    if not found.key:
        raise SetupError(f"{key_name} is missing. Put it into the file .env")
    if not (found.key.isascii() and found.key.isprintable() and " " not in found.key):
        raise SetupError(f"{key_name} has characters that no key has")
    return found


class Pace:
    """Spreads requests over the minute, for all models of one service together."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep, self._lock = sleep, threading.Lock()
        self._next: dict[str, float] = {}

    def wait(self, model: Model) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next.get(model.url, now))
            self._next[model.url] = start + 60 / model.per_minute
        self._sleep(start - now)


PACE = Pace()


class _Exchange:
    """One request in a thread of its own, so that it can be given up at any moment."""

    def __init__(self, model: Model, body: bytes, transport) -> None:
        self._model, self._body, self._transport = model, body, transport
        self.status: int | None = None
        self.headers = httpx.Headers()
        self.raw = b""
        self.problem: str | None = "the reply took too long"
        self._thread = threading.Thread(target=self._run, daemon=True)

    def run(self, seconds: float) -> None:
        self._thread.start()
        self._thread.join(seconds)

    def _run(self) -> None:
        head = {
            "Authorization": f"Bearer {self._model.key}",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",  # so that a small reply cannot grow
        }
        end = time.monotonic() + self._model.seconds
        try:
            with (
                httpx.Client(
                    transport=self._transport,
                    timeout=httpx.Timeout(self._model.seconds, connect=15),
                    follow_redirects=False,  # the key goes to this address only
                    trust_env=False,  # no proxy or password from this computer
                ) as http,
                http.stream(
                    "POST", self._model.url, content=self._body, headers=head
                ) as response,
            ):
                self.headers, self.status = response.headers, response.status_code
                if self.headers.get("content-encoding", "identity") != "identity":
                    self.problem = "the reply is compressed, which was not asked for"
                    return
                parts, size = [], 0
                for part in response.iter_bytes():
                    parts.append(part)
                    size += len(part)
                    if size > LARGEST_REPLY:
                        self.problem = "the reply is too large"
                        return
                    if time.monotonic() > end:
                        return
                self.raw, self.problem = b"".join(parts), None
        except Exception as error:  # nobody else would see it in this thread
            self.problem = f"no answer ({type(error).__name__})"


class Client:
    """Asks one model."""

    def __init__(
        self,
        model: Model,
        transport: httpx.BaseTransport | None = None,
        pace: Pace = PACE,
    ) -> None:
        self._model, self._transport, self._pace = model, transport, pace

    @property
    def name(self) -> str:
        return self._model.name

    def ask(self, system: str, question: str) -> Reply:
        """Send one request. system: our instructions. question: may be untrusted."""
        self._pace.wait(self._model)
        body = {
            "model": self._model.id,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
            "max_tokens": self._model.max_tokens,
            "temperature": 0,
        }
        sent = _Exchange(self._model, json.dumps(body).encode(), self._transport)
        sent.run(self._model.seconds)
        status, problem = sent.status, sent.problem
        # A status that is not 200 says enough, even if the rest did not arrive.
        if problem and status in (None, 200):
            raise AskError(f"{self._model.name}: {problem}")
        try:
            # A service that sends the key back must not get it into the evidence.
            data = json.loads(sent.raw.replace(self._model.key.encode(), b"[key]"))
        except (ValueError, RecursionError):
            data = None
        if status != 200:
            raise self._problem(status, sent.headers, data)
        return self._read(data, sent.headers)

    def _read(self, data: object, headers: httpx.Headers) -> Reply:
        name = self._model.name
        if not isinstance(data, dict):
            raise AskError(f"{name}: the answer is not in the expected form")
        try:
            choice = data["choices"][0]
        except (LookupError, TypeError):
            choice = {}
        message = choice.get("message") if isinstance(choice, dict) else None
        for part in (data, choice, message):
            # Services also report errors inside an answer that looks fine.
            if isinstance(part, dict) and part.get("error"):
                raise self._problem(_code(part["error"]), headers, part)
        if not isinstance(message, dict):
            raise AskError(f"{name}: the answer is not in the expected form")
        text, reason = message.get("content"), choice.get("finish_reason")
        if reason == "length":
            raise CutOff(f"{name}: the reply was cut off, it is too long")
        if reason != "stop":
            raise AskError(f"{name}: the reply is not finished: {_clean(reason)}")
        if not isinstance(text, str) or not text.strip():
            raise AskError(f"{name}: the reply is empty")
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return Reply(
            text=text,
            model=_clean(data.get("model") or self._model.id),
            tokens_in=_number(usage.get("prompt_tokens")),
            tokens_out=_number(usage.get("completion_tokens")),
        )

    def _problem(self, status: int, headers: httpx.Headers, data: object) -> Exception:
        text = f"{self._model.name}: error {status}: {_message(data)}"
        if status == 429:
            wait = _wait(headers, data)
            if wait > LONGEST_WAIT:
                return Paused(text, datetime.now(UTC) + timedelta(seconds=wait))
            return AskError(text, wait)
        if status in AGAIN or status >= 500:
            return AskError(text)
        return SetupError(text)


def _clean(value: object) -> str:
    """Untrusted text that is safe to store in one line and to print."""
    return "".join(c if c.isprintable() else " " for c in str(value)[:2000])[:200]


def _number(value: object) -> int | None:
    return value if type(value) is int else None


def _code(error: object) -> int:
    """The status inside an error. 500 if there is none that makes sense."""
    try:
        code = int(error["code"])
    except (LookupError, TypeError, ValueError, OverflowError):
        return 500
    return code if 400 <= code <= 599 else 500


def _message(data: object) -> str:
    error = data.get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    return _clean(message) if isinstance(message, str) else "no details"


def _wait(headers: httpx.Headers, data: object) -> float:
    """Seconds until the service accepts requests again. 30 if it does not say."""
    found = [_seconds(headers.get("retry-after"))]
    try:  # OpenRouter can put the headers into the answer
        inside = {k.lower(): v for k, v in data["error"]["metadata"]["headers"].items()}
    except (LookupError, TypeError, AttributeError):
        inside = {}
    for source in (headers, inside):
        moment = _seconds(source.get("x-ratelimit-reset"))  # milliseconds since 1970
        if moment is not None:
            found.append(moment / 1000 - time.time())
    waits = [wait for wait in found if wait is not None]
    return min(max(*waits, 1), 24 * 60 * 60) if waits else 30


def _seconds(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, AttributeError, OSError):
            return None
    return None if math.isnan(number) else number


def main(names: list[str]) -> int:
    """Send one tiny question to each model, to see whether the key works."""
    failed = 0
    try:
        keys = {**os.environ, **read_env(Path(".env"))}
        known = tomllib.loads(CONFIG.read_text("utf-8"))["models"]
    except SetupError as error:
        print(error)
        return 1
    for name in names or known:
        try:
            reply = Client(load(name, keys)).ask("Answer with one word.", "Say OK.")
        except (AskError, Paused, SetupError) as error:
            failed += 1
            result = f"failed. {error}"
        else:
            result = f"works. {reply.model} said: {_clean(reply.text)[:40]}"
        # Not every Windows terminal can show every letter.
        print(f"{name}: {result}".encode("ascii", "backslashreplace").decode())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
