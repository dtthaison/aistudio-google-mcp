"""Signed-in HTTP access to notebook.google.com with a profile's saved cookies."""

from __future__ import annotations

import asyncio
import os
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from aistudio._auth.session import Session
from aistudio._notebooklm import wire
from aistudio._notebooklm.wire import Rpc
from aistudio.exceptions import (
    AuthError,
    NetworkError,
    RateLimitError,
    SchemaDriftError,
    ServerError,
    ValidationError,
)

_LOGIN_HINT = 'run "aistudio login"'
_APP_HOSTS = frozenset({wire.HOST, "notebooklm.google.com"})
# Where media links and their redirects may go: the cookies are only ever sent to google.com.
_MEDIA_HOSTS = ("google.com", "googleusercontent.com", "googleapis.com", "googlevideo.com",
                "gvt1.com")
_USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36")
_CHUNK = 1 << 16
_ATTEMPTS = 3


def _host_ok(host: str, suffixes: tuple[str, ...]) -> bool:
    return any(host == s or host.endswith("." + s) for s in suffixes)


def _jar(session: Session) -> httpx.Cookies:
    """The saved cookies with their own domains, so a redirect never leaks them elsewhere."""
    jar = httpx.Cookies()
    now = time.time()
    for c in session.cookies:
        expires = c.get("expires", -1)
        if expires not in (-1, None) and expires < now:
            continue
        jar.set(c["name"], c["value"], domain=c["domain"], path=c.get("path") or "/")
    return jar


async def _check_redirect(request: httpx.Request) -> None:
    host = request.url.host.lower()
    if request.url.scheme != "https" or not _host_ok(host, _MEDIA_HOSTS):
        raise ValidationError(f"refusing to follow a link to {request.url.scheme}://{host}")


class NotebookClient:
    """One page session: the page's token is read on the first call and refreshed once if the
    server stops accepting it."""

    def __init__(self, session: Session, *, reload: Callable[[], Session] | None = None,
                 client: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._session = session
        self._reload = reload
        self._owns_client = client is None
        self._http = client or httpx.AsyncClient(
            cookies=_jar(session), timeout=httpx.Timeout(60.0, read=180.0),
            headers={"User-Agent": _USER_AGENT}, follow_redirects=False,
            event_hooks={"request": [_check_redirect]})
        self._sleep = sleep
        self._token: str | None = None
        self._sid = ""
        self._build = ""
        self._reqid = 100000

    async def __aenter__(self) -> NotebookClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._http.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            raise NetworkError(f"{type(exc).__name__}: {exc}") from exc

    async def _open(self) -> str:
        """Load the app page and read the token every request must carry."""
        response = await self._send("GET", f"{wire.BASE_URL}/?authuser={self._session.authuser}",
                                    follow_redirects=True)
        host = response.url.host.lower()
        if host not in _APP_HOSTS:
            if host == "accounts.google.com":
                raise wire.SignedOutError("Google asked to sign in again for NotebookLM",
                                          hint=_LOGIN_HINT)
            raise AuthError(f"NotebookLM sent this account to {host} instead of the app",
                            hint=f"open {wire.BASE_URL} in this account's browser to see why")
        if response.status_code >= 400:
            raise wire.http_error("page", response.status_code)
        token = wire.page_field(response.text, "SNlM0e")
        if token is None:
            raise wire.SignedOutError("NotebookLM opened signed out for this account",
                                      hint=_LOGIN_HINT)
        self._token = token
        self._sid = wire.page_field(response.text, "FdrFJe") or ""
        self._build = wire.page_field(response.text, "cfb2h") or ""
        return token

    async def _sign_in_again(self, stage: int) -> int | None:
        """Google changes a session's cookies while a long wait runs. Read the page again (stage
        1), then with the cookies saved on disk, which a browser may have renewed (stage 2).
        Returns the stage that worked, or None when there is nothing left to try."""
        while stage < 2:
            stage += 1
            if stage == 2:
                if self._reload is None:
                    break
                self._session = self._reload()
                self._http.cookies = _jar(self._session)
            try:
                await self._open()
            except wire.SignedOutError:
                continue
            return stage
        return None

    async def _ready(self) -> int:
        """Open the page before a change, so that a failure here is not a lost reply. Returns the
        stage of ``_sign_in_again`` it took."""
        if self._token is not None:
            return 0
        try:
            await self._open()
        except wire.SignedOutError:
            stage = await self._sign_in_again(1)
            if stage is None:
                raise
            return stage
        return 0

    def _query(self, **extra: str) -> str:
        params = {**extra, "hl": "en", "rt": "c"}
        if self._sid:
            params["f.sid"] = self._sid
        if self._build:
            params["bl"] = self._build
        if self._session.authuser:
            params["authuser"] = str(self._session.authuser)
        return urlencode(params)

    async def _post(self, what: str, url: Callable[[], str], body: Callable[[str], str],
                    timeout: float | None) -> str:
        for fresh in (False, True):
            token = self._token
            if token is None or fresh:
                token = await self._open()
            response = await self._send(
                "POST", url(), content=body(token).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                         "Origin": wire.BASE_URL, "Referer": f"{wire.BASE_URL}/",
                         "X-Same-Domain": "1"},
                **({"timeout": timeout} if timeout else {}))
            # A refused token means nothing was done, so one more send is safe.
            if response.status_code in (400, 401, 403) and not fresh:
                continue
            if response.status_code != 200:
                raise wire.http_error(what, response.status_code)
            return response.text
        raise AssertionError("unreachable")

    async def call(self, rpc: Rpc, params: list[Any], *, notebook: str | None = None,
                   retry: bool = False, timeout: float | None = None) -> Any:
        """Run one RPC. Only a read passes ``retry``: a change whose reply was lost may have been
        made, so it is never sent twice."""
        path = f"/notebook/{notebook}" if notebook else "/"
        what = rpc.name.lower().replace("_", " ")
        stage: int | None = 0 if retry else await self._ready()
        attempt = 0
        while True:
            attempt += 1
            try:
                text = await self._post(
                    what, lambda: f"{wire.BATCH_URL}?"
                    f"{self._query(rpcids=rpc.value, **{'source-path': path})}",
                    lambda token: wire.batch_body(rpc, params, token), timeout)
                return wire.unwrap(rpc, text)
            except wire.SignedOutError:  # nothing was done, so it is safe to send it again
                stage = await self._sign_in_again(stage or 0)
                if stage is None:
                    raise
            except SchemaDriftError as exc:
                if not retry:
                    exc.hint = wire.MAYBE_DONE
                raise
            except (NetworkError, ServerError, RateLimitError) as exc:
                if not retry or attempt >= _ATTEMPTS:
                    if not retry and not isinstance(exc, RateLimitError):
                        exc.hint = wire.MAYBE_DONE
                    raise
                await self._sleep(attempt)

    async def chat(self, params: list[Any]) -> str:
        """The whole streamed reply to one question."""
        self._reqid += 100000
        await self._ready()
        try:
            return await self._post(
                "chat", lambda: f"{wire.CHAT_URL}?{self._query(_reqid=str(self._reqid))}",
                lambda token: wire.chat_body(params, token), 300.0)
        except (NetworkError, ServerError) as exc:
            exc.hint = ("the question may have been answered: look at \"aistudio notebooklm "
                        "history NOTEBOOK\" before asking again")
            raise

    async def download(self, url: str, dest: Path, *, limit: int | None = None,
                       page: bool = False) -> str:
        """Save a media link to ``dest`` (never half a file) and return its content type.
        ``page`` says the file itself is a web page."""
        if urlparse(url).scheme != "https":
            raise ValidationError("refusing to download over an unencrypted link")
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part")
        part = Path(name)
        try:
            with os.fdopen(fd, "wb") as fh:
                async with self._http.stream("GET", url, follow_redirects=True) as response:
                    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if response.url.host == "accounts.google.com":
                        raise AuthError("Google asked to sign in again for this file",
                                        hint=_LOGIN_HINT)
                    if response.status_code != 200:
                        raise wire.http_error("download", response.status_code)
                    if kind == "text/html" and not page:
                        raise ServerError("the file link answered with a web page, not the file",
                                          hint="re-run; the item may still be getting ready")
                    size = 0
                    async for chunk in response.aiter_bytes(_CHUNK):
                        size += len(chunk)
                        if limit is not None and size > limit:
                            raise ValidationError(f"the file is over {limit // (1 << 20)} MB")
                        fh.write(chunk)
            if not size:
                raise ServerError("the file link answered with an empty file")
            os.replace(part, dest)
        except httpx.TransportError as exc:
            raise NetworkError(f"{type(exc).__name__}: {exc}") from exc
        finally:
            part.unlink(missing_ok=True)
        return kind

    async def upload(self, path: Path, *, notebook: str, source_id: str, filename: str,
                     content_type: str) -> None:
        """Send a file's bytes for a source that ADD_SOURCE_FILE has registered."""
        size = path.stat().st_size
        common = {"Origin": wire.BASE_URL, "Referer": f"{wire.BASE_URL}/",
                  "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                  "x-goog-authuser": str(self._session.authuser)}
        start = await self._send(
            "POST", f"{wire.UPLOAD_URL}?authuser={self._session.authuser}",
            headers={**common, "x-goog-upload-command": "start",
                     "x-goog-upload-protocol": "resumable",
                     "x-goog-upload-header-content-length": str(size),
                     "x-goog-upload-header-content-type": content_type},
            json={"PROJECT_ID": notebook, "SOURCE_NAME": filename, "SOURCE_ID": source_id})
        if start.status_code != 200:
            raise wire.http_error("upload", start.status_code)
        target = start.headers.get("x-goog-upload-url", "")
        parsed = urlparse(target)
        if parsed.scheme != "https" or not _host_ok((parsed.hostname or "").lower(),
                                                    ("google.com", "googleapis.com")):
            raise SchemaDriftError("upload", (), "an upload address")

        async def chunks() -> AsyncIterator[bytes]:
            with path.open("rb") as fh:
                while data := await asyncio.to_thread(fh.read, _CHUNK):
                    yield data

        done = await self._send(
            "POST", target, content=chunks(), timeout=httpx.Timeout(60.0, read=600.0, write=600.0),
            headers={**common, "Content-Length": str(size), "x-goog-upload-offset": "0",
                     "x-goog-upload-command": "upload, finalize"})
        if done.status_code != 200:
            raise wire.http_error("upload", done.status_code)

