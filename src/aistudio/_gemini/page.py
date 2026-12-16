"""Drive the Gemini web app (``https://gemini.google.com/app``) through ``Ui``."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from aistudio._browser.ui import Ui
from aistudio._gemini.wire import (
    APP_URL,
    RPC_CHATS,
    RPC_MODELS,
    RPC_TURNS,
    GeminiChat,
    GeminiModel,
    GeminiTurn,
    chat_id_from_url,
    chat_url,
    decode_chats,
    decode_models,
    decode_turns,
    match_model,
    normalize_chat_id,
    parse_current_model,
    parse_picker_option,
)
from aistudio.exceptions import AuthError, BrowserError, WaitTimeoutError

PROMPT_BOX = 'div[contenteditable="true"]'
PICKER_BUTTON = '[data-test-id="bard-mode-menu-button"]'
FIRST_RUN_DIALOG = ".interstitial-tos-container"
FIRST_RUN_WARNING = (
    "Gemini shows its first-run notice (chats are saved and may train Google's AI); "
    "open gemini.google.com in this profile and accept it yourself to remove it"
)
ACCOUNT_LINK = re.compile(r"^Google Account:")

POLL_MS = 1000
SIGN_IN_POLLS = 50
SIGN_IN_POLL_MS = 300
PICKER_POLLS = 10
PICKER_POLL_MS = 200
PICKER_BUTTON_POLLS = 30
PICKER_BUTTON_POLL_MS = 500
HISTORY_POLLS = 15

READ_PICKER_BUTTON_JS = r"""() => {
  const btn = document.querySelector('[data-test-id="bard-mode-menu-button"]');
  if (!btn) return null;
  return {
    ariaLabel: btn.getAttribute('aria-label') || '',
    text: btn.innerText || '',
  };
}"""

OPEN_PICKER_JS = r"""() => {
  const btn = document.querySelector('[data-test-id="bard-mode-menu-button"]');
  if (!btn) return false;
  if (btn.getAttribute('aria-expanded') !== 'true') btn.click();
  return true;
}"""

READ_PICKER_ITEMS_JS = r"""() => {
  const btn = document.querySelector('[data-test-id="bard-mode-menu-button"]');
  const menuId = btn ? btn.getAttribute('aria-controls') : '';
  const root = (menuId && document.getElementById(menuId)) || document;
  const items = [
    ...root.querySelectorAll(
      'gem-menu-item[role="menuitemradio"], [role="menuitemradio"][data-mode-id]'
    ),
  ];
  return items.map(el => ({
    modeId: el.getAttribute('data-mode-id') || '',
    checked: el.getAttribute('aria-checked') === 'true',
    text: el.innerText || el.textContent || '',
  }));
}"""

CLICK_PICKER_ITEM_JS = r"""modeId => {
  const btn = document.querySelector('[data-test-id="bard-mode-menu-button"]');
  const menuId = btn ? btn.getAttribute('aria-controls') : '';
  const root = (menuId && document.getElementById(menuId)) || document;
  const items = [
    ...root.querySelectorAll(
      'gem-menu-item[role="menuitemradio"], [role="menuitemradio"][data-mode-id]'
    ),
  ];
  const target = items.find(el => (el.getAttribute('data-mode-id') || '') === modeId);
  if (!target) return false;
  target.click();
  return true;
}"""

READ_RESPONSES_JS = r"""() => {
  const responses = [...document.querySelectorAll('model-response')];
  if (!responses.length) return {count: 0, text: '', hasCopy: false};
  const last = responses[responses.length - 1];
  const content = (
    last.querySelector('message-content div.markdown') ||
    last.querySelector('message-content') ||
    last
  );
  const buttons = [
    ...last.querySelectorAll('message-actions button, message-actions [role="button"]'),
  ];
  const hasCopy = buttons.some(btn => {
    const label = [
      btn.getAttribute('aria-label') || '',
      btn.getAttribute('mattooltip') || '',
      btn.getAttribute('title') || '',
      btn.innerText || '',
    ].join(' ').toLowerCase();
    return /\bcopy\b/.test(label);
  });
  return {
    count: responses.length,
    text: (content.innerText || '').trim(),
    hasCopy,
  };
}"""


class GeminiPage:
    """Page driver for ``gemini.google.com/app``."""

    def __init__(self, ui: Ui, *, now: Callable[[], float] = time.monotonic) -> None:
        self._ui = ui
        self._now = now

    async def open(self, chat_id: str | None = None, *, need_prompt: bool = True) -> None:
        target = APP_URL if chat_id is None else chat_url(chat_id)
        await self._ui.goto(target)
        for attempt in range(SIGN_IN_POLLS):
            if await self._ui.visible("link", ACCOUNT_LINK):
                break
            if attempt + 1 < SIGN_IN_POLLS:
                await self._ui.pause(SIGN_IN_POLL_MS)
        else:
            raise AuthError(
                "Gemini (gemini.google.com) is not signed in",
                hint='run "aistudio login"',
            )
        if need_prompt:
            await self._ui.wait_for(PROMPT_BOX)

    async def pause(self, seconds: float) -> None:
        await self._ui.pause(int(seconds * 1000))

    async def has_first_run_notice(self) -> bool:
        return await self._ui.count(FIRST_RUN_DIALOG) > 0

    async def current_model(self) -> str | None:
        info: Any = None
        for attempt in range(PICKER_BUTTON_POLLS):
            info = await self._ui.evaluate(READ_PICKER_BUTTON_JS)
            if isinstance(info, dict):
                break
            if attempt + 1 < PICKER_BUTTON_POLLS:
                await self._ui.pause(PICKER_BUTTON_POLL_MS)
        if not isinstance(info, dict):
            return None
        return parse_current_model(
            str(info.get("ariaLabel") or ""),
            str(info.get("text") or ""),
        )

    async def select_model(self, query: str) -> str:
        """Open the mode picker via DOM ``click()``, validate ``query`` and select it."""
        # The picker renders after the prompt box (live 2026-12-15: absent right after load on
        # one account, present a few seconds later), so wait for it.
        opened = False
        for attempt in range(PICKER_BUTTON_POLLS):
            opened = bool(await self._ui.evaluate(OPEN_PICKER_JS))
            if opened:
                break
            if attempt + 1 < PICKER_BUTTON_POLLS:
                await self._ui.pause(PICKER_BUTTON_POLL_MS)
        if not opened:
            raise BrowserError(
                "could not find Gemini's model picker button",
                hint="re-run with --visible; the Gemini UI may have changed",
            )

        raw_items: Any = []
        for attempt in range(PICKER_POLLS):
            raw_items = await self._ui.evaluate(READ_PICKER_ITEMS_JS)
            if isinstance(raw_items, list) and raw_items:
                break
            if attempt + 1 < PICKER_POLLS:
                await self._ui.pause(PICKER_POLL_MS)

        options = [
            parse_picker_option(
                str(item.get("modeId") or ""),
                str(item.get("text") or ""),
                checked=bool(item.get("checked")),
            )
            for item in (raw_items if isinstance(raw_items, list) else [])
            if isinstance(item, dict)
        ]
        if not options:
            raise BrowserError(
                "Gemini's model picker listed no models",
                hint="re-run with --visible; the Gemini UI may have changed",
            )

        chosen = match_model(options, query)
        clicked = await self._ui.evaluate(CLICK_PICKER_ITEM_JS, chosen.mode_id)
        if not clicked:
            raise BrowserError(
                f"could not select model {chosen.name!r} in Gemini's picker",
                hint="re-run with --visible; the Gemini UI may have changed",
            )

        last_seen: str | None = None
        for attempt in range(PICKER_POLLS):
            info = await self._ui.evaluate(READ_PICKER_BUTTON_JS)
            if isinstance(info, dict):
                aria_label = str(info.get("ariaLabel") or "")
                shown = parse_current_model(aria_label, str(info.get("text") or ""))
                last_seen = shown or aria_label or None
                # The button may say "Neon" for the option "4 Neon" (live 2026-12-15).
                want = chosen.name.casefold()
                got = (shown or "").casefold()
                if want in aria_label.casefold() or (
                    got and (want.endswith(got) or got.endswith(want))
                ):
                    return shown or chosen.name
            if attempt + 1 < PICKER_POLLS:
                await self._ui.pause(PICKER_POLL_MS)

        raise BrowserError(
            f"Gemini kept model {last_seen or 'unknown'!r} after choosing {chosen.name!r}",
            hint="re-run with --visible to inspect the model picker",
        )

    async def _read_responses(self) -> tuple[int, str, bool]:
        snap = await self._ui.evaluate(READ_RESPONSES_JS)
        if not isinstance(snap, dict):
            return 0, "", False
        count_raw = snap.get("count")
        count = count_raw if isinstance(count_raw, int) and not isinstance(count_raw, bool) else 0
        text = str(snap.get("text") or "")
        has_copy = bool(snap.get("hasCopy"))
        return count, text, has_copy

    async def send_and_wait(
        self,
        prompt: str,
        *,
        existing_chat_id: str | None = None,
        timeout_s: float = 300.0,
    ) -> tuple[str, str]:
        """Type ``prompt``, submit with Enter and wait until the new ``model-response`` is done."""
        before_count, _, _ = await self._read_responses()
        if existing_chat_id is not None:
            # The prompt box shows before the earlier turns render; counting too soon would
            # take an earlier answer for the new one. Wait until the count is non-zero and steady.
            for _ in range(HISTORY_POLLS):
                await self._ui.pause(POLL_MS)
                count, _, _ = await self._read_responses()
                if count > 0 and count == before_count:
                    break
                before_count = count
        lines = prompt.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for idx, line in enumerate(lines):
            if idx > 0:
                await self._ui.press_first(PROMPT_BOX, "Shift+Enter")
            if line:
                await self._ui.type_text(PROMPT_BOX, line)
        await self._ui.press_first(PROMPT_BOX, "Enter")

        started = self._now()
        paused_s = 0.0
        prev_ready_text: str | None = None
        while True:
            await self._ui.pause(POLL_MS)
            paused_s += POLL_MS / 1000.0
            count, text, has_copy = await self._read_responses()
            resolved_id = chat_id_from_url(self._ui.current_url()) or existing_chat_id
            if count > before_count and has_copy:
                if prev_ready_text is not None and text == prev_ready_text and resolved_id:
                    return resolved_id, text
                prev_ready_text = text
            else:
                prev_ready_text = None

            if max(self._now() - started, paused_s) >= timeout_s:
                where = (
                    chat_url(resolved_id)
                    if resolved_id
                    else (self._ui.current_url() or APP_URL)
                )
                raise WaitTimeoutError(
                    f"Gemini did not finish answering within {timeout_s:.0f}s",
                    hint=f"check the conversation in Gemini: {where}",
                )

    async def fetch_models(self) -> list[GeminiModel]:
        status, raw = await self._ui.gemini_rpc(RPC_MODELS, json.dumps([]))
        return decode_models(status, raw)

    async def fetch_chats(self, *, limit: int = 50) -> list[GeminiChat]:
        status, raw = await self._ui.gemini_rpc(
            RPC_CHATS,
            json.dumps([limit, None, [0, None, 1]]),
        )
        return decode_chats(status, raw)

    async def fetch_turns(self, chat_id: str, *, limit: int = 10) -> list[GeminiTurn]:
        normalized = normalize_chat_id(chat_id)
        status, raw = await self._ui.gemini_rpc(
            RPC_TURNS,
            json.dumps([normalized, limit, None, 1, [0], [4], None, 1]),
        )
        return decode_turns(status, raw)
