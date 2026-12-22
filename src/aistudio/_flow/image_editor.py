"""Drive Flow's object-segment image editor (``/project/<id>/edit/<media_id>``)."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from aistudio._flow.page import PAGE_READY_S, PROJECT_URL
from aistudio.exceptions import BrowserError, ValidationError

SEGMENT_TIMEOUT_S = 45.0
CONTROL_WAIT_S = 15.0
FOCUS_TRY_S = 3.0
POLL_MS = 400
COST_POLLS = 10

APPLY_BUTTON = re.compile(r"Apply\s+\d+\s+changes?\b", re.I)
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_GENERATING_CREDITS = re.compile(r"Generating\s+will\s+use\s+(\d[\d,]*)\s+credits?\b", re.I)

READ_SEGMENTS = r"""() => {
  for (const old of document.querySelectorAll('[data-aistudio-seg]')) {
    old.removeAttribute('data-aistudio-seg');
  }
  const shown = [...document.querySelectorAll('button.segment-box')].filter(
    btn => btn.getClientRects().length > 0 && (btn.getAttribute('aria-label') || '').trim()
  );
  return shown.map((btn, i) => {
    btn.setAttribute('data-aistudio-seg', String(i));
    return (btn.getAttribute('aria-label') || '').trim();
  });
}"""

SEGMENT_CENTER = r"""index => {
  const btn = document.querySelector(`button.segment-box[data-aistudio-seg="${index}"]`);
  if (!btn || btn.getClientRects().length === 0) return null;
  const rect = btn.getBoundingClientRect();
  return [rect.left + rect.width / 2, rect.top + rect.height / 2];
}"""

# Toolbar buttons re-render between segments and Playwright role locators time out on the
# second segment (live 2026-12-13); match visible buttons whose aria-label or innerText ends
# with the action word and take the last one.
TOOLBAR_BUTTON_CENTER = r"""action => {
  const word = String(action).trim().toLowerCase();
  const matches = [...document.querySelectorAll('button, [role="button"]')].filter(btn => {
    if (btn.getClientRects().length === 0) return false;
    const aria = (btn.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().toLowerCase();
    const text = (btn.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase();
    return aria.endsWith(word) || text.endsWith(word);
  });
  if (!matches.length) return null;
  const rect = matches[matches.length - 1].getBoundingClientRect();
  return [rect.left + rect.width / 2, rect.top + rect.height / 2];
}"""

DESCRIBE_BOX_CENTER = r"""() => {
  const matches = [
    ...document.querySelectorAll('[contenteditable="true"], [role="textbox"], textarea, input')
  ].filter(el => {
    if (el.getClientRects().length === 0) return false;
    const label = [
      el.getAttribute('aria-label') || '',
      el.getAttribute('placeholder') || '',
      el.getAttribute('data-placeholder') || '',
    ].join(' ').toLowerCase();
    return label.includes('describe changes');
  });
  if (!matches.length) return null;
  const target = matches[matches.length - 1];
  target.focus();
  const rect = target.getBoundingClientRect();
  return [rect.left + rect.width / 2, rect.top + rect.height / 2];
}"""

# Never press the top-right "Done" button (aria-label "Done editing", y ~ 38 px), which closes
# the editor; Extract's own panel "Done" button sits below the top bar (centre y > 120 px).
EXTRACT_DONE_CENTER = r"""() => {
  const matches = [...document.querySelectorAll('button, [role="button"]')].filter(btn => {
    if (btn.getClientRects().length === 0) return false;
    const aria = (btn.getAttribute('aria-label') || '').trim().toLowerCase();
    if (aria === 'done editing') return false;
    if ((btn.innerText || '').trim() !== 'Done') return false;
    const rect = btn.getBoundingClientRect();
    return rect.top + rect.height / 2 > 120;
  });
  if (!matches.length) return null;
  const rect = matches[matches.length - 1].getBoundingClientRect();
  return [rect.left + rect.width / 2, rect.top + rect.height / 2];
}"""

# The Extract panel's two options ("Remove background NB3", "Extract NB3"; the accessible text
# also holds the icon word). Neither is chosen when the panel opens: Done alone only closes it
# (live 2026-12-13), so the CLI presses one first, with a real pointer click.
EXTRACT_OPTION_CENTER = r"""wanted => {
  const want = wanted.toLowerCase();
  const matches = [...document.querySelectorAll('button, [role="button"]')].filter(btn => {
    if (btn.getClientRects().length === 0) return false;
    const text = ((btn.innerText || '') + ' ' + (btn.getAttribute('aria-label') || ''))
      .replace(/\s+/g, ' ').toLowerCase();
    return text.includes(want) && text.includes('nb3');
  });
  if (!matches.length) return null;
  const rect = matches[matches.length - 1].getBoundingClientRect();
  return [rect.left + rect.width / 2, rect.top + rect.height / 2];
}"""

# Every edit of an image joins its workflow (live 2026-12-13): the editor opens at
# /edit/<workflow_id> on the newest version, and its history column lists the versions oldest
# first as tiles (img alt "Tile displaying a user's image"); the shown one is the thumbnail
# button with aria-current="true". /edit/<media_id> of an older version can show a blank page.
HISTORY_TILES = r"""() => [...document.querySelectorAll('img')]
  .filter(img => img.alt === "Tile displaying a user's image" && img.getClientRects().length)
  .map(img => {
    const rect = img.getBoundingClientRect();
    return [rect.left + rect.width / 2, rect.top + rect.height / 2,
            (img.currentSrc || img.src || '').split('?')[0].split('=')[0]];
  })"""
SCROLL_TO_TILE = r"""index => {
  const tiles = [...document.querySelectorAll('img')]
    .filter(img => img.alt === "Tile displaying a user's image" && img.getClientRects().length);
  if (tiles[index]) tiles[index].scrollIntoView({block: 'center'});
  return tiles.length;
}"""
SHOWN_VERSION = r"""() => {
  const btn = document.querySelector('button[aria-current="true"] img');
  return btn ? (btn.currentSrc || btn.src || '').split('?')[0].split('=')[0] : null;
}"""

ActionKind = Literal["remove", "edit", "color"]


@dataclass(frozen=True)
class SegmentAction:
    kind: ActionKind
    name: str
    value: str | None = None


def parse_segment_name(name: str, *, option: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError(f"{option} expects a non-empty segment NAME")
    return cleaned


def parse_name_value(spec: str, *, option: str, value_label: str) -> tuple[str, str]:
    raw_name, sep, raw_value = spec.partition("=")
    name = raw_name.strip()
    value = raw_value.strip()
    if not sep or not name or not value:
        raise ValidationError(f"{option} expects NAME={value_label}, got {spec!r}")
    return name, value


def validate_hex_color(value: str) -> str:
    cleaned = value.strip()
    if not _HEX_COLOR.fullmatch(cleaned):
        raise ValidationError(f"color {value!r} must be #RRGGBB (six hex digits)")
    return cleaned.upper()


def parse_edit_spec(spec: str) -> tuple[str, str]:
    name, instruction = parse_name_value(spec, option="--edit", value_label="INSTRUCTION")
    normalized = " ".join(instruction.split())
    if not normalized:
        raise ValidationError(f"--edit expects NAME=INSTRUCTION, got {spec!r}")
    return name, normalized


def parse_color_spec(spec: str) -> tuple[str, str]:
    name, raw_hex = parse_name_value(spec, option="--color", value_label="#RRGGBB")
    return name, validate_hex_color(raw_hex)


def build_actions(
    *,
    removes: Sequence[str] = (),
    edits: Sequence[str] = (),
    colors: Sequence[str] = (),
) -> list[SegmentAction]:
    actions: list[SegmentAction] = []
    for raw_name in removes:
        actions.append(SegmentAction("remove", parse_segment_name(raw_name, option="--remove")))
    for spec in edits:
        name, instruction = parse_edit_spec(spec)
        actions.append(SegmentAction("edit", name, instruction))
    for spec in colors:
        name, hex_color = parse_color_spec(spec)
        actions.append(SegmentAction("color", name, hex_color))
    return actions


def match_segment(segments: Sequence[str], target: str) -> tuple[int, str, str | None]:
    """Match ``target`` against detected segment names: exact first, then case-insensitive.

    Returns ``(index, matched_name, duplicate_warning)``.
    """
    wanted = target.strip()
    if not wanted:
        raise ValidationError("segment name cannot be empty")
    if not segments:
        raise ValidationError(
            f"no object segment matches {wanted!r}; Flow detected no segments on this image"
        )
    exact = [(i, name) for i, name in enumerate(segments) if name == wanted]
    folded = wanted.casefold()
    matches = exact or [(i, name) for i, name in enumerate(segments) if name.casefold() == folded]
    if not matches:
        listed = ", ".join(segments)
        raise ValidationError(f"no object segment matches {wanted!r}; detected: {listed}")
    index, canonical = matches[0]
    warning = (
        f"segment {canonical!r} appears {len(matches)} times; using the first"
        if len(matches) > 1
        else None
    )
    return index, canonical, warning


def parse_editor_credits(text: str) -> int | None:
    """Extract ``N`` from ``Generating will use N credits`` in the Settings trigger panel."""
    match = _GENERATING_CREDITS.search(text)
    return int(match.group(1).replace(",", "")) if match else None


def check_editor_credits(cost: int | None, max_credits: int | None) -> None:
    """Enforce the spend guard on the editor's quoted generation cost."""
    if max_credits is not None and max_credits < 0:
        raise ValidationError("--max-credits must be 0 or more")
    if cost is None:
        if max_credits is None or max_credits <= 0:
            raise ValidationError(
                "could not read Flow's credit cost in the image editor; nothing was applied",
                hint="pass --max-credits N (above 0) to allow spending up to N credits",
            )
        return
    if cost > 0 and (max_credits is None or max_credits < cost):
        if max_credits is None:
            raise ValidationError(
                f"Flow's image editor will use {cost} credits; pass --max-credits {cost} to apply",
                hint="nothing was spent",
            )
        raise ValidationError(
            f"Flow's image editor will use {cost} credits, over --max-credits {max_credits}",
            hint=f"nothing was spent; pass --max-credits {cost} to apply",
        )


class ImageEditor:
    """Page driver for Flow's ``/project/<project_id>/edit/<media_id>`` object editor."""

    def __init__(self, ui: Any, *, now: Callable[[], float] = time.monotonic) -> None:
        self._ui = ui
        self._now = now

    def _raw_page(self) -> Any:
        return self._ui.raw_page()

    async def _eval(self, js: str, arg: Any = None) -> Any:
        page = self._raw_page()
        try:
            if arg is None:
                return await page.evaluate(js)
            return await page.evaluate(js, arg)
        except Exception as exc:
            raise BrowserError(
                f"could not inspect Flow's image editor: {exc}",
                hint="re-run; if it persists, the Flow UI changed",
            ) from exc

    async def open(self, project_id: str, media_id: str, *, workflow_id: str | None = None,
                   version: int | None = None, versions: int = 1) -> None:
        """Open the editor on ``media_id``: version ``version`` (oldest first) of ``versions``
        in its workflow, picked in the history column when it is not the newest."""
        target = workflow_id or media_id
        url = f"{PROJECT_URL.format(id=project_id)}/edit/{target}"
        await self._ui.goto(url)
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/edit/{target}"):
            raise BrowserError(
                f"Flow did not open the image editor for {media_id}",
                hint="check that the media id exists and is an image in this project",
            )
        if version is None or versions < 2 or version == versions - 1:
            return
        tiles: list[Any] = []
        deadline = self._now() + PAGE_READY_S  # the page was only just opened
        while True:
            tiles = list(await self._eval(HISTORY_TILES) or [])
            if len(tiles) >= versions or self._now() >= deadline:
                break
            await self._ui.pause(POLL_MS)
        if len(tiles) != versions:
            raise BrowserError(
                f"Flow's history shows {len(tiles)} versions of this image, not {versions}; "
                f"could not pick {media_id}",
                hint="re-run; if it persists, open the image in Flow and pick the version",
            )
        await self._eval(SCROLL_TO_TILE, version)
        await self._ui.pause(POLL_MS)
        tiles = list(await self._eval(HISTORY_TILES) or tiles)
        x, y, src = tiles[version]
        await self._ui.click_at(float(x), float(y))
        deadline = self._now() + CONTROL_WAIT_S
        while await self._eval(SHOWN_VERSION) != src:
            if self._now() >= deadline:
                raise BrowserError(
                    f"Flow's editor did not switch to {media_id}",
                    hint="re-run; if it persists, the Flow UI changed",
                )
            await self._ui.pause(POLL_MS)

    async def segments(self, *, timeout_s: float = SEGMENT_TIMEOUT_S) -> list[str]:
        deadline = self._now() + timeout_s
        while True:
            found = [str(item) for item in (await self._eval(READ_SEGMENTS) or [])]
            if found:
                await self._ui.pause(300)
                settled = [str(item) for item in (await self._eval(READ_SEGMENTS) or [])]
                return settled or found
            if self._now() >= deadline:
                return []
            await self._ui.pause(POLL_MS)

    async def reselect(self, *, timeout_s: float = CONTROL_WAIT_S) -> list[str]:
        await self._ui.click("button", "Select", exact=True)
        found = await self.segments(timeout_s=timeout_s)
        if not found:
            raise BrowserError(
                "Flow's object segments did not reappear after pressing Select",
                hint="re-run; if it persists, the Flow UI changed",
            )
        return found

    async def _poll_point(
        self, js: str, arg: Any = None, *, timeout_s: float = CONTROL_WAIT_S
    ) -> tuple[float, float] | None:
        deadline = self._now() + timeout_s
        while True:
            point = await self._eval(js, arg)
            if isinstance(point, list) and len(point) == 2:
                return float(point[0]), float(point[1])
            if self._now() >= deadline:
                return None
            await self._ui.pause(POLL_MS)

    async def _select_segment(self, index: int, name: str) -> None:
        page = self._raw_page()
        locator = page.locator(f'button.segment-box[data-aistudio-seg="{index}"]')
        try:
            await locator.focus()
            await page.keyboard.press("Enter")
        except Exception:  # noqa: S110 (falls back to clicking the segment box centre below)
            pass
        if await self._poll_point(TOOLBAR_BUTTON_CENTER, "Remove", timeout_s=FOCUS_TRY_S):
            return
        center = await self._eval(SEGMENT_CENTER, index)
        if isinstance(center, list) and len(center) == 2:
            await self._ui.click_at(float(center[0]), float(center[1]))
        if await self._poll_point(TOOLBAR_BUTTON_CENTER, "Remove", timeout_s=CONTROL_WAIT_S):
            return
        raise BrowserError(
            f"selecting segment {name!r} did not open Flow's action toolbar",
            hint="re-run; if it persists, the Flow UI changed",
        )

    async def _click_toolbar(self, action: str) -> None:
        point = await self._poll_point(TOOLBAR_BUTTON_CENTER, action, timeout_s=CONTROL_WAIT_S)
        if point is None:
            raise BrowserError(
                f"Flow's segment toolbar has no {action!r} button",
                hint="re-run; if it persists, the Flow UI changed",
            )
        await self._ui.click_at(point[0], point[1])

    async def remove(self, index: int, name: str) -> None:
        await self._select_segment(index, name)
        await self._click_toolbar("Remove")
        await self._ui.pause(POLL_MS)

    async def edit(self, index: int, name: str, instruction: str) -> None:
        await self._select_segment(index, name)
        await self._click_toolbar("Edit")
        box = await self._poll_point(DESCRIBE_BOX_CENTER, timeout_s=CONTROL_WAIT_S)
        if box is None:
            raise BrowserError(
                f"Flow did not show the change description box for {name!r}",
                hint="re-run; if it persists, the Flow UI changed",
            )
        await self._ui.click_at(box[0], box[1])
        page = self._raw_page()
        try:
            await page.keyboard.type(" ".join(instruction.split()))
            await page.keyboard.press("Enter")
        except Exception as exc:
            raise BrowserError(f"could not type edit instruction for {name!r}: {exc}") from exc
        await self._ui.pause(POLL_MS)

    async def color(self, index: int, name: str, hex_color: str) -> None:
        await self._select_segment(index, name)
        await self._click_toolbar("Color")
        await self._ui.fill("textbox", "Hex color", hex_color)
        await self._ui.press("textbox", "Hex color", "Enter")
        await self._ui.pause(POLL_MS)

    async def extract(self, index: int, name: str, *, background_only: bool = False) -> None:
        await self._select_segment(index, name)
        await self._click_toolbar("Extract")
        done = await self._poll_point(EXTRACT_DONE_CENTER, timeout_s=CONTROL_WAIT_S)
        if done is None:
            raise BrowserError(
                "Flow's Extract panel did not show a Done button",
                hint="re-run; if it persists, the Flow UI changed",
            )
        option = "remove background" if background_only else "extract"
        point = await self._poll_point(EXTRACT_OPTION_CENTER, option, timeout_s=CONTROL_WAIT_S)
        if point is None:
            raise BrowserError(
                f"Flow's Extract panel has no {option!r} option",
                hint="re-run; if it persists, the Flow UI changed",
            )
        await self._ui.click_at(point[0], point[1])
        await self._ui.pause(300)
        done = await self._poll_point(EXTRACT_DONE_CENTER, timeout_s=CONTROL_WAIT_S) or done
        await self._ui.click_at(done[0], done[1])

    async def read_cost(self) -> int | None:
        try:
            await self._ui.click("button", "Settings trigger", exact=True)
        except BrowserError:
            return None
        try:
            for _ in range(COST_POLLS):
                await self._ui.pause(300)
                cost = parse_editor_credits(await self._ui.text_of("body"))
                if cost is not None:
                    return cost
            return None
        finally:
            await self._ui.key("Escape")
            await self._ui.pause(200)

    async def apply(self) -> None:
        await self._ui.click("button", APPLY_BUTTON)
