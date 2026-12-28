"""Use cases for ``aistudio notebooklm``: notebooks, sources, chat, notes, labels and sharing.

Every function takes an open ``NotebookClient``; products (audio, video, slides, ...) and
research are in ``notebooklm_studio.py``.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from aistudio._notebooklm import rows
from aistudio._notebooklm.client import NotebookClient
from aistudio._notebooklm.wire import Rpc, frames, status_error, unreadable_change
from aistudio._rpc.wire import opt_index
from aistudio.exceptions import (
    AIStudioError,
    NotFoundError,
    ServerError,
    ValidationError,
    WaitTimeoutError,
)

_UUID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
_YOUTUBE = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                      "youtu.be"})
_DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{15,}$")
_DRIVE_PATH = re.compile(r"/(document|presentation|spreadsheets|file)/(?:u/\d+/)?d/([\w-]{15,})")
DRIVE_TYPES = {"doc": "application/vnd.google-apps.document",
               "slides": "application/vnd.google-apps.presentation",
               "sheet": "application/vnd.google-apps.spreadsheet", "pdf": "application/pdf"}
_DRIVE_BY_PATH = {"document": "doc", "presentation": "slides", "spreadsheets": "sheet"}
_REFUSED_FILES = {".html", ".htm", ".xhtml", ".doc", ".odt", ".rtf", ".tsv"}
_FILE_TYPES = {".md": "text/markdown", ".markdown": "text/markdown",
               ".epub": "application/epub+zip"}
MAX_FILE = 200 * (1 << 20)
_NO_CONTEXT: list[Any] = [None] * 9
OPTIONS: list[Any] = [2, None, None, [1, *_NO_CONTEXT, [1]]]
_GROUP_OPTIONS: list[Any] = [2, None, None, [1, *_NO_CONTEXT, [1, 3]]]
_COLLECTIONS = 3
GOALS = {"default": 1, "custom": 2, "learning-guide": 3}
LENGTHS = {"default": 1, "longer": 4, "shorter": 5}
ROLE_CODES = {"editor": 2, "viewer": 3}
Sleep = Callable[[float], Awaitable[None]]


@contextmanager
def _already_made(what: str, item: str) -> Iterator[None]:
    """A later step failed: say which half-made thing is in the notebook."""
    try:
        yield
    except AIStudioError as exc:
        exc.hint = f"the {what} {item} is in the notebook but not finished: look at it, or " \
                   "delete it, before running this again"
        raise


def nested(ids: list[str]) -> list[Any]:
    return [[[i]] for i in ids]


def pick(items: list[dict[str, Any]], ref: str, what: str, *, name: str = "title"
         ) -> dict[str, Any]:
    """The one item whose id, start of id, or exact name is ``ref``."""
    wanted = ref.strip()
    if not wanted:
        raise ValidationError(f"{what} cannot be empty")
    exact = [i for i in items if i["id"] == wanted]
    if exact:
        return exact[0]
    low = wanted.casefold()
    found = [i for i in items if (i.get(name) or "").casefold() == low]
    if not found and len(wanted) >= 4:
        found = [i for i in items if i["id"].casefold().startswith(low)]
    if len(found) == 1:
        return found[0]
    if found:
        raise ValidationError(f"{len(found)} items match {what} {ref!r}",
                              hint="use the full id: " + ", ".join(i["id"] for i in found[:5]))
    raise NotFoundError(f"no {what} matches {ref!r}")


# --- notebooks ---------------------------------------------------------------------------------


async def list_notebooks(c: NotebookClient) -> list[dict[str, Any]]:
    return rows.parse_notebooks(await c.call(Rpc.LIST_NOTEBOOKS, [None, 1, None, [2]], retry=True))


async def notebook_id(c: NotebookClient, ref: str) -> str:
    """A notebook's id from its id, link, exact title, or the start of its id."""
    value = ref.strip()
    if "://" in value:
        parsed = urlparse(value)
        match = re.search(r"/notebook/([0-9a-f-]{36})(?:/|$)", parsed.path, re.I)
        if parsed.hostname not in ("notebook.google.com", "notebooklm.google.com") or not match:
            raise ValidationError(f"{ref!r} is not a NotebookLM notebook link")
        return match.group(1).lower()
    if _UUID.match(value):
        return value.lower()
    return str(pick(await list_notebooks(c), value, "notebook")["id"])


async def _notebook_row(c: NotebookClient, nb: str) -> Any:
    payload = await c.call(Rpc.GET_NOTEBOOK, [nb, None, OPTIONS, None, 0], notebook=nb, retry=True)
    row = opt_index(payload, 0)
    if not isinstance(row, list) or rows.text_at(row, 2) is None:
        raise NotFoundError(f"no notebook {nb}")
    return row


async def get_notebook(c: NotebookClient, ref: str) -> dict[str, Any]:
    row = await _notebook_row(c, await notebook_id(c, ref))
    return {**rows.parse_notebook(row), "chat": rows.parse_chat_settings(row),
            "sources": [rows.parse_source(s) for s in rows.list_at(row, 1)]}


async def create_notebook(c: NotebookClient, title: str) -> dict[str, Any]:
    if not title.strip():
        raise ValidationError("the title cannot be empty")
    return rows.parse_notebook(await c.call(Rpc.CREATE_NOTEBOOK, [title, None, None, OPTIONS]))


async def update_notebook(c: NotebookClient, ref: str, *, title: str | None, emoji: str | None
                          ) -> dict[str, Any]:
    if not title and not emoji:
        raise ValidationError("give a new title or --emoji")
    nb = await notebook_id(c, ref)
    change: list[Any] = [None, title] + ([emoji] if emoji else [])
    await c.call(Rpc.UPDATE_NOTEBOOK, [nb, [[None, None, None, change]]])
    return rows.parse_notebook(await _notebook_row(c, nb))


async def copy_notebook(c: NotebookClient, ref: str, title: str) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    return rows.parse_notebook(await c.call(Rpc.COPY_NOTEBOOK, [OPTIONS, nb, title], notebook=nb,
                                            timeout=300.0))


async def delete_notebook(c: NotebookClient, nb: str) -> dict[str, Any]:
    await c.call(Rpc.DELETE_NOTEBOOK, [[nb], [2]])
    return {"id": nb, "deleted": True}


async def summarize(c: NotebookClient, ref: str) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    payload = await c.call(Rpc.SUMMARIZE, [nb, [2]], notebook=nb, retry=True)
    return {"id": nb, **rows.parse_summary(payload)}


# The kind of suggestion that each "Customize" dialog of the page asks for.
IDEAS = {"audio": 1, "brief-audio": 2, "immersive-audio": 12, "video": 7, "quiz": 8,
         "flashcards": 9}


async def suggest(c: NotebookClient, ref: str, *, about: str | None, sources: tuple[str, ...]
                  ) -> dict[str, Any]:
    nb, ids = await source_ids(c, ref, sources)
    prompts, steps = await asyncio.gather(
        c.call(Rpc.SUGGEST_PROMPTS, [OPTIONS, nb, [[i] for i in ids], 4, None, about or None],
               notebook=nb, retry=True),
        c.call(Rpc.SUGGEST_NEXT_STEPS, [None, nb, nested(ids)] if sources else [None, nb],
               notebook=nb, retry=True))
    return {"id": nb, "prompts": rows.parse_prompts(prompts),
            "questions": rows.parse_next_steps(steps)}


async def suggest_for(c: NotebookClient, ref: str, kind: str, *, about: str | None,
                      sources: tuple[str, ...], language: str | None) -> dict[str, Any]:
    """Prompts for one kind of product; an immersive audio also gets a show, voice and sound."""
    nb, ids = await source_ids(c, ref, sources)
    reply = await c.call(
        Rpc.SUGGEST_PROMPTS,
        [OPTIONS, nb, [[i] for i in ids], IDEAS[kind], None, about or None,
         language or await output_language(c) or "en"], notebook=nb, retry=True)
    ideas = rows.parse_shows(reply) if kind == "immersive-audio" else rows.parse_prompts(reply)
    return {"id": nb, "for": kind, "ideas": ideas}


# --- account -----------------------------------------------------------------------------------


async def usage(c: NotebookClient) -> dict[str, Any]:
    quota, settings = await asyncio.gather(
        c.call(Rpc.LIST_QUOTA, [None], retry=True),
        c.call(Rpc.GET_SETTINGS, [None, [1, *_NO_CONTEXT, [1]]], retry=True))
    return {**rows.parse_quota(quota), "limits": rows.parse_settings(settings)}


async def output_language(c: NotebookClient) -> str | None:
    settings = await c.call(Rpc.GET_SETTINGS, [None, [1, *_NO_CONTEXT, [1]]], retry=True)
    return rows.parse_settings(settings)["output_language"]


async def set_language(c: NotebookClient, code: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*", code):
        raise ValidationError(f"{code!r} is not a language code", hint="e.g. en, vi, zh_Hans")
    await c.call(Rpc.SET_SETTINGS, [[[None, [[None, None, None, None, [code]]]]]])
    now = await output_language(c)
    if now != code:
        raise ServerError(f"NotebookLM kept the language {now or 'default'}, not {code}")
    return {"output_language": now}


# --- sources -----------------------------------------------------------------------------------


async def list_sources(c: NotebookClient, nb: str) -> list[dict[str, Any]]:
    return [rows.parse_source(s) for s in rows.list_at(await _notebook_row(c, nb), 1)]


async def source_ids(c: NotebookClient, ref: str, wanted: tuple[str, ...]
                     ) -> tuple[str, list[str]]:
    """The notebook's id and the ids of its ``wanted`` sources (every ready source if none)."""
    nb = await notebook_id(c, ref)
    sources = await list_sources(c, nb)
    if wanted:
        return nb, list(dict.fromkeys(pick(sources, w, "source")["id"] for w in wanted))
    return nb, [s["id"] for s in sources if s["status"] != "error"]


async def find_source(c: NotebookClient, ref: str, source: str) -> tuple[str, dict[str, Any]]:
    nb = await notebook_id(c, ref)
    return nb, pick(await list_sources(c, nb), source, "source")


def _is_youtube(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        return len(parsed.path) > 1
    first = parsed.path.strip("/").split("/")[0]
    return host in _YOUTUBE and ("v" in parse_qs(parsed.query)
                                 or first in ("shorts", "embed", "live", "v"))


def _url_spec(url: str) -> list[Any]:
    if _is_youtube(url):
        return [*[None] * 7, [url], None, None, 1]
    return [None, None, [url], *[None] * 7, 1]


async def add_url(c: NotebookClient, nb: str, url: str) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValidationError(f"{url!r} is not a web address")
    payload = await c.call(Rpc.ADD_SOURCE, [[_url_spec(url)], nb, OPTIONS], notebook=nb)
    return _added(payload, url)


async def add_text(c: NotebookClient, nb: str, title: str, text: str) -> dict[str, Any]:
    if not text.strip():
        raise ValidationError("the text is empty")
    spec = [None, [title, text], None, 2, *[None] * 6, 1]
    return _added(await c.call(Rpc.ADD_SOURCE, [[spec], nb, OPTIONS], notebook=nb), title)


def _added(payload: Any, what: str) -> dict[str, Any]:
    found = rows.find_sources(payload)
    if len(found) != 1:
        raise unreadable_change(Rpc.ADD_SOURCE, (), f"the added source for {what!r}")
    return found[0]


async def add_file(c: NotebookClient, nb: str, path: Path, title: str | None = None
                   ) -> dict[str, Any]:
    name = title or path.name
    suffix = path.suffix.lower()
    if suffix in _REFUSED_FILES:
        raise ValidationError(f"NotebookLM does not take {suffix} files",
                              hint="convert it to PDF, DOCX, TXT or MD first")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc.strerror or exc}") from exc
    if not path.is_file() or not 0 < size <= MAX_FILE:
        raise ValidationError(f"{path} must be a file of up to {MAX_FILE >> 20} MB, not empty")
    kind = _FILE_TYPES.get(suffix) or mimetypes.guess_type(path.name)[0] or "text/plain"
    # The server reads the file type from the registered name, so it keeps its extension.
    source = rows.registered_source_id(
        await c.call(Rpc.ADD_SOURCE_FILE, [[[path.name]], nb, OPTIONS], notebook=nb), nb)
    with _already_made("source", source):
        await c.upload(path, notebook=nb, source_id=source, filename=path.name, content_type=kind)
        if title:
            await _rename(c, nb, source, title)
    return {"id": source, "title": name, "status": "processing"}


def drive_ref(ref: str) -> tuple[str, str | None, str | None]:
    """``(file id, type from its link, resource key)`` of a Drive id or link."""
    value = ref.strip()
    if _DRIVE_ID.match(value):
        return value, None, None
    parsed = urlparse(value)
    if parsed.scheme == "https" and (parsed.hostname or "").endswith(".google.com"):
        query = parse_qs(parsed.query)
        key = query.get("resourcekey", [None])[0]
        match = _DRIVE_PATH.search(parsed.path)
        if match:
            return match.group(2), _DRIVE_BY_PATH.get(match.group(1)), key
        file_id = query.get("id", [""])[0]
        if _DRIVE_ID.match(file_id):
            return file_id, None, key
    raise ValidationError(f"{ref!r} is not a Google Drive file id or link")


async def add_drive(c: NotebookClient, nb: str, ref: str, *, kind: str | None, title: str | None
                    ) -> dict[str, Any]:
    """Link a Google Doc, Slides, Sheet or PDF; any other Drive file is downloaded and uploaded."""
    file_id, from_link, key = drive_ref(ref)
    kind = kind or from_link
    if kind in DRIVE_TYPES:
        spec = [[file_id, DRIVE_TYPES[kind], 1, title or file_id], *[None] * 9, 1]
        params = [[spec], nb, [2], [1, *_NO_CONTEXT, [1]]]
        source = _added(await c.call(Rpc.ADD_SOURCE, params, notebook=nb), ref)
        if title and source["title"] != title:
            with _already_made("source", source["id"]):
                await _rename(c, nb, source["id"], title)
            source["title"] = title
        return source
    if not title or not Path(title).suffix:
        raise ValidationError("the Drive file's type is unknown",
                              hint="pass --drive-type doc|slides|sheet|pdf, or for another file "
                                   "pass --title with its name and extension (e.g. notes.docx)")
    query = {"id": file_id, "export": "download", "confirm": "t"}
    if key:
        query["resourcekey"] = key
    with tempfile.TemporaryDirectory(prefix="aistudio-") as folder:
        path = Path(folder) / Path(title).name
        await c.download(f"https://drive.usercontent.google.com/download?{urlencode(query)}", path,
                         limit=MAX_FILE)
        return await add_file(c, nb, path)


async def wait_sources(c: NotebookClient, nb: str, ids: list[str], *, timeout_s: float,
                       sleep: Sleep = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                       ) -> list[dict[str, Any]]:
    """Wait until every source is ready; one that failed stays in the result with its status."""
    deadline = clock() + timeout_s
    delay, looks = 2.0, 0
    while True:
        found = {s["id"]: s for s in await list_sources(c, nb)}
        states = [found.get(i, {"id": i, "title": "", "status": "missing"}) for i in ids]
        gone = [s["id"] for s in states if s["status"] == "missing"]
        looks = looks + 1 if gone else 0
        if looks >= 5:  # a new source can take a moment to show up in the list
            raise NotFoundError(f"not in the notebook any more: {', '.join(gone)}")
        waiting = [s for s in states if s["status"] not in ("ready", "error")]
        if not waiting:
            return states
        if clock() >= deadline:
            raise WaitTimeoutError(f"{len(waiting)} source(s) were still processing after "
                                   f"{timeout_s:g} s",
                                   hint=f"they are added; look again: "
                                        f"aistudio notebooklm source list {nb}")
        await sleep(delay)
        delay = min(delay * 1.5, 10.0)


async def _rename(c: NotebookClient, nb: str, source: str, title: str) -> None:
    await c.call(Rpc.UPDATE_SOURCE, [None, [source], [[[title]]]], notebook=nb)


async def rename_source(c: NotebookClient, ref: str, source: str, title: str) -> dict[str, Any]:
    nb, item = await find_source(c, ref, source)
    await _rename(c, nb, item["id"], title)
    return {**item, "title": title}


async def delete_sources(c: NotebookClient, nb: str, ids: list[str]) -> dict[str, Any]:
    await c.call(Rpc.DELETE_SOURCE, [[[i] for i in ids]], notebook=nb)
    return {"notebook": nb, "deleted": ids}


def junk_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sources that failed to load, and later copies of the same link or Drive file (the oldest
    stays: it is the one that may carry a title or a label)."""
    seen: set[str] = set()
    junk = []
    # The list is newest first; reversing it keeps the older one when two times are the same.
    for s in sorted(reversed(sources), key=lambda s: s["created_at"] or "9"):
        key = s["url"] or s["drive_id"]
        if s["status"] == "error":
            junk.append({**s, "reason": "failed to load"})
        elif key and key in seen:
            junk.append({**s, "reason": "duplicate"})
        elif key:
            seen.add(key)
    return junk


async def source_text(c: NotebookClient, ref: str, source: str, *, as_html: bool = False
                      ) -> dict[str, Any]:
    nb, item = await find_source(c, ref, source)
    fmt = [3] if as_html else [2]
    data = rows.parse_source_text(await c.call(
        Rpc.GET_SOURCE, [[item["id"]], fmt, fmt], notebook=nb, retry=True))
    text = data.pop("html") or "" if as_html else data["text"]
    data.pop("html", None)
    return {**item, **{k: v for k, v in data.items() if v is not None}, "text": text}


async def source_guide(c: NotebookClient, ref: str, source: str) -> dict[str, Any]:
    nb, item = await find_source(c, ref, source)
    payload = await c.call(Rpc.GET_SOURCE_GUIDE, [[[[item["id"]]]]], notebook=nb, retry=True)
    return {"id": item["id"], "title": item["title"], **rows.parse_source_guide(payload)}


async def search_sources(c: NotebookClient, ref: str, query: str, *, sources: tuple[str, ...],
                         limit: int) -> dict[str, Any]:
    if not query.strip():
        raise ValidationError("the search text is empty")
    nb, ids = await source_ids(c, ref, sources)
    params: list[Any] = [nb, query, None, [1]]
    if sources:
        params.append([[[i] for i in ids]])
    hits = rows.parse_chunks(await c.call(Rpc.SEARCH_SOURCES, params, notebook=nb, retry=True))
    return {"notebook": nb, "query": query, "hits": hits[:limit], "count": len(hits)}


async def refresh_source(c: NotebookClient, ref: str, source: str) -> dict[str, Any]:
    nb, item = await find_source(c, ref, source)
    try:
        await c.call(Rpc.REFRESH_SOURCE, [None, [item["id"]], [2]], notebook=nb)
    except ValidationError as exc:
        exc.hint = "NotebookLM reads only Google Drive sources again; add a changed page anew"
        raise
    return {**item, "refreshed": True}


async def source_is_fresh(c: NotebookClient, ref: str, source: str) -> dict[str, Any]:
    nb, item = await find_source(c, ref, source)
    payload = await c.call(Rpc.CHECK_SOURCE, [None, [item["id"]], [2]], notebook=nb, retry=True)
    return {"id": item["id"], "title": item["title"], "stale": not rows.parse_fresh(payload)}


async def append_source(c: NotebookClient, ref: str, source: str, text: str, heading: str
                        ) -> dict[str, Any]:
    nb, item = await find_source(c, ref, source)
    if not text.strip():
        raise ValidationError("the text is empty")
    await c.call(Rpc.APPEND_SOURCE, [None, [item["id"]], None, [None, [heading, text]]],
                 notebook=nb)
    return {**item, "appended": len(text)}


async def copy_sources(c: NotebookClient, ref: str, sources: tuple[str, ...], target: str
                       ) -> dict[str, Any]:
    nb, ids = await source_ids(c, ref, sources)
    to = await notebook_id(c, target)
    payload = await c.call(Rpc.COPY_SOURCES, [None, None, [[i] for i in ids], to], notebook=nb)
    copied = [rows.parse_source(opt_index(r, 1)) for r in rows.list_at(payload, 0)]
    return {"notebook": to, "copied": copied, "count": len(copied)}


async def list_books(c: NotebookClient) -> list[dict[str, Any]]:
    return rows.parse_books(await c.call(Rpc.LIST_BOOKS, [None, 1], retry=True))


async def add_book(c: NotebookClient, ref: str, book: str) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    item = pick(await list_books(c), book, "book")
    if item["blocked"]:
        raise ValidationError(f"the publisher does not allow {item['title']!r} in NotebookLM")
    spec: list[Any] = [None] * 16
    spec[10] = 1
    spec[15] = [1, item["id"], item["title"], item["description_html"], item["cover_url"],
                item["kind"], item["authors"]]
    payload = await c.call(Rpc.ADD_SOURCES_ASYNC, [[spec], nb, OPTIONS], notebook=nb)
    return {"id": rows.registered_source_id(payload, nb), "title": item["title"],
            "status": "processing"}


# --- chat --------------------------------------------------------------------------------------


def read_answer(text: str) -> dict[str, Any]:
    """The final answer of a streamed reply. A reply without one is never reported as empty."""
    best: dict[str, Any] | None = None
    steps: list[str] = []
    for entry in frames(text):
        if entry[0] != "wrb.fr":
            continue
        inner = opt_index(entry, 2)
        if not isinstance(inner, str):
            err = status_error("the question", opt_index(entry, 5))
            if err is not None:
                raise err
            continue
        try:
            payload = json.loads(inner)
        except ValueError:
            continue
        steps = rows.parse_next_steps(opt_index(payload, 5)) or steps
        chunk = rows.parse_answer(payload)
        if chunk is None or not chunk["is_answer"]:
            continue
        if best is None or chunk["final"] or (
                not best["final"] and len(chunk["answer"]) >= len(best["answer"])):
            best = chunk
    if best is None:
        raise ServerError("NotebookLM's reply held no answer",
                          hint="see the chat: aistudio notebooklm history NOTEBOOK")
    return {**{k: best[k] for k in ("answer", "chat_id", "references", "final")},
            "next_steps": steps}


async def last_chat(c: NotebookClient, nb: str) -> str | None:
    return rows.parse_last_chat(await c.call(Rpc.LAST_CHAT, [[], None, nb, 1], notebook=nb,
                                             retry=True))


async def chat_turns(c: NotebookClient, nb: str, chat: str, limit: int) -> list[dict[str, Any]]:
    return rows.parse_turns(await c.call(Rpc.CHAT_TURNS, [[], None, None, chat, limit],
                                         notebook=nb, retry=True))


async def ask(c: NotebookClient, ref: str, question: str, *, sources: tuple[str, ...] = (),
              follow_up: bool = True, save_as_note: str | None = None) -> dict[str, Any]:
    """Ask the notebook's sources. The question continues the notebook's own chat, as on the
    page; with ``follow_up`` off the model is not shown the earlier messages."""
    if not question.strip():
        raise ValidationError("the question is empty")
    nb, ids = await source_ids(c, ref, sources)
    if not ids:
        raise ValidationError("the notebook has no source to ask",
                              hint=f"add one: aistudio notebooklm source add {nb} URL")
    chat = await last_chat(c, nb)
    history: list[Any] = []
    if chat and follow_up:
        turns = await chat_turns(c, nb, chat, 20)
        for turn in turns:
            history.append([turn["text"], None, 1 if turn["role"] == "user" else 2])
        history.reverse()
    reply = read_answer(await c.chat([nested(ids), question, history or None, [2, None, [1], [1]],
                                      chat, None, None, nb, 1]))
    result = {"notebook": nb, "question": question, **reply}
    if not reply["final"]:
        result["warnings"] = ["the answer may be cut short: NotebookLM never marked it finished"]
    if save_as_note is not None:
        result["note"] = await create_note(c, nb, save_as_note or question[:80], reply["answer"])
    return result


async def history(c: NotebookClient, ref: str, limit: int) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    chat = await last_chat(c, nb)
    return {"notebook": nb, "chat_id": chat,
            "messages": await chat_turns(c, nb, chat, limit) if chat else []}


async def delete_chat(c: NotebookClient, nb: str) -> dict[str, Any]:
    chat = await last_chat(c, nb)
    if chat is None:
        return {"notebook": nb, "deleted": None}
    await c.call(Rpc.DELETE_CHAT, [[], chat, None, 1], notebook=nb)
    return {"notebook": nb, "deleted": chat}


async def configure_chat(c: NotebookClient, ref: str, *, goal: str | None, prompt: str | None,
                         length: str | None) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    now = rows.parse_chat_settings(await _notebook_row(c, nb))
    if goal is None and prompt is None and length is None:
        return {"notebook": nb, **now}
    goal = "custom" if prompt else goal or now["goal"]
    prompt = prompt or (now["prompt"] if goal == "custom" else None)
    length = length or now["length"]
    if goal == "custom" and not prompt:
        raise ValidationError("a custom goal needs --prompt")
    if goal not in GOALS or length not in LENGTHS:
        raise ValidationError(f"this notebook's chat setting ({goal}, {length}) is new to aistudio",
                              hint="pass both --goal and --length")
    settings = [[GOALS[goal], prompt] if goal == "custom" else [GOALS[goal]], [LENGTHS[length]]]
    await c.call(Rpc.UPDATE_NOTEBOOK, [nb, [[*[None] * 7, settings]]], notebook=nb)
    return {"notebook": nb, **rows.parse_chat_settings(await _notebook_row(c, nb))}


# --- notes -------------------------------------------------------------------------------------


async def list_notes(c: NotebookClient, nb: str) -> list[dict[str, Any]]:
    notes = rows.parse_notes(await c.call(Rpc.LIST_NOTES, [nb], notebook=nb, retry=True))
    return [{k: v for k, v in n.items() if k != "is_mind_map"} for n in notes
            if not n["is_mind_map"]]


async def find_note(c: NotebookClient, ref: str, note: str) -> tuple[str, dict[str, Any]]:
    nb = await notebook_id(c, ref)
    return nb, pick(await list_notes(c, nb), note, "note")


async def create_note(c: NotebookClient, ref: str, title: str, content: str) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    created = rows.note_id(await c.call(Rpc.CREATE_NOTE, [nb, "", [1], None, title], notebook=nb))
    # The create call ignores the text, so the note is filled by an update.
    with _already_made("note", created):
        await c.call(Rpc.UPDATE_NOTE, [nb, created, [[[content, title, [], 0]]]], notebook=nb)
    return {"id": created, "title": title, "notebook": nb}


async def update_note(c: NotebookClient, ref: str, note: str, *, title: str | None,
                      content: str | None) -> dict[str, Any]:
    if title is None and content is None:
        raise ValidationError("give --title or new text")
    nb, item = await find_note(c, ref, note)
    title = item["title"] if title is None else title
    content = item["content"] if content is None else content
    await c.call(Rpc.UPDATE_NOTE, [nb, item["id"], [[[content, title, [], 0]]]], notebook=nb)
    return {**item, "title": title, "content": content}


async def delete_note(c: NotebookClient, nb: str, note: str) -> dict[str, Any]:
    await c.call(Rpc.DELETE_NOTE, [nb, None, [note]], notebook=nb)
    return {"id": note, "deleted": True}


# --- labels (groups of sources) and collections (groups of notebooks) ---------------------------


async def list_labels(c: NotebookClient, nb: str) -> list[dict[str, Any]]:
    payload = await c.call(Rpc.LIST_LABELS, [OPTIONS, nb], notebook=nb, retry=True)
    return rows.parse_groups(rows.list_at(payload, 0), "source_ids")


async def create_label(c: NotebookClient, ref: str, name: str, emoji: str) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    before = {g["id"] for g in await list_labels(c, nb)}
    await c.call(Rpc.CREATE_LABEL, [OPTIONS, nb, None, None, None, [[name, emoji]]], notebook=nb)
    return _new_group(before, await list_labels(c, nb), name)


def _new_group(before: set[str], after: list[dict[str, Any]], name: str) -> dict[str, Any]:
    new = [g for g in after if g["id"] not in before and g["name"] == name]
    if len(new) != 1:
        raise ServerError(f"NotebookLM did not show the new group {name!r}",
                          hint="list the groups before creating it again")
    return new[0]


async def generate_labels(c: NotebookClient, ref: str, *, all_sources: bool) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    await c.call(Rpc.CREATE_LABEL, [OPTIONS, nb, None, None, [all_sources]], notebook=nb)
    labels = await list_labels(c, nb)
    return {"notebook": nb, "labels": labels, "count": len(labels)}


async def update_label(c: NotebookClient, ref: str, label: str, *, name: str | None = None,
                       emoji: str | None = None, add: tuple[str, ...] = (),
                       remove: tuple[str, ...] = ()) -> dict[str, Any]:
    if name is not None and not name.strip():
        raise ValidationError("the name cannot be empty")
    nb = await notebook_id(c, ref)
    item = pick(await list_labels(c, nb), label, "label", name="name")
    changes: list[list[Any]] = []
    if name is not None or emoji is not None:
        changes.append([[name or item["name"], item["emoji"] or "" if emoji is None else emoji]])
    if add or remove:
        sources = await list_sources(c, nb)
        changes += [[None, [[pick(sources, s, "source")["id"]]]] for s in add]
        changes += [[None, None, [[pick(sources, s, "source")["id"]]]] for s in remove]
    if not changes:
        raise ValidationError("nothing to change")
    for change in changes:
        await c.call(Rpc.UPDATE_LABEL, [OPTIONS, nb, item["id"], [change]], notebook=nb)
    return pick(await list_labels(c, nb), item["id"], "label", name="name")


async def delete_label(c: NotebookClient, nb: str, label: str) -> dict[str, Any]:
    await c.call(Rpc.DELETE_LABEL, [OPTIONS, nb, [label]], notebook=nb)
    return {"id": label, "deleted": True}


async def list_collections(c: NotebookClient) -> list[dict[str, Any]]:
    payload = await c.call(Rpc.LIST_LABELS, [_GROUP_OPTIONS, None, _COLLECTIONS], retry=True)
    return rows.parse_groups(rows.list_at(payload, 1), "notebook_ids")


async def create_collection(c: NotebookClient, name: str) -> dict[str, Any]:
    before = {g["id"] for g in await list_collections(c)}
    options = [2, None, [1], [1, *_NO_CONTEXT, [1, 3]]]
    await c.call(Rpc.CREATE_LABEL, [options, None, None, None, None, [[name]], _COLLECTIONS])
    return _new_group(before, await list_collections(c), name)


async def update_collection(c: NotebookClient, ref: str, *, name: str | None = None,
                            emoji: str | None = None, add: tuple[str, ...] = (),
                            remove: tuple[str, ...] = ()) -> dict[str, Any]:
    if name is not None and not name.strip():
        raise ValidationError("the name cannot be empty")
    item = pick(await list_collections(c), ref, "collection", name="name")
    changes: list[Any] = []
    if name is not None or emoji is not None:
        icon = item["emoji"] if emoji is None else emoji
        changes.append([[[name or item["name"]] + ([icon] if icon is not None else [])]])
    for notebook in add:
        changes.append([[None, None, None, [[await notebook_id(c, notebook)]]], []])
    for notebook in remove:
        changes.append([[None, None, None, None, [[await notebook_id(c, notebook)]]], []])
    if not changes:
        raise ValidationError("nothing to change")
    for change in changes:
        await c.call(Rpc.UPDATE_LABEL, [_GROUP_OPTIONS, None, item["id"], change, _COLLECTIONS])
    return pick(await list_collections(c), item["id"], "collection", name="name")


async def delete_collection(c: NotebookClient, collection: str) -> dict[str, Any]:
    await c.call(Rpc.DELETE_LABEL, [_GROUP_OPTIONS, None, [collection], _COLLECTIONS])
    return {"id": collection, "deleted": True}


# --- sharing -----------------------------------------------------------------------------------


async def sharing(c: NotebookClient, ref: str) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    payload = await c.call(Rpc.GET_SHARING, [nb, [2]], notebook=nb, retry=True)
    return {"notebook": nb, **rows.parse_sharing(payload, nb)}


async def set_public(c: NotebookClient, ref: str, public: bool) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    access = 1 if public else 0
    await c.call(Rpc.SHARE_NOTEBOOK, [[[nb, None, [access], [access, ""]]], 1, None, [2]],
                 notebook=nb)
    state = await sharing(c, nb)
    if state["public"] != public:
        raise ServerError("NotebookLM did not change who can open the notebook")
    return state


async def set_view(c: NotebookClient, ref: str, chat_only: bool) -> dict[str, Any]:
    nb = await notebook_id(c, ref)
    change = [*[None] * 8, [[1 if chat_only else 0]]]
    await c.call(Rpc.UPDATE_NOTEBOOK, [nb, [change]], notebook=nb)
    return {"notebook": nb, "view": "chat" if chat_only else "full"}


async def share_with(c: NotebookClient, ref: str, emails: tuple[str, ...], *, role: str | None,
                     notify: bool = False, message: str = "") -> dict[str, Any]:
    """Give people ``role``, or take their access away (``role`` None)."""
    bad = [e for e in emails if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e)]
    if bad or not emails:
        raise ValidationError(f"not an email address: {', '.join(bad) or '(none given)'}")
    nb = await notebook_id(c, ref)
    code = ROLE_CODES[role] if role else 4
    people = [[email, None, code] for email in dict.fromkeys(emails)]
    note = [0 if message or not role else 1, message]
    await c.call(Rpc.SHARE_NOTEBOOK, [[[nb, people, None, note]], 1 if notify else 0, None, [2]],
                 notebook=nb)
    state = await sharing(c, nb)
    now = {(p["email"] or "").casefold(): p["role"] for p in state["people"]}
    wrong = [e for e in emails if now.get(e.casefold()) != role]
    if wrong:
        raise ServerError(f"NotebookLM does not show the change for {', '.join(wrong)}",
                          hint="look at \"aistudio notebooklm share status\" before trying again; "
                               "an invitation may already have been sent")
    return state
