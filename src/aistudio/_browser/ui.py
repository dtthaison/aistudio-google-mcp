"""A narrow UI-automation interface over a Playwright page (spec §5.4 page driving).

Page drivers (BuildPage, ...) talk to ``Ui``; ``PlaywrightUi`` is the thin real implementation
and tests use a scripted fake. Generation requests carry a content-bound BotGuard token, so they
must be sent by AI Studio's own page; a minimized window is accepted, headless is not.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
import re
import sys
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar
from urllib.parse import parse_qs, unquote_plus, urlparse

from aistudio._auth.login import default_playwright_factory, launch_browser
from aistudio._auth.storage import account_info, load_state, missing_cookies, save_state
from aistudio._browser.provider import has_browser_session, load_spec, page_to_drive
from aistudio.exceptions import (
    AIStudioError,
    AuthError,
    BrowserError,
    ValidationError,
    WindowClosedError,
)
from aistudio.paths import Profile

log = logging.getLogger(__name__)
log_debug = log.debug  # for code where a local ``log`` (a ResponseLog) shadows the module's
SESSION_SAVE_TIMEOUT_S = 10.0  # reading the cookies at close; never hang the run

TYPE_LIMIT = 200  # longer text is inserted at once (typing 2 KB at 10 ms/key is slow)
VIEWPORT = {"width": 1600, "height": 1000}  # narrower hides parts of AI Studio's UI
# macOS shows a new Chrome's window while it starts, before it can be minimized: start it at
# Chrome's smallest size in a bottom corner (Chrome keeps windows on a display, so off-screen
# positions land on another monitor instead).
SMALL_WINDOW_ARGS = ("--window-size=500,375", "--window-position=0,10000")
# "Mod" is Cmd where the page runs on macOS, else Ctrl. The page decides by the platform it
# reports, which for an attached browser (ShardX on a Linux server, or a spoofed
# fingerprint) need not be this machine's; PlaywrightUi resolves it per page.
MOD_KEY = "Mod"
RUN_SHORTCUT = f"{MOD_KEY}+Enter"
RPC_MARKER = "MakerSuiteService/"
CONTROL_TIMEOUT_MS = 30_000
GOTO_TIMEOUT_MS = 60_000  # to a parsed page (DOMContentLoaded)
LOAD_GRACE_MS = 8_000  # then this long, at most, for "load"
Name = str | re.Pattern[str]


T = TypeVar("T")

def _describe(role: str, name: Name) -> str:
    return f"{role} {name.pattern if isinstance(name, re.Pattern) else repr(name)}"


@dataclass(frozen=True)
class CapturedResponse:
    method: str
    status: int
    text: str
    request_body: str


class ResponseLog(Protocol):
    async def next(self, method: str, *, timeout_s: float) -> CapturedResponse | None: ...

    def requests(self, method: str) -> list[str]:
        """Bodies of the requests the page has sent for ``method`` so far, in send order. Unlike
        a response, a request is known the moment it leaves, so it exists while a streamed reply
        is still open."""
        ...


class Ui(Protocol):
    async def goto(self, url: str) -> None: ...

    async def fill_first(self, selector: str, text: str, *, timeout_s: float = 30.0) -> None: ...

    async def press_first(self, selector: str, key: str) -> None: ...

    async def wait_enabled(self, role: str, name: Name, *, timeout_s: float = 30.0) -> None: ...

    async def click(self, role: str, name: Name, *, exact: bool = False, nth: int = 0) -> None: ...

    async def fill(self, role: str, name: Name, text: str) -> None: ...

    async def activate(self, role: str, name: Name, *, exact: bool = False,
                       nth: int = 0) -> None: ...

    async def press(self, role: str, name: Name, key: str) -> None: ...

    async def key(self, key: str) -> None: ...

    async def visible(self, role: str, name: Name, *, exact: bool = False) -> bool: ...

    async def labels(self, role: str, name: Name) -> list[str]: ...

    async def enabled(self, role: str, name: Name) -> list[bool]: ...

    async def disabled(self, role: str, name: Name, *, exact: bool = False) -> bool: ...

    async def has_text(self, text: str) -> bool: ...

    async def pause(self, ms: int) -> None: ...

    def responses(self, marker: str = ..., *, fetch_bodies: bool = False,
                  watch: tuple[str, ...] = ()
                  ) -> contextlib.AbstractAsyncContextManager[ResponseLog]:
        ...

    def refuse_requests(self, methods: tuple[str, ...], allow: Callable[[str], bool]
                        ) -> contextlib.AbstractAsyncContextManager[list[str]]:
        ...

    async def type_text(self, selector: str, text: str) -> None: ...

    async def text_of(self, selector: str) -> str: ...

    async def inner_text(self, role: str, name: Name, *, exact: bool = False,
                         nth: int = 0) -> str: ...

    async def checked(self, role: str, name: Name, *, nth: int = 0) -> bool: ...

    async def wait_for(self, selector: str, *, timeout_s: float = 30.0) -> None: ...

    def current_url(self) -> str: ...

    async def dispatch_click(self, role: str, name: Name, *, exact: bool = False) -> None: ...

    async def batch_rpc(self, rpcid: str, args_json: str) -> tuple[int, str]: ...

    async def gemini_rpc(self, rpcid: str, args_json: str) -> tuple[int, str]: ...

    async def evaluate(self, script: str, arg: Any = None) -> Any: ...

    async def music_api(self, method: str, path: str, body: Any = None, *,
                        timeout_s: float = 60.0) -> tuple[int, str]: ...

    async def choose_file(self, role: str, name: Name, path: Any) -> None: ...

    async def set_files(self, selector: str, paths: list[str],
                        types: Mapping[str, str] | None = None) -> None: ...

    async def click_selector(self, selector: str) -> None: ...

    async def count(self, selector: str) -> int: ...

    async def hover_text(self, text: str) -> None: ...

    async def click_text(self, text: str) -> None: ...

    async def dispatch_click_near(self, role: str, name: Name, text: str) -> None: ...

    async def boxes(self, selector: str) -> list[tuple[float, float, float, float]]: ...

    async def click_at(self, x: float, y: float) -> None: ...


# A Flow Music API call made by the page: the site's API takes the Supabase access token kept in
# its sb-sb-auth-token cookies (chunked, "base64-" + base64url JSON) as a Bearer header; cookies
# alone get 401 (findings "Flow Music"). No cookie: 401 without a request.
_MUSIC_API_JS = """async ([method, path, body, timeoutMs]) => {
  const jar = {}, name = 'sb-sb-auth-token';
  for (const c of document.cookie.split('; ')) {
    jar[c.slice(0, c.indexOf('='))] = decodeURIComponent(c.slice(c.indexOf('=') + 1));
  }
  let raw = '';
  for (let i = 0; jar[name + '.' + i] !== undefined; i++) raw += jar[name + '.' + i];
  if (!raw && jar[name] !== undefined) raw = jar[name];
  let token = null;
  try {
    const b64 = raw.replace(/^base64-/, '').replace(/-/g, '+').replace(/_/g, '/');
    token = JSON.parse(raw.startsWith('base64-') ? atob(b64) : raw).access_token;
  } catch (e) { token = null; }
  if (!token) return [401, ''];
  const headers = {Authorization: 'Bearer ' + token};
  if (body !== null) headers['Content-Type'] = 'application/json';
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs);
  try {
    const r = await fetch('/__api' + path, {method, headers, credentials: 'include',
      body: body === null ? undefined : JSON.stringify(body), signal: abort.signal});
    return [r.status, await r.text()];
  } catch (e) {
    return [e.name === 'AbortError' ? 408 : 0, ''];
  } finally { clearTimeout(timer); }
}"""

# Elements with a box (x, y, width, height), in page order
_BOXES_JS = """els => els.map(e => e.getBoundingClientRect())
  .filter(b => b.width > 0 && b.height > 0).map(b => [b.x, b.y, b.width, b.height])"""

# Playwright's visibility rule: a non-empty box and no visibility:hidden
_VISIBLE_LABELS_JS = """els => els.filter(e => {
  const box = e.getBoundingClientRect();
  return box.width > 0 && box.height > 0 && getComputedStyle(e).visibility !== 'hidden';
}).map(e => e.getAttribute('aria-label') || e.innerText || '')"""

_VISIBLE_TEXTS_JS = """els => els.filter(e => {
  const box = e.getBoundingClientRect();
  return box.width > 0 && box.height > 0 && getComputedStyle(e).visibility !== 'hidden';
}).map(e => e.innerText || '')"""

_BATCH_RPC_JS = """async ([rpcid, args]) => {
  const g = window.WIZ_global_data || {};
  const params = new URLSearchParams({
    rpcids: rpcid, 'source-path': location.pathname, bl: g.cfb2h || '', 'f.sid': g.FdrFJe || '',
    hl: 'en', rt: 'c'});
  const body = new URLSearchParams({'f.req': JSON.stringify([[[rpcid, args, null, 'generic']]]),
                                    at: g.SNlM0e || ''});
  const r = await fetch('/_/AiSandboxAngularFrontend/data/batchexecute?' + params, {
    method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'},
    body});
  return [r.status, await r.text()];
}"""

_GEMINI_RPC_JS = r"""async ([rpcid, args]) => {
  const g = window.WIZ_global_data || {};
  let html = null;
  const wiz = key => {
    if (g[key] !== undefined && g[key] !== null && g[key] !== '') return String(g[key]);
    if (html === null) html = document.documentElement ? document.documentElement.innerHTML : '';
    const m = new RegExp('"' + key + '":"([^"]*)"').exec(html);
    if (!m) return '';
    try { return JSON.parse('"' + m[1] + '"'); } catch (e) { return m[1]; }
  };
  const reqid = String(10000 + Math.floor(Math.random() * 90000));
  const params = new URLSearchParams({
    rpcids: rpcid, 'source-path': location.pathname, bl: wiz('cfb2h'), 'f.sid': wiz('FdrFJe'),
    hl: 'en', _reqid: reqid, rt: 'c'});
  const body = new URLSearchParams({'f.req': JSON.stringify([[[rpcid, args, null, 'generic']]]),
                                    at: wiz('SNlM0e')});
  const r = await fetch('/_/BardChatUi/data/batchexecute?' + params, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
      'X-Same-Domain': '1',
    },
    body});
  return [r.status, await r.text()];
}"""


def _where(url: str) -> str:
    """A URL for the debug log: host and path, and batchexecute's rpcids; no query or token."""
    parsed = urlparse(url)
    rpc = parse_qs(parsed.query).get("rpcids")
    return f"{parsed.netloc}{parsed.path}" + (f" rpcids={rpc[0]}" if rpc else "")


def _body_sizes(request: Any) -> str:
    """How much body a request carries, as text and as bytes (a binary body has no text)."""
    try:
        text = len(request.post_data or "")
    except Exception:  # noqa: BLE001 - a body that is not text
        text = -1
    try:
        raw = len(request.post_data_buffer or b"")
    except Exception:  # noqa: BLE001 - not every request has a buffer
        raw = -1
    return f"text={text} bytes={raw}"


_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=.]{100,}")


def _body_snippet(request: Any, limit: int = 1500) -> str:
    """A request body for the debug log: url-decoded, long tokens (reCAPTCHA, base64) replaced by
    their length, cut at ``limit`` characters."""
    try:
        text = unquote_plus(request.post_data or "")
    except Exception:  # noqa: BLE001 - a body that is not text
        return "<not text>"
    text = _LONG_TOKEN.sub(lambda m: f"<{len(m.group(0))} chars>", text)
    return text if len(text) <= limit else text[:limit] + f"... <{len(text) - limit} more chars>"


def _methods(url: str) -> list[str]:
    """The RPCs a response answers: batchexecute's ``rpcids`` (comma-separated when batched),
    else the URL's last segment."""
    parsed = urlparse(url)
    rpc = parse_qs(parsed.query).get("rpcids")
    if rpc:
        return [name for name in rpc[0].split(",") if name]
    return [parsed.path.rsplit("/", 1)[-1]]


async def _collapsed(locator: Any) -> str:
    return " ".join(((await locator.inner_text()) or "").split())


async def _aria_checked(locator: Any) -> bool:
    """aria-checked radios and native ``<input type=radio>`` alike (Flow uses both)."""
    return bool(await locator.is_checked())


def _window_closed() -> BrowserError:
    return WindowClosedError(
        "the browser window was closed before aistudio finished",
        hint="re-run and leave the (minimized) Chrome window open until aistudio is done",
    )


class _QueueLog:
    def __init__(self) -> None:
        self._queues: defaultdict[str, asyncio.Queue[CapturedResponse]] = defaultdict(
            asyncio.Queue
        )
        self._sent: defaultdict[str, list[str]] = defaultdict(list)
        self._closed = asyncio.Event()

    def put(self, response: CapturedResponse) -> None:
        self._queues[response.method].put_nowait(response)

    def put_request(self, method: str, body: str) -> None:
        self._sent[method].append(body)

    def requests(self, method: str) -> list[str]:
        return list(self._sent[method])

    def close(self) -> None:
        self._closed.set()

    async def next(self, method: str, *, timeout_s: float) -> CapturedResponse | None:
        """The next response for ``method``; None on timeout; BrowserError if the page closed."""
        queue = self._queues[method]
        if not queue.empty():
            return queue.get_nowait()
        if self._closed.is_set():
            raise _window_closed()
        getter = asyncio.ensure_future(queue.get())
        closer = asyncio.ensure_future(self._closed.wait())
        try:
            done, _ = await asyncio.wait({getter, closer}, timeout=max(timeout_s, 0),
                                         return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (getter, closer):
                if not task.done():
                    task.cancel()
        if getter in done:
            return getter.result()
        if closer in done:
            raise _window_closed()
        return None


class PlaywrightUi:
    def __init__(self, page: Any) -> None:
        self._page = page
        self._mod: str | None = None

    async def _resolve_keys(self, key: str) -> str:
        if MOD_KEY + "+" not in key:
            return key
        if self._mod is None:
            try:
                platform = str(await self._page.evaluate("navigator.platform"))
            except Exception:  # the page cannot tell: fall back to this machine
                platform = "Mac" if sys.platform == "darwin" else ""
            self._mod = "Meta" if platform.startswith("Mac") else "Control"
        return key.replace(MOD_KEY + "+", self._mod + "+")

    def raw_page(self) -> Any:
        """The Playwright page, for work on frames and downloads (Flow Tools)."""
        return self._page

    def _check_signed_in(self) -> None:
        host = urlparse(getattr(self._page, "url", "") or "").hostname or ""
        if host.startswith("accounts."):
            raise AuthError("Chrome is signed out: the site redirected to Google sign-in",
                            hint='run "aistudio login"')

    async def goto(self, url: str) -> None:
        # Flow's pages work long before "load": over a slow proxy their videos and images held it
        # past 30 s (live 2026-12-22), so "load" is waited for only briefly.
        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        except Exception as exc:  # playwright errors: timeouts, network, closed target
            raise BrowserError(f"could not open {url}: {exc}",
                               hint="check your connection and re-run") from exc
        with contextlib.suppress(Exception):  # still loading media: the callers poll for controls
            await self._page.wait_for_load_state("load", timeout=LOAD_GRACE_MS)
        self._check_signed_in()

    async def _first_visible(self, selector: str, timeout_s: float) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            self._check_signed_in()
            for element in await self._page.locator(selector).all():
                if await element.is_visible():
                    return element
            if loop.time() >= deadline:
                raise BrowserError(
                    f"The page changed or did not load: no visible {selector!r}",
                    hint="re-run; if it persists, the site's UI changed and aistudio "
                         "needs an update",
                )
            await asyncio.sleep(0.25)

    async def fill_first(self, selector: str, text: str, *, timeout_s: float = 30.0) -> None:
        element = await self._first_visible(selector, timeout_s)
        try:
            await element.fill(text)
        except Exception as exc:
            raise BrowserError(f"could not type into {selector!r}: {exc}") from exc

    async def press_first(self, selector: str, key: str) -> None:
        element = await self._first_visible(selector, 5.0)
        key = await self._resolve_keys(key)
        try:
            await element.press(key)
        except Exception as exc:
            raise BrowserError(f"could not press {key} in {selector!r}: {exc}") from exc

    async def wait_enabled(self, role: str, name: Name, *, timeout_s: float = 30.0) -> None:
        """Wait until a visible control is enabled (AI Studio disables Send while loading)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            for element in await self._page.get_by_role(role, name=name, exact=True).all():
                if await element.is_visible() and await element.is_enabled():
                    return
            if loop.time() >= deadline:
                raise BrowserError(
                    f"The page's {name!r} {role} did not become available "
                    f"within {timeout_s:.0f}s",
                    hint="re-run; if it persists, the site's UI changed",
                )
            await asyncio.sleep(0.25)

    def _role(self, role: str, name: Name, exact: bool = False) -> Any:
        return self._page.get_by_role(role, name=name, exact=exact)

    async def _act(self, role: str, name: Name, run: Callable[[], Any]) -> None:
        self._check_signed_in()
        try:
            await run()
        except Exception as exc:  # playwright timeouts: the control is missing or hidden
            raise BrowserError(
                f"The page changed or did not load: {_describe(role, name)} not found "
                f"({type(exc).__name__})",
                hint="re-run; if it persists, the site's UI changed and aistudio needs an "
                     "update",
            ) from exc

    async def click(self, role: str, name: Name, *, exact: bool = False, nth: int = 0) -> None:
        locator = self._role(role, name, exact).nth(nth)
        await self._act(role, name, lambda: locator.click(timeout=CONTROL_TIMEOUT_MS))

    async def fill(self, role: str, name: Name, text: str) -> None:
        locator = self._role(role, name).first
        await self._act(role, name, lambda: locator.fill(text, timeout=CONTROL_TIMEOUT_MS))

    async def press(self, role: str, name: Name, key: str) -> None:
        key = await self._resolve_keys(key)
        locator = self._role(role, name).first
        await self._act(role, name, lambda: locator.press(key, timeout=CONTROL_TIMEOUT_MS))

    async def activate(self, role: str, name: Name, *, exact: bool = False, nth: int = 0) -> None:
        """Focus a control and press Enter; unlike a click, a covering overlay cannot catch it."""
        locator = self._role(role, name, exact).nth(nth)
        await self._act(role, name, lambda: locator.press("Enter", timeout=CONTROL_TIMEOUT_MS))

    async def key(self, key: str) -> None:
        key = await self._resolve_keys(key)
        await self._read(lambda: self._page.keyboard.press(key))

    async def visible(self, role: str, name: Name, *, exact: bool = False) -> bool:
        locator = self._role(role, name, exact)

        async def read() -> bool:
            return await locator.count() > 0 and await locator.first.is_visible()

        return await self._read(read)

    async def has_text(self, text: str) -> bool:
        """Whether an element with exactly this text is on the page (e.g. a tile's caption)."""
        return await self._read(lambda: self._page.get_by_text(text, exact=True).count()) > 0

    async def enabled(self, role: str, name: Name) -> list[bool]:
        """For each control with exactly this name, in page order (the order ``nth`` uses):
        visible and not disabled (Flow keeps answered permission radios, aria-disabled)."""
        async def read() -> list[bool]:
            out: list[bool] = []
            for element in await self._role(role, name, True).all():
                out.append(await element.is_visible()
                           and await element.get_attribute("aria-disabled") != "true"
                           and await element.is_enabled())
            return out

        return await self._read(read)

    async def disabled(self, role: str, name: Name, *, exact: bool = False) -> bool:
        """Whether the first matching control is disabled (``disabled`` or ``aria-disabled``)."""
        locator = self._role(role, name, exact).first

        async def read() -> bool:
            return (await locator.get_attribute("aria-disabled") == "true"
                    or await locator.is_disabled())

        return await self._read(read)

    async def labels(self, role: str, name: Name) -> list[str]:
        """Visible matches' aria-label (else text), read in one step in the page: reading one
        element at a time raced with views that swap their buttons (live: the voice panel), and
        a vanished element waited out the timeout."""
        async def read() -> list[str]:
            texts = await self._role(role, name).evaluate_all(_VISIBLE_LABELS_JS)
            return [" ".join((text or "").split()) for text in texts]

        return await self._read(read)

    async def _read(self, run: Callable[[], Awaitable[T]]) -> T:
        """Run a page read; a window closed mid-read becomes a BrowserError, not a raw error."""
        try:
            return await run()
        except AIStudioError:
            raise
        except Exception as exc:  # playwright errors: a closed window, or a slow page
            if "closed" in str(exc).lower():
                raise _window_closed() from exc
            log.debug("page read failed: %s", str(exc).splitlines()[0][:300] if str(exc) else
                      type(exc).__name__)
            raise BrowserError("the page did not show what aistudio expected in time",
                               hint="re-run; if it persists, add --visible to watch it") from exc

    async def pause(self, ms: int) -> None:
        await self._page.wait_for_timeout(ms)

    async def type_text(self, selector: str, text: str) -> None:
        """Type into a rich-text editor, which ignores ``fill`` (Flow's prompt box)."""
        element = await self._first_visible(selector, 30.0)
        try:
            await element.focus()
            if len(text) > TYPE_LIMIT:  # long prompts: one input event, not one per key
                await self._page.keyboard.insert_text(text)
            else:
                await self._page.keyboard.type(text, delay=10)
        except Exception as exc:
            raise BrowserError(f"could not type into {selector!r}: {exc}") from exc

    async def text_of(self, selector: str) -> str:
        """The last visible match's text, collapsed; "" when nothing matches. Read in one step
        in the page: checking visibility, then reading the text, raced with Flow re-rendering
        the element, and the read then waited out its timeout on a node that was gone (live,
        over a remote browser's slower round trips)."""
        async def read() -> str:
            texts = await self._page.locator(selector).evaluate_all(_VISIBLE_TEXTS_JS)
            return " ".join((texts[-1] or "").split()) if texts else ""

        return await self._read(read)

    async def inner_text(self, role: str, name: Name, *, exact: bool = False,
                         nth: int = 0) -> str:
        locator = self._role(role, name, exact).nth(nth)
        return await self._read(lambda: _collapsed(locator))

    async def checked(self, role: str, name: Name, *, nth: int = 0) -> bool:
        locator = self._role(role, name).nth(nth)
        return await self._read(lambda: _aria_checked(locator))

    async def wait_for(self, selector: str, *, timeout_s: float = 30.0) -> None:
        await self._first_visible(selector, timeout_s)

    def current_url(self) -> str:
        return str(getattr(self._page, "url", "") or "")

    async def batch_rpc(self, rpcid: str, args_json: str) -> tuple[int, str]:
        """A token-less batchexecute call made by the page itself, with the page's own session:
        reads (as29s carries the links the project list leaves out) and free writes (renames,
        photo characters, stitching). Calls that need reCAPTCHA stay page-driven."""
        return await self._read(lambda: self._page.evaluate(_BATCH_RPC_JS, [rpcid, args_json]))

    async def gemini_rpc(self, rpcid: str, args_json: str) -> tuple[int, str]:
        """An in-page batchexecute call on gemini.google.com, reading WIZ tokens from
        ``window.WIZ_global_data`` or the document HTML."""
        status, text = await self._read(
            lambda: self._page.evaluate(_GEMINI_RPC_JS, [rpcid, args_json])
        )
        return int(status), str(text)

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        """Run JavaScript in the page (for DOM reads and clicks behind an overlay)."""
        return await self._read(
            lambda: (
                self._page.evaluate(script)
                if arg is None
                else self._page.evaluate(script, arg)
            )
        )

    async def music_api(self, method: str, path: str, body: Any = None, *,
                        timeout_s: float = 60.0) -> tuple[int, str]:
        """A Flow Music (flowmusic.app) API call made by the page with the site's own sign-in;
        status 408 when it ran past ``timeout_s``, 0 when the request failed."""
        status, text = await self._read(lambda: self._page.evaluate(
            _MUSIC_API_JS, [method.upper(), path, body, int(timeout_s * 1000)]))
        return int(status), str(text)

    async def dispatch_click(self, role: str, name: Name, *, exact: bool = False) -> None:
        """A click event on the control itself: some Flow controls ignore keyboard activation."""
        locator = self._role(role, name, exact).first
        await self._act(role, name, lambda: locator.dispatch_event("click",
                                                                   timeout=CONTROL_TIMEOUT_MS))

    async def click_selector(self, selector: str) -> None:
        """Click the first element matching a CSS selector, for controls with no role or name
        (Flow's timeline clips); Playwright scrolls it into view first."""
        async def run() -> None:
            await self._page.locator(f"{selector} >> visible=true").first.click(
                timeout=CONTROL_TIMEOUT_MS)

        await self._act("element", selector, run)

    async def count(self, selector: str) -> int:
        """How many visible elements match a CSS selector."""
        return await self._read(
            lambda: self._page.locator(f"{selector} >> visible=true").count())

    async def boxes(self, selector: str) -> list[tuple[float, float, float, float]]:
        """Page boxes (x, y, width, height) of the elements matching a CSS selector, read in
        one step; elements without a box are left out."""
        found = await self._read(lambda: self._page.locator(selector).evaluate_all(_BOXES_JS))
        return [(float(x), float(y), float(w), float(h)) for x, y, w, h in found]

    async def click_at(self, x: float, y: float) -> None:
        """A real mouse click at a page point (Flow's timeline ruler has no element per
        moment)."""
        await self._act("point", f"{x:.0f},{y:.0f}", lambda: self._page.mouse.click(x, y))

    async def set_files(self, selector: str, paths: list[str],
                        types: Mapping[str, str] | None = None) -> None:
        """Give a page's file input these files (AI Studio's upload input; no chooser needed).
        ``types`` relabels files by suffix: Playwright guesses from the name, so .mp4/.webm audio
        reach the page as video/*, which AI Studio's audio input refuses."""
        files: Any = paths
        if types and any(Path(p).suffix.lower() in types for p in paths):
            if len(paths) > 1:  # the others would only get a guessed type
                raise ValueError("relabelling file types supports one file at a time")
            files = []
            for p in paths:
                try:
                    data = await asyncio.to_thread(Path(p).read_bytes)
                except OSError as exc:
                    raise ValidationError(f"cannot read {p}: {exc.strerror or exc}",
                                          hint="nothing was sent") from exc
                files.append({"name": Path(p).name,
                              "mimeType": types.get(Path(p).suffix.lower())
                              or mimetypes.guess_type(p)[0] or "application/octet-stream",
                              "buffer": data})

        async def run() -> None:
            await self._page.locator(selector).first.set_input_files(
                files, timeout=CONTROL_TIMEOUT_MS)

        await self._act("file input", selector, run)

    async def choose_file(self, role: str, name: Name, path: Any) -> None:
        """Answer the file chooser that clicking this control opens (Flow's Upload media)."""
        locator = self._role(role, name).first

        async def run() -> None:
            async with self._page.expect_file_chooser(timeout=CONTROL_TIMEOUT_MS) as chooser:
                await locator.dispatch_event("click")
            await (await chooser.value).set_files(str(path))

        await self._act(role, name, run)

    async def _tile_point(self, text: str, dx: float, dy: float) -> tuple[float, float]:
        caption = self._page.get_by_text(text, exact=True).first
        # A tile below the window has a box too, but the mouse cannot reach it (live).
        await caption.scroll_into_view_if_needed(timeout=CONTROL_TIMEOUT_MS)
        box = await caption.bounding_box(timeout=CONTROL_TIMEOUT_MS)
        if box is None:
            raise RuntimeError(f"{text!r} is not on screen")
        return box["x"] + dx, box["y"] + dy

    async def hover_text(self, text: str) -> None:
        """Hover the media tile captioned ``text`` (its image sits above the caption)."""
        async def run() -> None:
            await self._page.mouse.move(*await self._tile_point(text, 20, -100))

        await self._act("text", text, run)

    async def click_text(self, text: str) -> None:
        """A real mouse click on the media tile captioned ``text`` (opens Flow's editor)."""
        async def run() -> None:
            await self._page.mouse.click(*await self._tile_point(text, 60, -120))

        await self._act("text", text, run)

    async def dispatch_click_near(self, role: str, name: Name, text: str) -> None:
        """Click the control inside the tile captioned exactly ``text`` (the tile's own ⋮)."""
        caption = self._page.get_by_text(text, exact=True).first
        control = self._page.get_by_role(role, name=name, exact=True)
        # The nearest box holding that control (ancestors come in document order, so the last).
        # Not the nearest box with any labelled button: Flow's caption is one now (2026-11, live).
        tile = caption.locator("xpath=ancestor::*").filter(has=control).last

        async def run() -> None:
            await tile.get_by_role(role, name=name, exact=True).first.dispatch_event(
                "click", timeout=CONTROL_TIMEOUT_MS)

        await self._act(role, name, run)

    @contextlib.asynccontextmanager
    async def responses(self, marker: str = RPC_MARKER, *, fetch_bodies: bool = False,
                        watch: tuple[str, ...] = ()) -> AsyncIterator[ResponseLog]:
        """Log replies whose URL holds ``marker``. With ``fetch_bodies`` aistudio fetches them
        itself and fulfils the page with the same response: Chrome can hand a streamed reply's
        body over empty (live, 2026-11-02: 3 of 4 StreamChat replies), which loses a quote.

        ``watch``: more URL markers whose *requests* are logged (``log.requests``), never routed
        or read: a long-lived channel's reply would never end, and routing it would stall the
        page."""
        log = _QueueLog()
        pending: set[asyncio.Task[None]] = set()
        fetched: set[Any] = set()  # requests already logged from their own fetch

        def matches(url: str) -> bool:
            return marker in url

        async def fetch(route: Any) -> None:
            request = route.request
            log_debug("route: fetching %s (%s)", _where(request.url), _body_sizes(request))
            try:
                response = await route.fetch(timeout=0)  # a free image's reply can take minutes
                text = await response.text()
            except Exception as exc:  # noqa: BLE001 - let the page send it; on_response logs it
                log_debug("route: fetch of %s failed (%s: %s); the page sends it itself",
                          _where(request.url), type(exc).__name__, exc)
                with contextlib.suppress(Exception):
                    await route.continue_()
                return
            log_debug("route: fetched %s, status %s, %d chars", _where(request.url),
                      response.status, len(text))
            fetched.add(request)
            for method in _methods(request.url):
                log.put(CapturedResponse(method, response.status, text, request.post_data or ""))
            with contextlib.suppress(Exception):  # the page may have gone; the log has it
                await route.fulfill(response=response)

        async def store(response: Any) -> None:
            try:
                text = await response.text()  # a streamed response resolves when it ends
            except Exception as exc:  # noqa: BLE001 - an unreadable body is logged as empty
                log_debug("response: body of %s unreadable (%s: %s)", _where(response.url),
                          type(exc).__name__, exc)
                text = ""
            log_debug("response: body of %s ended, %d chars", _where(response.url), len(text))
            for method in _methods(response.url):
                log.put(CapturedResponse(method, response.status, text,
                                         response.request.post_data or ""))

        def watched(url: str) -> bool:
            return any(marker_ in url for marker_ in watch)

        def on_request(request: Any) -> None:
            if marker in request.url or watched(request.url):
                log_debug("request: %s %s (%s) body: %s", request.method, _where(request.url),
                          _body_sizes(request), _body_snippet(request))
                try:
                    body = request.post_data or ""
                except Exception:  # noqa: BLE001 - a body that is not text; the check refuses
                    body = ""
                for method in _methods(request.url):
                    log.put_request(method, body)
            elif fetch_bodies and request.method != "GET":
                # The chat's own window: every other POST, to see an endpoint that moved
                log_debug("other request: %s %s %s (%s)", request.method, request.resource_type,
                          _where(request.url), _body_sizes(request))

        def on_response(response: Any) -> None:
            if marker in response.url or watched(response.url):
                log_debug("response event: %s, status %s%s", _where(response.url),
                          response.status,
                          " (already fetched by the route)" if response.request in fetched
                          else " (watched: its body is not read)" if watched(response.url)
                          else "")
            if marker in response.url and response.request not in fetched:
                task = asyncio.ensure_future(store(response))
                pending.add(task)
                task.add_done_callback(pending.discard)

        def on_websocket(socket: Any) -> None:
            log_debug("websocket opened: %s", _where(socket.url))

        def on_close(_page: Any) -> None:
            log.close()

        log_debug("responses: logging %r, fetch_bodies=%s, watching requests of %s", marker,
                  fetch_bodies, list(watch))
        if fetch_bodies:
            await self._page.route(matches, fetch)
            self._page.on("websocket", on_websocket)
        self._page.on("request", on_request)
        self._page.on("response", on_response)
        self._page.on("close", on_close)
        try:
            yield log
        finally:
            self._page.remove_listener("request", on_request)
            self._page.remove_listener("response", on_response)
            self._page.remove_listener("close", on_close)
            if fetch_bodies:
                self._page.remove_listener("websocket", on_websocket)
            if fetch_bodies:
                with contextlib.suppress(Exception):  # the page may be closed
                    await self._page.unroute(matches, fetch)
            for task in pending:
                task.cancel()


    @contextlib.asynccontextmanager
    async def refuse_requests(self, methods: tuple[str, ...],
                              allow: Callable[[str], bool]) -> AsyncIterator[list[str]]:
        """Hold the page's requests for these RPCs: one ``allow`` rejects (by its request body)
        never leaves Chrome; the page gets HTTP 409 and its body is added to the list."""
        refused: list[str] = []

        def matches(url: str) -> bool:
            return any(method in methods for method in _methods(url))

        async def check(route: Any) -> None:
            body = route.request.post_data or ""
            try:
                allowed = allow(body)
            except Exception:  # noqa: BLE001 - a check that fails refuses
                allowed = False
            with contextlib.suppress(Exception):  # the page may have gone
                if allowed:
                    await route.fallback()
                else:
                    refused.append(body)
                    await route.fulfill(status=409, body="")

        await self._page.route(matches, check)
        try:
            yield refused
        finally:
            with contextlib.suppress(Exception):  # the page may be closed
                await self._page.unroute(matches, check)


async def _minimize(context: Any, page: Any) -> None:
    try:
        cdp = await context.new_cdp_session(page)
        window = await cdp.send("Browser.getWindowForTarget")
        await cdp.send("Browser.setWindowBounds",
                       {"windowId": window["windowId"], "bounds": {"windowState": "minimized"}})
    except Exception:  # noqa: S110 (cosmetic: the window works unminimized)
        pass  # cosmetic: a visible window works the same


async def _maximize(context: Any, page: Any) -> None:
    try:
        cdp = await context.new_cdp_session(page)
        window = await cdp.send("Browser.getWindowForTarget")
        await cdp.send("Browser.setWindowBounds",
                       {"windowId": window["windowId"], "bounds": {"windowState": "maximized"}})
    except Exception:  # noqa: S110 (cosmetic: the window works unmaximized)
        pass  # cosmetic


async def _save_session(profile: Profile, context: Any) -> None:
    """Google rotates the session cookies while Chrome runs; copy them to the storage state
    that HTTP commands use, so those do not fall back to stale ones. Only signed-in cookies
    replace saved ones; the account and origins stay. The saved file is read after the cookies,
    just before the write, so a logout from another session meanwhile is not undone. A failed
    save never fails the run (only its error type is logged, never a value)."""
    try:
        # cookies() only: storage_state() opens a helper page for every visited origin
        cookies = await asyncio.wait_for(context.cookies(), SESSION_SAVE_TIMEOUT_S)
        if missing_cookies({"cookies": cookies}) or not profile.storage_state.exists():
            return
        saved = load_state(profile)
        save_state(profile, {"cookies": cookies, "origins": saved.get("origins", [])},
                   account_info(saved))
    except Exception as exc:
        log.debug("could not save the browser session (%s)", type(exc).__name__)


@contextlib.asynccontextmanager
async def open_browser(
    profile: Profile,
    *,
    window: str = "minimized",
    playwright_factory: Callable[[], Any] | None = None,
) -> AsyncIterator[Ui]:
    """The profile's browser (its own Chrome, or an attached one such as ShardX, see
    ``aistudio profile browser``); ``window`` is minimized or headless (desktop viewport) or
    visible (maximized, page sized by the window). An attached browser keeps its own window:
    ``window`` is ignored and only the tab aistudio opens is touched."""
    spec = load_spec(profile)
    if not has_browser_session(profile, spec):
        raise BrowserError(
            f"profile {profile.name!r} has no browser session", hint='run "aistudio login" first'
        )
    factory = playwright_factory or default_playwright_factory()
    async with factory() as playwright:
        # A visible window is for watching: the page follows the real window like normal Chrome
        # (a fixed 1600x1000 page cut off pop-ups on smaller screens). Hidden runs keep the
        # desktop viewport that page driving relies on; a minimized one sets it on the page,
        # since a launch viewport would grow the window to fit it.
        minimized = window == "minimized" and not spec.attached
        context = await launch_browser(playwright, profile, spec,
                                       headless=window == "headless",
                                       viewport=VIEWPORT if window == "headless" else None,
                                       args=SMALL_WINDOW_ARGS if minimized else ())
        try:
            page = await page_to_drive(context)
            if spec.attached:
                pass  # the window and its fingerprint are the user's
            elif minimized:
                await _minimize(context, page)
                await page.set_viewport_size(VIEWPORT)
            elif window == "visible":
                await _maximize(context, page)
            yield PlaywrightUi(page)
        finally:
            try:
                await _save_session(profile, context)
            finally:  # also when the save is cancelled: never leave the browser or provider
                try:
                    await context.close()
                except Exception:  # noqa: S110 (the user may have closed the window already)
                    pass
