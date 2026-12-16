"""Use cases for ``aistudio gemini`` on gemini.google.com."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from aistudio._browser.ui import open_browser
from aistudio._gemini.page import FIRST_RUN_WARNING, GeminiPage
from aistudio._gemini.wire import chat_url, clean_answer, normalize_chat_id
from aistudio.exceptions import AIStudioError, SchemaDriftError, ValidationError
from aistudio.paths import Profile

DEFAULT_TIMEOUT_S = 300.0


async def gemini_chat(
    profile: Profile,
    prompt: str,
    *,
    model: str | None = None,
    chat: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    visible: bool = False,
    browser: Callable[..., Any] = open_browser,
    page_factory: Callable[[Any], Any] = GeminiPage,
    on_start: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Send a prompt on gemini.google.com, wait for the reply and return its markdown."""
    if not prompt.strip():
        raise ValidationError("prompt cannot be empty")
    if model is not None and not model.strip():
        raise ValidationError("--model cannot be empty")
    if timeout_s <= 0:
        raise ValidationError("--timeout must be greater than 0")
    existing_chat_id = normalize_chat_id(chat) if chat is not None else None

    if on_start is not None:
        on_start()

    warnings: list[str] = []
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        await page.open(existing_chat_id)
        if await page.has_first_run_notice():
            warnings.append(FIRST_RUN_WARNING)

        shown_model: str | None
        if model is not None:
            shown_model = await page.select_model(model)
        else:
            shown_model = await page.current_model()

        stored_before = None
        if existing_chat_id is not None:
            try:
                previous = await page.fetch_turns(existing_chat_id)
                stored_before = previous[-1] if previous else None
            except AIStudioError:
                stored_before = None

        chat_id, dom_text = await page.send_and_wait(
            prompt,
            existing_chat_id=existing_chat_id,
            timeout_s=timeout_s,
        )

        # The notice can render a few seconds after the page loads (live 2026-12-15: it was
        # there after a chat, but not when checked right after opening).
        if FIRST_RUN_WARNING not in warnings and await page.has_first_run_notice():
            warnings.append(FIRST_RUN_WARNING)

        answer = dom_text
        try:
            turn = await _read_back(page, chat_id, prompt, stored_before)
            answer = turn.text
            shown_model = turn.model or shown_model
        except AIStudioError as exc:
            warnings.append(
                f"could not read the exact reply via hNvQHb ({exc.message}); "
                "using the rendered page text"
            )

    return {
        "chat_id": chat_id,
        "url": chat_url(chat_id),
        "model": shown_model or "",
        "prompt": prompt,
        "text": clean_answer(answer),
        "warnings": warnings,
    }


async def gemini_models(
    profile: Profile,
    *,
    visible: bool = False,
    browser: Callable[..., Any] = open_browser,
    page_factory: Callable[[Any], Any] = GeminiPage,
) -> dict[str, Any]:
    """List the Gemini app models this account can pick (free)."""
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        await page.open()
        models = await page.fetch_models()
    rows = [m.to_dict() for m in models]
    return {"models": rows, "count": len(rows)}


async def gemini_chats(
    profile: Profile,
    *,
    search: str | None = None,
    visible: bool = False,
    browser: Callable[..., Any] = open_browser,
    page_factory: Callable[[Any], Any] = GeminiPage,
) -> dict[str, Any]:
    """List the user's Gemini app conversations, newest first (free)."""
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        await page.open()
        chats = await page.fetch_chats()
    needle = (search or "").strip().casefold()
    if needle:
        chats = [
            c
            for c in chats
            if needle in c.title.casefold() or needle in c.id.casefold()
        ]
    rows = [c.to_dict() for c in chats]
    return {"chats": rows, "count": len(rows)}


async def gemini_get(
    profile: Profile,
    chat_id: str,
    *,
    visible: bool = False,
    browser: Callable[..., Any] = open_browser,
    page_factory: Callable[[Any], Any] = GeminiPage,
) -> dict[str, Any]:
    """Read one Gemini app conversation's turns, oldest first (free)."""
    normalized = normalize_chat_id(chat_id)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        await page.open()
        turns = await page.fetch_turns(normalized)
    return {
        "id": normalized,
        "url": chat_url(normalized),
        "turns": [t.to_dict() for t in turns],
    }


READ_BACK_TRIES = 5
READ_BACK_PAUSE_S = 1.0


def _same_text(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n").strip()
    return norm(a) == norm(b)


async def _read_back(page: Any, chat_id: str, prompt: str, stored_before: Any = None) -> Any:
    """The stored turn for ``prompt``: the conversation's newest turn once its prompt is the one
    just sent. Right after the answer shows, hNvQHb can still end at the previous turn (live
    2026-12-15: a follow-up read back the first answer), so it is read again a few times."""
    for attempt in range(READ_BACK_TRIES):
        turns = await page.fetch_turns(chat_id)
        newest = turns[-1] if turns else None
        # A repeated prompt must not match the turn that was already stored before sending.
        if (
            newest is not None
            and newest != stored_before
            and _same_text(newest.prompt, prompt)
        ):
            return newest
        if attempt + 1 < READ_BACK_TRIES:
            await page.pause(READ_BACK_PAUSE_S)
    raise SchemaDriftError("hNvQHb", (0,), "a turn for the prompt just sent")
