"""Use cases for NotebookLM's Studio products (audio, video, slides, quizzes, ...) and research.

Making a product uses the account's NotebookLM quota: a percentage of a 5-hour and a weekly
window, not credits. NotebookLM publishes an estimate per action, so a run quotes it first and
starts only when the caller's ``max_quota`` covers it.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import math
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from aistudio._app import notebooklm as app
from aistudio._app.notebooklm import OPTIONS, Sleep, nested
from aistudio._notebooklm import rows
from aistudio._notebooklm.client import NotebookClient
from aistudio._notebooklm.wire import Rpc
from aistudio.exceptions import (
    AIStudioError,
    AuthError,
    GenerationFailedError,
    NetworkError,
    NotFoundError,
    OverBudgetError,
    QuotaExceededError,
    ServerError,
    ValidationError,
    WaitTimeoutError,
)

CREATE_OPTIONS: list[Any] = [*OPTIONS, [[1, 25, 4, 8, 10, 14, 2, 3, 6]]]  # as the page sends it

AUDIO_FORMATS = {"deep-dive": 1, "brief": 2, "critique": 3, "debate": 4, "immersive": 6}
AUDIO_LENGTHS = {"short": 1, "default": 2, "long": 3}
IMMERSIVE_MINUTES = ("5", "10", "20", "30", "40")
VIDEO_FORMATS = {"explainer": 1, "brief": 2, "cinematic": 3, "short": 4}
VIDEO_STYLES = {"auto": 1, "custom": 0, "classic": 2, "whiteboard": 3, "heritage": 4,
                "paper-craft": 5, "watercolor": 6, "anime": 7, "retro-print": 8, "kawaii": 9}
SLIDE_FORMATS = {"detailed": 1, "presenter": 2}
SLIDE_LENGTHS = {"default": 3, "short": 2}
ORIENTATIONS = {"landscape": 1, "portrait": 2, "square": 3}
DETAILS = {"concise": 1, "standard": 2, "detailed": 3}
INFOGRAPHIC_STYLES = {"auto": 1, "sketch-note": 2, "professional": 3, "bento-grid": 4,
                      "editorial": 5, "instructional": 6, "bricks": 7, "clay": 8, "anime": 9,
                      "kawaii": 10, "scientific": 11}
COMIC_STYLES = {"default": 6, "watercolor": 1, "kawaii": 2, "fantasy": 3}
COMIC_LENGTHS = {"one-page": 1, "medium": 2, "long": 3}
COMIC_FORMATS = {"landscape": 0, "portrait": 1}
INTERACTIVE_REPORTS = {"learning-overview": 1, "executive-overview": 2}
QUANTITIES = {"fewer": 1, "standard": 2, "more": 3}
DIFFICULTIES = {"easy": 1, "medium": 2, "hard": 3}
QUESTION_TYPES = {"fill-in-the-blank": 1, "multiple-choice": 2, "multiple-select": 3,
                  "short-answer": 4}
REPORTS = {
    "briefing": ("Briefing Doc", "Key insights and important quotes",
                 "Create a comprehensive briefing document that includes an Executive Summary, "
                 "detailed analysis of key themes, important quotes with context, and actionable "
                 "insights."),
    "study-guide": ("Study Guide", "Short-answer quiz, essay questions, glossary",
                    "Create a comprehensive study guide that includes key concepts, short-answer "
                    "practice questions, essay prompts for deeper exploration, and a glossary of "
                    "important terms."),
    "blog-post": ("Blog Post", "Insightful takeaways in readable article format",
                  "Write an engaging blog post that presents the key insights in an accessible, "
                  "reader-friendly format. Include an attention-grabbing introduction, "
                  "well-organized sections, and a compelling conclusion with takeaways."),
}
KINDS = ("audio", "video", "slide-deck", "infographic", "comic", "site", "report",
         "interactive-report", "quiz", "flashcards", "mind-map", "data-table")
MAKEABLE = KINDS[:-1]  # NotebookLM turned "Data Table" off; old tables can still be saved
FORMATS: dict[str, tuple[str, ...]] = {
    "audio": ("mp4",), "video": ("mp4",), "infographic": ("png",),
    "slide-deck": ("pdf", "pptx", "md"),
    "report": ("md",), "data-table": ("csv", "json"), "quiz": ("json", "md", "html"),
    "flashcards": ("json", "md", "html"), "mind-map": ("json", "md", "html"),
    "comic": ("pdf", "md"), "site": ("html",), "interactive-report": ("md",),
}
SUFFIXES = {"audio": ".m4a"}
DISCOVERY = {"default": 1, "curious": 3}


# --- quota -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    """What NotebookLM says one run costs, in percent of the current window."""

    action: str
    percent: float | None
    used: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "estimated_percent": self.percent, "used_percent": self.used}


def price_name(kind: str, fmt: str | None = None, length: str | None = None) -> str:
    """The name of the action NotebookLM prices: some formats and lengths have their own price."""
    if "unknown" in (fmt, length):
        return f"{kind}-unknown"  # has no price, so nothing is started
    if (kind, fmt) in (("video", "cinematic"), ("video", "short"), ("audio", "immersive")):
        return f"{kind}-{fmt}"
    if kind == "interactive-report":
        return "report"  # the page shows the same estimate for both
    if kind == "comic" and length in ("one-page", "long"):
        return f"{kind}-{length}"
    return kind


async def quote(c: NotebookClient, action: str) -> Quote:
    quota = rows.parse_quota(await c.call(Rpc.LIST_QUOTA, [None], retry=True))
    used = {name: w["used_percent"] for name, w in quota["windows"].items()}
    row = next((a for a in quota["actions"] if a["action"] == action), None)
    if row is not None and row["available"] in (False, 0):
        raise QuotaExceededError(f"NotebookLM has no quota left for {action} right now",
                                 hint='see when it resets: "aistudio notebooklm usage"')
    price = row["cost_percent"] if row else None
    if price is not None:  # rounded up, so the percent shown is always enough as a budget
        price = math.ceil(round(price * 100, 4)) / 100
    return Quote(action, price, used)


async def _allow(c: NotebookClient, action: str, max_quota: float | None, times: int = 1) -> Quote:
    """The quote, or an error when ``max_quota`` does not cover it (nothing is started)."""
    price = await quote(c, action)
    if times > 1 and price.percent is not None:
        price = replace(price, percent=round(price.percent * times, 2))
    if max_quota is None:
        return price
    if price.percent is None:
        raise OverBudgetError(f"NotebookLM gives no estimate for {action}, so --max-quota cannot "
                              "be checked; nothing was started")
    if not price.percent <= max_quota:  # written so that "nan" is refused too
        raise OverBudgetError(f"NotebookLM estimates {price.percent:g}% of the quota window for "
                              f"{action}, over --max-quota {max_quota:g}")
    return price


def _quoted(what: str, price: Quote) -> dict[str, Any]:
    return {"quote_only": True, "kind": what, "quota": price.to_dict()}


# --- making products ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Product:
    """One product to make. ``options`` holds only the options its kind takes."""

    kind: str
    prompt: str | None = None
    language: str | None = None  # None: the account's output language
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def action(self) -> str:
        return price_name(self.kind, self.options.get("format"), self.options.get("length"))


def check_product(product: Product) -> None:
    o = product.options
    if product.language and o.get("format") == "cinematic":
        raise ValidationError("NotebookLM takes no language for a cinematic video",
                              hint="it follows the account's: aistudio notebooklm language")
    if product.kind == "video":
        style, look = o.get("style"), o.get("style_prompt")
        if o.get("format") in ("cinematic", "short") and (style or look):
            raise ValidationError(f"a {o['format']} video has its own look: drop --style and "
                                  "--style-prompt")
        if (style == "custom") != bool(look):
            raise ValidationError("--style custom and --style-prompt go together")
    if product.kind == "report" and o.get("format") == "custom" and not product.prompt:
        raise ValidationError("a custom report needs a prompt")
    if product.kind == "audio":
        if o.get("format") == "immersive" and o.get("length"):
            raise ValidationError("an immersive audio takes --minutes, not --length")
        if o.get("format") != "immersive" and o.get("minutes"):
            raise ValidationError("--minutes goes with --format immersive")
        if o.get("format") != "immersive" and o.get("show"):
            raise ValidationError("--show goes with --format immersive")
        if o.get("format") != "immersive" and (o.get("voices") or o.get("soundscape")):
            raise ValidationError("--voice and --soundscape go with --format immersive")


def _video(p: Product, single: list[Any]) -> list[Any]:
    o = p.options
    cinematic = o.get("format") == "cinematic"  # the page sends no language for these
    video = [single, None if cinematic else p.language, p.prompt, None,
             VIDEO_FORMATS[o.get("format") or "explainer"]]
    if not cinematic:
        style = o.get("style") or "auto"
        video.append(None if style == "custom" else VIDEO_STYLES[style])
        if style == "custom":
            video.append(o["style_prompt"])
    return [None, None, video]


def _report(p: Product, single: list[Any]) -> list[Any]:
    fmt = p.options.get("format") or "briefing"
    if fmt == "custom":
        title, about, order = "Custom Report", "Custom format", p.prompt
    else:
        title, about, order = REPORTS[fmt]
        order = f"{order}\n\n{p.prompt}" if p.prompt else order
    return [None, [title, about, None, single, p.language, order, None, True]]


def _quiz(p: Product) -> list[Any]:
    o = p.options
    levels: list[Any] = [QUANTITIES[o.get("quantity") or "standard"],
                         DIFFICULTIES[o.get("difficulty") or "medium"]]
    images = None if o.get("images") is None else [not o["images"]]
    if p.kind == "flashcards":
        return [None, [1, None, p.prompt, p.language, None, None,
                       levels + ([images] if images else [])]]
    chosen = o.get("question_types") or ()
    avoid = sorted(set(QUESTION_TYPES.values()) - {QUESTION_TYPES[t] for t in chosen}) \
        if chosen else None
    if images or avoid:
        levels += [None, avoid or None] + ([images] if images else [])
    return [None, [2, None, p.prompt, p.language, None, None, None, levels]]


def create_params(nb: str, ids: list[str], p: Product, later: bool = False,
                  review: bool = False) -> list[Any]:
    """CREATE_ARTIFACT's request: the options sit at a slot that depends on the kind.
    ``later`` is the page's "Generate later"; ``review`` its "Review outline" switch."""
    o = p.options
    single = [[i] for i in ids]
    code, slot, config = 0, 0, []
    if p.kind == "audio" and o.get("format") == "immersive":
        code, slot = 1, 6
        show: list[Any] = [p.prompt, None, None, single, p.language, None,
                           AUDIO_FORMATS["immersive"], o.get("show"), int(o.get("minutes") or 5)]
        voices, sound = [[None, v] for v in o.get("voices") or ()], o.get("soundscape")
        if voices or sound:
            show += [None, voices or None, *([sound] if sound else [])]
        config = [None, show]
    elif p.kind == "audio":
        code, slot = 1, 6
        config = [None, [p.prompt, AUDIO_LENGTHS[o.get("length") or "default"], None, single,
                         p.language, None, AUDIO_FORMATS[o.get("format") or "deep-dive"]]]
    elif p.kind == "video":
        code, slot, config = 3, 8, _video(p, single)
    elif p.kind == "report":
        code, slot, config = 2, 7, _report(p, single)
    elif p.kind in ("quiz", "flashcards"):
        code, slot, config = 4, 9, _quiz(p)
    elif p.kind == "mind-map":
        code, slot, config = 4, 9, [None, [4, None, p.prompt, p.language]]
    elif p.kind == "infographic":
        code, slot = 7, 14
        config = [[p.prompt, p.language, None, ORIENTATIONS[o.get("orientation") or "landscape"],
                   DETAILS[o.get("detail") or "standard"],
                   INFOGRAPHIC_STYLES[o.get("style") or "auto"]]]
    elif p.kind == "slide-deck":
        code, slot = 8, 16
        config = [[p.prompt, p.language, SLIDE_FORMATS[o.get("format") or "detailed"],
                   SLIDE_LENGTHS[o.get("length") or "default"]]]
    elif p.kind == "interactive-report":
        code, slot = 11, 34
        config = [None, [p.prompt, p.language, None,
                         INTERACTIVE_REPORTS[o.get("format") or "learning-overview"]]]
    elif p.kind == "site":
        code, slot, config = 10, 24, [*[None] * 5, [1, p.prompt, p.language]]
    elif p.kind == "comic":
        code, slot = 12, 38
        config = [[p.prompt, p.language, COMIC_STYLES[o.get("style") or "default"], None, None,
                   None, COMIC_FORMATS[o.get("format") or "landscape"],
                   COMIC_LENGTHS[o.get("length") or "medium"]]]
    else:
        raise ValidationError(f"unknown product {p.kind!r}")
    descriptor: list[Any] = [None, None, code, nested(ids)]
    descriptor += [None] * (slot - len(descriptor)) + [config]
    params: list[Any] = [CREATE_OPTIONS, nb, descriptor, None, None,
                         [1] if review else None, [1] if later else None]
    while params[-1] is None:
        params.pop()
    return params


async def generate(c: NotebookClient, ref: str, product: Product, *, sources: tuple[str, ...] = (),
                   max_quota: float | None = None, later: bool = False,
                   review: bool = False, wait_s: float | None = None, output: Path | None = None,
                   fmt: str | None = None,
                   on_start: Callable[[dict[str, Any]], None] | None = None,
                   sleep: Sleep = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                   ) -> dict[str, Any]:
    """Make a product; without ``max_quota`` only say what it would cost."""
    check_product(product)
    if fmt is not None:
        check_format(product.kind, fmt)
    price = await _allow(c, product.action, max_quota)
    nb, ids = await app.source_ids(c, ref, sources)
    if not ids:
        raise ValidationError("the notebook has no source to work from",
                              hint=f"add one: aistudio notebooklm source add {nb} URL")
    if max_quota is None:
        return {"notebook": nb, **_quoted(product.kind, price)}
    if product.language is None:
        product = replace(product, language=await app.output_language(c) or "en")
    started = rows.started_artifact(
        await c.call(Rpc.CREATE_ARTIFACT, create_params(nb, ids, product, later, review),
                     notebook=nb),
        Rpc.CREATE_ARTIFACT)
    result = {"notebook": nb, "kind": product.kind, **started, "quota": price.to_dict()}
    return await _follow(c, nb, result, wait_s=wait_s, output=output, fmt=fmt, on_start=on_start,
                         sleep=sleep, clock=clock)


async def _follow(c: NotebookClient, nb: str, result: dict[str, Any], *, wait_s: float | None,
                  output: Path | None, fmt: str | None,
                  on_start: Callable[[dict[str, Any]], None] | None, sleep: Sleep,
                  clock: Callable[[], float], draft_ends: bool = True) -> dict[str, Any]:
    if on_start is not None:
        on_start(result)
    if wait_s is None:
        return result
    done = await wait_product(c, nb, result["id"], timeout_s=wait_s, draft_ends=draft_ends,
                              sleep=sleep, clock=clock)
    result = {**result, **done}
    if output is not None:
        result["file"] = (await download(c, nb, result["id"], output=output, fmt=fmt))["file"]
    return result


async def wait_product(c: NotebookClient, nb: str, product: str, *, timeout_s: float,
                       draft_ends: bool = True,
                       sleep: Sleep = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                       ) -> dict[str, Any]:
    deadline = clock() + timeout_s
    delay, missing = 5.0, 0
    while True:
        try:
            items = await list_products(c, nb)
        except (AuthError, NetworkError, ServerError) as exc:
            exc.hint = (f"{exc.hint}; " if exc.hint else "") + \
                "the product goes on without you, do not make it again: " \
                f"aistudio notebooklm product wait {nb} {product}"
            raise
        item = next((a for a in items if a["id"] == product), None)
        missing = missing + 1 if item is None else 0
        if item is not None and (item["status"] == "completed" or (
                draft_ends and item["status"] == "pending_review")):
            return item
        if item is not None and item["status"] == "failed":
            raise GenerationFailedError(
                f"NotebookLM could not make this {item['kind']}",
                hint=f"try again: aistudio notebooklm product retry {nb} {product} --max-quota N")
        if missing >= 5:  # a new product can take a moment to show up in the list
            raise NotFoundError(f"product {product} is not in the notebook")
        if clock() >= deadline:
            raise WaitTimeoutError(
                f"the product was still {item['status'] if item else 'not listed'} after "
                f"{timeout_s:g} s",
                hint="it goes on without you; do not make it again: "
                     f"aistudio notebooklm product wait {nb} {product}")
        await sleep(delay)
        delay = min(delay * 1.3, 20.0)


async def _product_rows(c: NotebookClient, nb: str) -> list[Any]:
    params = [[2], nb, 'NOT artifact.status = "ARTIFACT_STATUS_SUGGESTED"']
    return rows.artifact_rows(await c.call(Rpc.LIST_ARTIFACTS, params, notebook=nb, retry=True))


async def list_products(c: NotebookClient, nb: str, kind: str | None = None
                        ) -> list[dict[str, Any]]:
    items = [rows.parse_artifact(r) for r in await _product_rows(c, nb)]
    if kind in (None, "mind-map"):
        notes = rows.parse_notes(await c.call(Rpc.LIST_NOTES, [nb], notebook=nb, retry=True))
        items += [{"id": n["id"], "title": n["title"], "kind": "mind-map", "status": "completed",
                   "format": None, "length": None, "prompt": None, "seconds": None,
                   "source_ids": [],
                   "created_at": n["updated_at"], "stored_as": "note"}
                  for n in notes if n["is_mind_map"]]
    return [i for i in items if kind is None or i["kind"] == kind]


async def find_product(c: NotebookClient, ref: str, product: str) -> tuple[str, dict[str, Any]]:
    nb = await app.notebook_id(c, ref)
    return nb, app.pick(await list_products(c, nb), product, "product")


def _in_studio(item: dict[str, Any]) -> None:
    if item.get("stored_as") == "note":
        raise ValidationError("this older mind map is a note: it can only be downloaded, renamed "
                              "or deleted")


async def rename_product(c: NotebookClient, ref: str, product: str, title: str) -> dict[str, Any]:
    nb, item = await find_product(c, ref, product)
    if item.get("stored_as") == "note":
        content = await _note_content(c, nb, item["id"])
        await c.call(Rpc.UPDATE_NOTE, [nb, item["id"], [[[content, title, [], 0]]]], notebook=nb)
    else:
        await c.call(Rpc.RENAME_ARTIFACT, [[item["id"], title], [["title"]]], notebook=nb)
    return {**item, "title": title}


async def delete_product(c: NotebookClient, nb: str, item: dict[str, Any]) -> dict[str, Any]:
    if item.get("stored_as") == "note":
        return await app.delete_note(c, nb, item["id"])
    await c.call(Rpc.DELETE_ARTIFACT, [[2], item["id"]], notebook=nb)
    return {"id": item["id"], "deleted": True}


async def retry_product(c: NotebookClient, ref: str, product: str, *, max_quota: float | None,
                        wait_s: float | None = None, sleep: Sleep = asyncio.sleep,
                        clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    nb, item = await find_product(c, ref, product)
    _in_studio(item)
    if item["status"] != "failed":
        raise ValidationError(f"only a failed product can be tried again; this one is "
                              f"{item['status']}")
    price = await _allow(c, price_name(item["kind"], item["format"], item["length"]), max_quota)
    if max_quota is None:
        return {"notebook": nb, "id": item["id"], **_quoted(item["kind"], price)}
    started = rows.started_artifact(await c.call(
        Rpc.RETRY_ARTIFACT, [CREATE_OPTIONS, item["id"]], notebook=nb), Rpc.RETRY_ARTIFACT)
    result = {"notebook": nb, "kind": item["kind"], **started, "quota": price.to_dict()}
    return await _follow(c, nb, result, wait_s=wait_s, output=None, fmt=None, on_start=None,
                         sleep=sleep, clock=clock)


async def approve_draft(c: NotebookClient, ref: str, product: str, *, change: str | None = None,
                        max_quota: float | None, wait_s: float | None = None,
                        sleep: Sleep = asyncio.sleep,
                        clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Make the product from its draft; ``change`` is what to do differently from the draft."""
    nb, item = await find_product(c, ref, product)
    if item["status"] != "pending_review":
        raise ValidationError(f"{item['title'] or item['id']!r} is {item['status']}: it has no "
                              "draft to approve")
    if change is not None and not change.strip():
        raise ValidationError("say what to change, or leave --change out")
    price = await _allow(c, price_name(item["kind"], item["format"], item["length"]), max_quota)
    if max_quota is None:
        return {"notebook": nb, "id": item["id"], "draft": item["draft"],
                **_quoted(item["kind"], price)}
    reply = await c.call(Rpc.UPDATE_DRAFT, [CREATE_OPTIONS, item["id"],
                                            *([None, [[change]]] if change else [])], notebook=nb)
    started = rows.started_artifact([reply], Rpc.UPDATE_DRAFT)
    result = {"notebook": nb, "kind": item["kind"], **started, "quota": price.to_dict()}
    return await _follow(c, nb, result, wait_s=wait_s, output=None, fmt=None, on_start=None,
                         sleep=sleep, clock=clock, draft_ends=False)


@dataclass(frozen=True)
class Revision:
    """Changes to the pages of a deck or comic; pages are counted from 1."""

    changes: tuple[tuple[int, str], ...] = ()
    adds: tuple[tuple[int, str], ...] = ()  # (the page it comes after, or 0; what it shows)
    deletes: tuple[int, ...] = ()
    order: tuple[int, ...] = ()

    @property
    def made(self) -> int:
        """How many pictures NotebookLM draws for it."""
        return len(self.changes) + len(self.adds)


def revision_params(revision: Revision, count: int) -> list[Any]:
    """REVISE_SLIDE's change block: changed pages, new pages, and the new order, where a new
    page is -1 and a page left out is deleted."""
    named = [n for n, _ in (*revision.changes, *revision.adds)] + [*revision.deletes,
                                                                   *revision.order]
    if any(n > count for n in named) or any(n < 0 for n, _ in revision.adds) or any(
            n < 1 for n in (*revision.deletes, *(n for n, _ in revision.changes))):
        raise ValidationError(f"it has pages 1 to {count}")
    if any(not text.strip() for _, text in (*revision.changes, *revision.adds)):
        raise ValidationError("say what each changed or new page should show")
    kept = [n for n in range(1, count + 1) if n not in revision.deletes]
    order = list(revision.order) or kept
    if sorted(order) != kept:
        raise ValidationError("--order names every page you keep, once each")
    changed = [n for n, _ in revision.changes]
    if len(set(changed)) != len(changed) or set(changed) & set(revision.deletes):
        raise ValidationError("change a page once, and do not change one you delete")
    if any(after and after not in order for after, _ in revision.adds):
        raise ValidationError("a new page cannot come after one you delete")
    adds, pages = [], []
    for page in (0, *order):
        if page:
            pages.append(page - 1)
        for after, text in revision.adds:
            if after == page:
                adds.append([text])
                pages.append(-1)
    if not pages:
        raise ValidationError("at least one page has to stay")
    if not revision.changes and pages == list(range(count)):
        raise ValidationError("nothing to change: use --change, --add, --delete or --order")
    block: list[Any] = [[[n - 1, text] for n, text in revision.changes] or None, adds or None,
                        pages if pages != list(range(count)) else None]
    while block[-1] is None:
        block.pop()
    return block


async def revise_pages(c: NotebookClient, ref: str, product: str, revision: Revision, *,
                       max_quota: float | None, wait_s: float | None = None,
                       sleep: Sleep = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                       ) -> dict[str, Any]:
    """Change pages of a deck or comic; NotebookLM makes a new one and keeps the old."""
    nb, item = await find_product(c, ref, product)
    if item["kind"] not in ("slide-deck", "comic"):
        raise ValidationError(f"{item['title']!r} is a {item['kind']}, not a slide deck or comic")
    if item["status"] != "completed":
        raise ValidationError(f"{item['title'] or item['id']!r} is {item['status']}, not ready")
    row = next((r for r in await _product_rows(c, nb) if rows.text_at(r, 0) == item["id"]), None)
    count = len(rows.pages(row))
    if not count:
        raise ServerError("NotebookLM did not list the pages of this product")
    block = revision_params(revision, count)
    action = "revise-comic" if item["kind"] == "comic" else "revise-slide"
    price = await _allow(c, action, max_quota, times=max(1, revision.made))
    if max_quota is None:
        return {"notebook": nb, "id": item["id"], **_quoted(action, price)}
    started = rows.started_artifact(await c.call(
        Rpc.REVISE_SLIDE, [CREATE_OPTIONS, item["id"], block], notebook=nb), Rpc.REVISE_SLIDE)
    result = {"notebook": nb, "kind": item["kind"], **started, "revised_from": item["id"],
              "quota": price.to_dict()}
    return await _follow(c, nb, result, wait_s=wait_s, output=None, fmt=None, on_start=None,
                         sleep=sleep, clock=clock)


async def copy_products(c: NotebookClient, ref: str, products: tuple[str, ...], target: str
                        ) -> dict[str, Any]:
    nb = await app.notebook_id(c, ref)
    items = await list_products(c, nb)
    chosen = [app.pick(items, p, "product") for p in products]
    for item in chosen:
        _in_studio(item)
    to = await app.notebook_id(c, target)
    payload = await c.call(Rpc.COPY_ARTIFACTS, [OPTIONS, [i["id"] for i in chosen], to],
                           notebook=nb)
    copied = [rows.parse_artifact(r[1]) for r in rows.list_at(payload, 0)
              if rows.text_at(r, 1, 0)]
    if len(copied) != len(chosen):
        raise ServerError(f"NotebookLM copied {len(copied)} of {len(chosen)} products",
                          hint=f"look at the target: aistudio notebooklm product list {to}")
    return {"notebook": to, "copied": copied}


async def export_product(c: NotebookClient, ref: str, product: str, to: str | None,
                         title: str | None) -> dict[str, Any]:
    """Save a report to Google Docs or a data table to Google Sheets."""
    nb, item = await find_product(c, ref, product)
    if item["kind"] not in ("report", "data-table"):
        raise ValidationError(f"a {item['kind']} cannot be exported to Google Docs or Sheets")
    to = to or ("sheets" if item["kind"] == "data-table" else "docs")
    payload = await c.call(Rpc.EXPORT_ARTIFACT, [None, item["id"], None, title or item["title"],
                                                 2 if to == "sheets" else 1], notebook=nb)
    url = next((s for s in rows.strings(payload) if s.startswith("https://")), None)
    if url is None:
        raise ServerError("NotebookLM did not say where it saved the file",
                          hint="look in Google Drive before exporting again")
    return {"id": item["id"], "title": title or item["title"], "url": url}


async def choices(c: NotebookClient, ref: str) -> dict[str, Any]:
    nb = await app.notebook_id(c, ref)
    options, ideas = await asyncio.gather(
        c.call(Rpc.ARTIFACT_CHOICES, [OPTIONS, nb], notebook=nb, retry=True),
        c.call(Rpc.SUGGEST_REPORTS, [[2], nb], notebook=nb, retry=True))
    return {"notebook": nb, **rows.parse_choices(options),
            "report_ideas": rows.parse_report_ideas(ideas)}


# --- downloads ---------------------------------------------------------------------------------


def check_format(kind: str, fmt: str) -> None:
    allowed = FORMATS.get(kind, ())
    if fmt not in allowed:
        raise ValidationError(f"a {kind} cannot be saved as {fmt}",
                              hint=f"use {' or '.join(allowed)}" if allowed else None)


def file_name(title: str, suffix: str) -> str:
    name = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", title).strip(" .")
    name = re.sub(r"\s+", " ", name)
    while len(name.encode()) > 180:
        name = name[:-1]
    return f"{name.strip() or 'notebooklm'}{suffix}"


def _target(output: Path | None, item: dict[str, Any], fmt: str) -> Path:
    suffix = SUFFIXES.get(item["kind"], f".{fmt}")
    if output is None:
        return Path(file_name(item["title"], suffix))
    if output.is_dir() or str(output).endswith("/"):
        return output / file_name(item["title"], suffix)
    return output


async def _note_content(c: NotebookClient, nb: str, note: str) -> str:
    notes = rows.parse_notes(await c.call(Rpc.LIST_NOTES, [nb], notebook=nb, retry=True))
    return str(next((n["content"] for n in notes if n["id"] == note), ""))


def _plain(cell: str) -> str:
    """A CSV cell that a spreadsheet shows as text: the words come from other people's pages,
    and a cell such as ``=HYPERLINK(...)`` would run. Numbers and "- item" stay as they are."""
    return f"'{cell}" if re.match(r"(?s)[=@\t\r\n]|[+-]([A-Za-z$]|.*[(|!])", cell) else cell


def write_text(target: Path, text: str) -> None:
    """Write the whole file or nothing, and never through a link that is already there."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name[:40]}.", suffix=".part")
    part = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def check_target(target: Path, overwrite: bool) -> None:
    if (target.exists() or target.is_symlink()) and not overwrite:
        raise ValidationError(f"{target} already exists", hint="pass --overwrite or another -o")


async def _text_product(c: NotebookClient, nb: str, item: dict[str, Any], row: Any, fmt: str
                        ) -> str:
    kind = item["kind"]
    if kind == "report":
        text = rows.report_markdown(row)
        if text is None:
            raise ServerError("the report has no text")
        return text
    if kind in ("slide-deck", "comic"):
        text = rows.pages_markdown(row)
        if text is None:
            raise ServerError(f"the {kind} has no text")
        return f"# {item['title']}\n\n{text}"
    if kind == "interactive-report":
        text = rows.interactive_markdown(row, await _embedded(c, nb, rows.embedded_ids(row)))
        if text is None:
            raise ServerError("the report has no text")
        return f"# {item['title']}\n\n{text}"
    if kind == "data-table":
        table = rows.table_rows(row)
        if fmt == "json":
            head = table[0] if table else []
            return json.dumps([dict(zip(head, r, strict=False)) for r in table[1:]], indent=2,
                              ensure_ascii=False) + "\n"
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows([_plain(v) for v in r] for r in table)
        return out.getvalue()
    if item.get("stored_as") == "note":
        page, data = "", rows.app_json(await _note_content(c, nb, item["id"]))
    else:
        page, data = rows.app_data(await c.call(Rpc.GET_ARTIFACT_HTML, [item["id"]], notebook=nb,
                                                retry=True))
    if fmt == "html":
        if not page:
            raise ValidationError("this older mind map has no web page", hint="use json or md")
        return page
    if fmt == "md":
        return rows.app_markdown(kind, item["title"], data)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


async def _embedded(c: NotebookClient, nb: str, ids: list[str]) -> dict[str, str]:
    """A line for each product that a report offers to make (they are only suggestions)."""
    async def line(product: str) -> str:
        inner = rows.parse_artifact(rows.opt_index(await c.call(
            Rpc.GET_ARTIFACT_HTML, [product], notebook=nb, retry=True), 0))
        return f"> {inner['kind'].replace('-', ' ').capitalize()}: {inner['title']}"

    return dict(zip(ids, await asyncio.gather(*map(line, ids)), strict=True))


async def download(c: NotebookClient, ref: str, product: str, *, output: Path | None = None,
                   fmt: str | None = None, overwrite: bool = False) -> dict[str, Any]:
    nb, item = await find_product(c, ref, product)
    return await _save(c, nb, item, await _product_rows(c, nb), output, fmt, overwrite)


async def _save(c: NotebookClient, nb: str, item: dict[str, Any], product_rows: list[Any],
                output: Path | None, fmt: str | None, overwrite: bool) -> dict[str, Any]:
    if item["kind"] not in FORMATS:
        raise ValidationError(f"a {item['kind']} cannot be downloaded")
    fmt = fmt or FORMATS[item["kind"]][0]
    check_format(item["kind"], fmt)
    if item["status"] != "completed":
        raise ValidationError(f"{item['title'] or item['id']!r} is {item['status']}, not ready",
                              hint=f"aistudio notebooklm product wait {nb} {item['id']}")
    target = _target(output, item, fmt)
    check_target(target, overwrite)
    row = next((r for r in product_rows if rows.text_at(r, 0) == item["id"]), None)
    page = rows.site_html(row) if item["kind"] == "site" else None
    if (item["kind"] in ("audio", "video", "infographic", "slide-deck", "comic")
            and fmt != "md") or (item["kind"] == "site" and page is None):
        link = rows.artifact_links(row).get(fmt)
        if link is None:
            raise NotFoundError(f"this {item['kind']} has no {fmt} file",
                                hint="it may still be getting ready: run \"aistudio notebooklm "
                                     f"product download {nb} {item['id']}\" in a minute")
        await c.download(link, target, page=fmt == "html")
    else:
        text = page or await _text_product(c, nb, item, row, fmt)
        write_text(target, text)
    return {"id": item["id"], "title": item["title"], "kind": item["kind"], "format": fmt,
            "file": str(target.resolve()), "bytes": target.stat().st_size}


async def download_all(c: NotebookClient, ref: str, *, kind: str | None, folder: Path,
                       overwrite: bool = False) -> dict[str, Any]:
    """Every finished product (of one kind); one that fails is reported, not fatal."""
    nb = await app.notebook_id(c, ref)
    items = [i for i in await list_products(c, nb, kind)
             if i["status"] == "completed" and i["kind"] in FORMATS]
    product_rows = await _product_rows(c, nb)
    files: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    used: set[str] = set()
    for item in items:
        fmt = FORMATS[item["kind"]][0]
        name = file_name(item["title"], SUFFIXES.get(item["kind"], f".{fmt}"))
        if name.casefold() in used:
            stem, dot, ext = name.rpartition(".")
            name = f"{stem} ({item['id'][:8]}){dot}{ext}"
            if name.casefold() in used:
                name = f"{stem} ({item['id']}){dot}{ext}"
        used.add(name.casefold())
        try:
            files.append(await _save(c, nb, item, product_rows, folder / name, fmt, overwrite))
        except AIStudioError as exc:
            failed.append({"id": item["id"], "title": item["title"], "error": exc.message})
    return {"notebook": nb, "files": files, "failed": failed}


# --- research ----------------------------------------------------------------------------------


async def start_research(c: NotebookClient, ref: str, query: str, *, deep: bool, drive: bool,
                         max_quota: float | None) -> dict[str, Any]:
    """Fast research costs a fraction of a percent; deep research needs ``max_quota``."""
    if not query.strip():
        raise ValidationError("the research question is empty")
    if deep and drive:
        raise ValidationError("deep research searches the web only")
    nb = await app.notebook_id(c, ref)
    where = [query, 2 if drive else 1]
    if deep:
        price = await _allow(c, "deep-research", max_quota)
        if max_quota is None:
            return {"notebook": nb, **_quoted("deep-research", price)}
        payload = await c.call(Rpc.START_DEEP_RESEARCH, [None, [1], where, 5, nb], notebook=nb)
    else:
        if max_quota is not None:
            await _allow(c, "fast-research", max_quota)
        payload = await c.call(Rpc.START_FAST_RESEARCH, [where, None, 1, nb], notebook=nb)
    task = rows.text_at(payload, 0)
    if task is None:
        raise ServerError("NotebookLM did not start the research",
                          hint=f"check first: aistudio notebooklm research list {nb}")
    # A deep run is listed under its second id once it is running.
    ids = [i for i in (task, rows.text_at(payload, 1)) if i]
    return {"notebook": nb, "id": task, "ids": ids, "query": query,
            "mode": "deep" if deep else "fast", "status": "in_progress"}


async def list_research(c: NotebookClient, ref: str) -> dict[str, Any]:
    nb = await app.notebook_id(c, ref)
    payload = await c.call(Rpc.POLL_RESEARCH, [None, None, nb], notebook=nb, retry=True)
    return {"notebook": nb, "research": rows.parse_research(payload)}


async def find_research(c: NotebookClient, ref: str, task: str | None) -> tuple[str, Any]:
    """One research run by id or question; the newest when ``task`` is None."""
    data = await list_research(c, ref)
    runs = data["research"]
    if not runs:
        raise NotFoundError("this notebook has no research")
    if task is None:
        return data["notebook"], max(runs, key=lambda r: r["created_at"] or (
            "9" if r["status"] == "in_progress" else ""))
    return data["notebook"], app.pick(runs, task, "research", name="query")


async def wait_research(c: NotebookClient, ref: str, ids: list[str] | None, *, timeout_s: float,
                        sleep: Sleep = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                        ) -> dict[str, Any]:
    deadline = clock() + timeout_s
    delay, missing = 3.0, 0
    while True:
        data = await list_research(c, ref)
        runs = data["research"]
        run = next((r for r in runs if not ids or r["id"] in ids), None)
        if run is not None and run["status"] not in ("in_progress", "unknown"):
            return {"notebook": data["notebook"], **run}
        missing = missing + 1 if run is None else 0
        if missing >= 8:  # a new run can take a moment to show up in the list
            raise NotFoundError("the research is not in the notebook")
        if clock() >= deadline:
            raise WaitTimeoutError(
                f"the research was still running after {timeout_s:g} s",
                hint=f"it goes on: aistudio notebooklm research wait {data['notebook']}")
        await sleep(delay)
        delay = min(delay * 1.4, 20.0)


async def import_research(c: NotebookClient, ref: str, task: str | None, *,
                          urls: tuple[str, ...], limit: int | None, report: bool | None
                          ) -> dict[str, Any]:
    """Add a finished research run's sources to the notebook, and its report unless ``urls`` or
    ``report`` say otherwise. What the notebook already has is left out."""
    nb, run = await find_research(c, ref, task)
    if run["status"] != "completed":
        raise ValidationError(f"the research is {run['status']}")
    web = [s for s in run["sources"] if s["kind"] == "web" and s["url"]]
    if urls:
        missing = sorted(set(urls) - {s["url"] for s in web})
        if missing:
            raise ValidationError(f"not in this research: {', '.join(missing)}")
        web = [s for s in web if s["url"] in urls]
    web = list({s["url"]: s for s in reversed(web)}.values())[::-1]  # each link once
    present = await app.list_sources(c, nb)
    have = {s["url"] for s in present if s["url"]}
    titles = {s["title"] for s in present if not s["url"]}
    new = [s for s in web if s["url"] not in have][:limit]
    entries: list[Any] = [[None, None, [s["url"], s["title"]], *[None] * 7, 2] for s in new]
    if report or (report is None and not urls):
        docs = [s for s in run["sources"] if s["report"] and s["title"] not in titles]
        entries = [[None, [s["title"], s["report"]], None, 3, *[None] * 6, 3]
                   for s in docs[:1]] + entries
    if not entries:
        return {"notebook": nb, "research": run["id"], "imported": [], "count": 0,
                "already_there": len(web)}
    payload = await c.call(Rpc.IMPORT_RESEARCH, [None, [1], run["id"], nb, entries], notebook=nb,
                           timeout=300.0)
    imported = [{"id": rows.text_at(r, 0, 0), "title": rows.text_at(r, 1) or ""}
                for r in rows.list_at(payload, 0) if rows.text_at(r, 0, 0)]
    return {"notebook": nb, "research": run["id"], "imported": imported, "count": len(imported),
            "already_there": len(web) - len([s for s in web if s["url"] not in have])}


async def cancel_research(c: NotebookClient, nb: str, task: str) -> dict[str, Any]:
    await c.call(Rpc.CANCEL_RESEARCH, [None, None, task], notebook=nb)
    return {"notebook": nb, "id": task, "cancelled": True}


async def discover(c: NotebookClient, ref: str, query: str | None) -> dict[str, Any]:
    """Find sources at once, without saving a research run; no query means "surprise me"."""
    nb = await app.notebook_id(c, ref)
    mode = DISCOVERY["default" if query else "curious"]
    payload = await c.call(Rpc.DISCOVER_SOURCES, [[query or "", 1], None, mode, nb], notebook=nb,
                           timeout=300.0)
    return {"notebook": nb, "query": query, **rows.parse_discovery(payload)}
