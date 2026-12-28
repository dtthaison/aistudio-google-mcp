"""Pure parsers: NotebookLM's reply lists to the plain dicts the commands print."""

from __future__ import annotations

import base64
import html
import json
import re
from datetime import datetime, timezone
from typing import Any

from aistudio._notebooklm.wire import BASE_URL, Rpc, unreadable_change
from aistudio._rpc.wire import opt_index
from aistudio.exceptions import SchemaDriftError

ROLES = {1: "owner", 2: "editor", 3: "viewer"}
SOURCE_TYPES = {
    1: "google_doc", 2: "google_slides", 3: "pdf", 4: "text", 5: "web_page", 6: "powerpoint",
    7: "google_sheet", 8: "markdown", 9: "youtube", 10: "media", 11: "docx", 12: "excel",
    13: "image", 14: "google_drive", 15: "gmail", 16: "csv", 17: "epub", 18: "gemini_chat",
    19: "ai_mode_chat", 20: "play_book",
}
SOURCE_STATUS = {1: "processing", 2: "ready", 3: "error", 5: "preparing"}
ARTIFACT_STATUS = {1: "pending", 2: "in_progress", 3: "completed", 4: "failed", 5: "suggested",
                   6: "pending_review", 7: "scheduled"}
ARTIFACT_KINDS = {1: "audio", 2: "report", 3: "video", 5: "mind-map", 7: "infographic",
                  8: "slide-deck", 9: "data-table", 10: "file", 11: "interactive-report",
                  12: "comic"}
_APP_KINDS = {1: "flashcards", 2: "quiz", 4: "mind-map"}  # kind 4 holds three page apps
VIDEO_LOOKS = {1: "explainer", 2: "brief", 3: "cinematic", 4: "short"}
AUDIO_LOOKS = {1: "deep-dive", 2: "brief", 3: "critique", 4: "debate", 6: "immersive"}
REPORT_LOOKS = {1: "learning-overview", 2: "executive-overview"}
COMIC_SIZES = {1: "one-page", 2: "medium", 3: "long"}
_PROMPT_AT = {1: (6, 1, 0), 2: (7, 1, 5), 3: (8, 2, 2), 4: (9, 1, 2), 7: (14, 0, 0),
              8: (16, 0, 0), 9: (18, 1, 0), 10: (24, 5, 1), 11: (34, 1, 0),
              12: (38, 0, 0)}
CHAT_GOALS = {1: "default", 2: "custom", 3: "learning-guide"}
CHAT_LENGTHS = {1: "default", 4: "longer", 5: "shorter"}
# NotebookLM's own action codes; codes it added since are shown by number.
ACTIONS = {
    1: "audio", 2: "video", 3: "video-cinematic", 4: "video-short", 5: "infographic",
    6: "slide-deck", 7: "report", 8: "data-table", 9: "flashcards", 10: "quiz", 11: "mind-map",
    12: "canvas", 13: "revise-slide", 14: "edit-flashcards", 15: "deep-research",
    17: "fast-research", 18: "ask", 21: "source-guide", 22: "suggestions",
    # Matched to the estimate the page shows for the same options (2026-12-28).
    25: "site", 26: "comic-one-page", 27: "comic", 28: "comic-long", 29: "revise-comic",
    30: "audio-immersive",
}
WINDOWS = {1: "five_hour", 2: "weekly"}
RESEARCH_STATUS = {1: "in_progress", 2: "completed", 3: "no_results", 4: "cancelled",
                   6: "completed"}


def text_at(row: Any, *path: int) -> str | None:
    value = opt_index(row, *path)
    return value if isinstance(value, str) and value else None


def int_at(row: Any, *path: int) -> int | None:
    value = opt_index(row, *path)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def list_at(row: Any, *path: int) -> list[Any]:
    value = opt_index(row, *path)
    return value if isinstance(value, list) else []


def time_at(row: Any, *path: int) -> str | None:
    """An ISO time from a ``[seconds, nanos]`` pair."""
    seconds = int_at(row, *path, 0)
    if not seconds:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def notebook_url(notebook_id: str) -> str:
    return f"{BASE_URL}/notebook/{notebook_id}"


# --- notebooks ---------------------------------------------------------------------------------


def parse_notebook(row: Any) -> dict[str, Any]:
    notebook_id = text_at(row, 2)
    if notebook_id is None:
        raise SchemaDriftError(Rpc.GET_NOTEBOOK.value, (2,), "notebook id")
    return {
        "id": notebook_id,
        "title": (text_at(row, 0) or "").replace("thought\n", "").strip(),
        "emoji": text_at(row, 3),
        "role": ROLES.get(int_at(row, 5, 0) or 0, "unknown"),
        "sources_count": len(list_at(row, 1)),
        "created_at": time_at(row, 5, 8),
        "last_viewed_at": time_at(row, 5, 5),
        "url": notebook_url(notebook_id),
    }


def parse_notebooks(payload: Any) -> list[dict[str, Any]]:
    if payload is None or payload == []:
        return []
    rows = opt_index(payload, 0)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise SchemaDriftError(Rpc.LIST_NOTEBOOKS.value, (0,), "notebook list")
    return [parse_notebook(row) for row in rows]


def parse_chat_settings(row: Any) -> dict[str, Any]:
    block = opt_index(row, 7)
    goal = int_at(block, 0, 0) or 1
    length = int_at(block, 1, 0) or 1
    return {"goal": CHAT_GOALS.get(goal, f"code {goal}"), "prompt": text_at(block, 0, 1),
            "length": CHAT_LENGTHS.get(length, f"code {length}")}


def parse_summary(payload: Any) -> dict[str, Any]:
    topics = [{"question": text_at(t, 0) or "", "prompt": text_at(t, 1) or ""}
              for t in list_at(payload, 0, 1, 0)]
    return {"summary": text_at(payload, 0, 0, 0) or "", "topics": topics}


def parse_prompts(payload: Any) -> list[dict[str, str]]:
    def clean(value: str | None) -> str:
        return re.sub(r"^\s*[-*+]\s+", "", value or "").strip()

    return [{"title": clean(text_at(r, 0)), "prompt": clean(text_at(r, 1))}
            for r in list_at(payload, 0) if text_at(r, 1)]


def parse_shows(payload: Any) -> list[dict[str, Any]]:
    """Ideas for an immersive audio: slot 3 holds the show type, then a voice and a soundscape."""
    return [{**idea, "show": text_at(r, 3, 0), "voice": text_at(r, 3, 1, 1),
             "soundscape": text_at(r, 3, 1, 2)}
            for r in list_at(payload, 0) for idea in parse_prompts([[r]])]


def parse_next_steps(payload: Any) -> list[str]:
    return [q for q in (text_at(r, 0) for r in list_at(payload, 0)) if q]


# --- account -----------------------------------------------------------------------------------


def parse_settings(payload: Any) -> dict[str, Any]:
    language = text_at(payload, 0, 2, 4, 0)
    return {"output_language": language, "notebook_limit": int_at(payload, 0, 1, 1),
            "source_limit": int_at(payload, 0, 1, 2)}


def _percent(row: Any, *path: int) -> float | None:
    value = opt_index(row, *path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 6)


def parse_quota(payload: Any) -> dict[str, Any]:
    """How much of each window is used and what one run of each action costs, in percent."""
    windows: dict[str, Any] = {}
    for row in sorted(list_at(payload, 1), key=lambda r: int_at(r, 4) or 0):
        code = int_at(row, 4)
        name = WINDOWS.get(code or 0, f"window_{code}")
        used, left = _percent(row, 6), _percent(row, 7)
        if used is None and left is not None:  # nothing used yet: the server leaves it out
            used = 100 - left
        windows[name] = {"used_percent": None if used is None else round(used, 3),
                         "remaining_percent": None if left is None else round(left, 3),
                         "resets_at": time_at(row, 5)}
    actions = []
    for row in list_at(payload, 3):
        code = int_at(row, 0)
        actions.append({"code": code, "action": ACTIONS.get(code or 0),
                        "available": opt_index(row, 1), "cost_percent": _percent(row, 5)})
    return {"windows": windows, "actions": actions}


# --- sources -----------------------------------------------------------------------------------


def _source_id(envelope: Any) -> str | None:
    """A plain id, ``[id]``, or a Drive envelope ``[None, _, [id]]``."""
    if isinstance(envelope, str):
        return envelope or None
    return text_at(envelope, 0) or text_at(envelope, 2, 0)


def parse_source(row: Any) -> dict[str, Any]:
    source_id = _source_id(opt_index(row, 0))
    if source_id is None:
        raise SchemaDriftError(Rpc.GET_NOTEBOOK.value, (0,), "source id")
    code = int_at(row, 2, 4)
    mime = text_at(row, 2, 19) or text_at(row, 2, 9, 2)
    if code == 14 and mime == "application/pdf":
        code = 3
    elif code == 14 and mime == "application/vnd.google-apps.spreadsheet":
        code = 7
    status = int_at(row, 3, 1)
    return {
        "id": source_id,
        "title": text_at(row, 1) or "",
        "type": SOURCE_TYPES.get(code or 0, "unknown"),
        "status": SOURCE_STATUS.get(status or 0, "unknown"),
        "url": text_at(row, 2, 7, 0) or text_at(row, 2, 5, 0),
        "drive_id": text_at(row, 2, 0, 0) or text_at(row, 2, 9, 0),
        "words": int_at(row, 2, 1),
        "created_at": time_at(row, 2, 2),
    }


def _is_source(value: Any) -> bool:
    if not isinstance(value, list) or len(value) < 2:
        return False  # a bare [id] could be anything, such as the notebook
    title = value[1]
    return _source_id(opt_index(value, 0)) is not None and (title is None or isinstance(title, str))


def find_sources(payload: Any, depth: int = 4) -> list[dict[str, Any]]:
    """Source rows of a reply that wraps them in a varying number of lists."""
    if _is_source(payload):
        return [parse_source(payload)]
    if depth == 0 or not isinstance(payload, list):
        return []
    found: list[dict[str, Any]] = []
    for item in payload:
        found += find_sources(item, depth - 1)
        if found and not isinstance(opt_index(item, 0), list):
            break
    return found


def registered_source_id(payload: Any, notebook_id: str) -> str:
    """The id inside ADD_SOURCE_FILE's reply (its first UUID that is not the notebook's)."""
    for found in re.findall(r'"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"',
                            json.dumps(payload)):
        if found != notebook_id:
            return str(found)
    raise unreadable_change(Rpc.ADD_SOURCE_FILE, (), "the new source's id")


def strings(value: Any) -> list[str]:
    """Every non-empty string in nested lists, in order (iterative: documents nest deeply)."""
    out: list[str] = []
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if item:
                out.append(item)
        elif isinstance(item, list):
            stack.extend(reversed(item))
    return out


def parse_source_text(payload: Any) -> dict[str, Any]:
    if not isinstance(opt_index(payload, 0), list):
        raise SchemaDriftError(Rpc.GET_SOURCE.value, (0,), "source")
    source = parse_source(payload[0])
    return {**source, "text": "\n".join(strings(opt_index(payload, 3, 0))),
            "html": text_at(payload, 4, 1)}


def parse_source_guide(payload: Any) -> dict[str, Any]:
    keywords = [k for k in list_at(payload, 0, 0, 2, 0) if isinstance(k, str)]
    return {"summary": text_at(payload, 0, 0, 1, 0) or "", "keywords": keywords}


def parse_chunks(payload: Any) -> list[dict[str, Any]]:
    """Search hits, best first (rank 1 is the best)."""
    hits = []
    for row in list_at(payload, 0):
        for chunk in list_at(row, 1):
            text = "".join(strings(opt_index(chunk, 0)))
            if text:
                hits.append({"source_id": text_at(row, 0), "rank": int_at(chunk, 1) or 0,
                             "start": int_at(chunk, 2, 0, 1), "end": int_at(chunk, 2, 0, 2),
                             "text": text})
    return sorted(hits, key=lambda h: h["rank"] or 1 << 30)


def parse_fresh(payload: Any) -> bool:
    if isinstance(payload, bool):
        return payload
    if payload == [] or payload is None:
        return True
    flag = opt_index(payload, 0, 1)
    if isinstance(flag, bool):
        return flag
    raise SchemaDriftError(Rpc.CHECK_SOURCE.value, (0, 1), "freshness flag")


def parse_books(payload: Any) -> list[dict[str, Any]]:
    rows = list_at(payload, 0)
    return [{"id": row[0], "title": text_at(row, 2), "description_html": text_at(row, 3),
             "cover_url": text_at(row, 4), "blocked": bool(opt_index(row, 5)),
             "authors": [a for a in list_at(row, 7) if isinstance(a, str)],
             "kind": opt_index(row, 8)}
            for row in rows if text_at(row, 0)]


# --- chat --------------------------------------------------------------------------------------


def _citations(answer: Any) -> list[dict[str, Any]]:
    refs = []
    for number, cite in enumerate(list_at(answer, 4, 3), start=1):
        detail = opt_index(cite, 1)
        # [5] starts with [[source id], passage id]; [4] holds the passage, a block per paragraph.
        source_ids = strings(opt_index(detail, 5))
        paragraphs = ("".join(strings(block)) for group in list_at(detail, 4)
                      for block in (group if isinstance(group, list) else []))
        refs.append({"number": number, "source_id": source_ids[0] if source_ids else None,
                     "text": "\n".join(p for p in paragraphs if p)})
    return refs


def parse_answer(payload: Any) -> dict[str, Any] | None:
    """One streamed chunk ``[[text, _, [chat, turn, code], reason, doc], ...]``. Only a chunk
    marked 1 is the answer; the others show the model's progress."""
    answer = opt_index(payload, 0)
    text = text_at(answer, 0)
    if text is None:
        return None
    return {"answer": text, "chat_id": text_at(answer, 2, 0), "references": _citations(answer),
            "is_answer": opt_index(answer, 4, 4) == 1, "final": opt_index(payload, 4) is True,
            "next_steps": parse_next_steps(opt_index(payload, 5))}


def parse_last_chat(payload: Any) -> str | None:
    for group in payload if isinstance(payload, list) else []:
        for chat in group if isinstance(group, list) else []:
            if text_at(chat, 0):
                return chat[0]
    return None


def parse_turns(payload: Any) -> list[dict[str, Any]]:
    """The chat's messages, oldest first (the server sends the newest first)."""
    turns: list[dict[str, Any]] = []
    for row in reversed(list_at(payload, 0)):
        role = int_at(row, 2)
        if role == 1:
            turns.append({"role": "user", "text": text_at(row, 3) or "",
                          "created_at": time_at(row, 1)})
        elif role == 2:
            turns.append({"role": "notebooklm", "text": text_at(row, 4, 0, 0) or "",
                          "references": _citations(opt_index(row, 4, 0)),
                          "created_at": time_at(row, 1)})
    return turns


# --- notes, labels, collections ----------------------------------------------------------------


def parse_notes(payload: Any) -> list[dict[str, Any]]:
    """Notes only: old mind maps live in the same list and are listed with the products."""
    notes = []
    for row in list_at(payload, 0):
        note_id = text_at(row, 0)
        body = opt_index(row, 1)
        if note_id is None or body is None:  # a deleted note keeps its id and loses its body
            continue
        content = body if isinstance(body, str) else text_at(body, 1) or ""
        notes.append({"id": note_id, "title": text_at(body, 4) or "", "content": content,
                      "is_mind_map": _is_mind_map(content), "updated_at": time_at(body, 2, 2)})
    return notes


def _is_mind_map(content: str) -> bool:
    if not content.lstrip().startswith("{"):
        return False
    try:
        data = json.loads(content)
    except ValueError:
        return False
    return isinstance(data, dict) and "name" in data and "children" in data


def note_id(payload: Any) -> str:
    value = text_at(payload, 0) or text_at(payload, 0, 0)
    if value is None:
        raise unreadable_change(Rpc.CREATE_NOTE, (0,), "note id")
    return value


def parse_groups(rows: list[Any], members: str) -> list[dict[str, Any]]:
    """Labels (members ``[id]``) and collections (members ``id``) share one row shape."""
    groups: list[dict[str, Any]] = []
    for row in rows:
        group_id = text_at(row, 2)
        if group_id is None:
            raise SchemaDriftError(Rpc.LIST_LABELS.value, (2,), "label id")
        groups.append({"id": group_id, "name": text_at(row, 0) or "", "emoji": text_at(row, 3),
                       members: strings(opt_index(row, 1))})
    return groups


# --- sharing -----------------------------------------------------------------------------------


def parse_sharing(payload: Any, notebook_id: str) -> dict[str, Any]:
    if not isinstance(payload, list):
        raise SchemaDriftError(Rpc.GET_SHARING.value, (), "sharing state")
    public = bool(opt_index(payload, 1, 0))
    return {
        "public": public,
        "url": notebook_url(notebook_id) if public else None,
        "public_allowed": opt_index(payload, 3),
        "people": [{"email": text_at(u, 0), "role": ROLES.get(int_at(u, 1) or 0, "unknown"),
                    "name": text_at(u, 3, 0)} for u in list_at(payload, 0)],
    }


# --- products (Studio) -------------------------------------------------------------------------


def artifact_kind(row: Any) -> str:
    code = int_at(row, 2) or 0
    if code == 4:
        return _APP_KINDS.get(int_at(row, 9, 1, 0) or 0, "app")
    if code == 10 and "html" in (text_at(row, 24, 1) or text_at(row, 24, 0) or "html"):
        return "site"  # a site is an HTML file; one still being made has no file yet
    return ARTIFACT_KINDS.get(code, f"code {code}")


def _link(value: Any) -> str | None:
    return value if isinstance(value, str) and value.startswith("https://") else None


def _media_link(row: Any) -> str | None:
    """The file to download: the mp4 marked for download, else the first mp4, else any link."""
    code = int_at(row, 2)
    items = list_at(row, 6, 5) if code == 1 else list_at(row, 8, 4)
    links = [i for i in items if _link(opt_index(i, 0))]
    mp4 = [i for i in links if str(opt_index(i, 2)).endswith("/mp4")]
    best = [i for i in mp4 if opt_index(i, 1) == 4] or mp4 or links
    return best[0][0] if best else None


def artifact_links(row: Any) -> dict[str, str]:
    """File links by format; empty while the product is not ready."""
    kind = artifact_kind(row)
    links: dict[str, str | None] = {}
    if kind in ("audio", "video"):
        links["mp4"] = _media_link(row)
    elif kind == "infographic":
        links["png"] = next((u for u in (_link(opt_index(i, 1, 0)) for i in list_at(row, 14, 2))
                             if u), None)
    elif kind == "slide-deck":
        links["pdf"] = _link(opt_index(row, 16, 3))
        links["pptx"] = _link(opt_index(row, 16, 4))
    elif kind == "site":
        links["html"] = _link(opt_index(row, 24, 3))  # slot 2 is Drive's viewer, not the file
    elif kind == "comic":
        links["pdf"] = _link(opt_index(row, 38, 3))
    return {fmt: link for fmt, link in links.items() if link}


def _seconds(value: Any) -> float | None:
    seconds = int_at(value, 0)
    return None if seconds is None else round(seconds + (int_at(value, 1) or 0) / 1e9, 1)


def _make_options(row: Any, kind: str) -> dict[str, str | None]:
    """The format and length a product was made with, where they change its price; "unknown"
    when the row does not say, so that nobody takes the cheap price for a dear one."""
    def name(names: dict[int, str], block: list[Any], slot: int) -> str:
        return names.get(int_at(block, slot) or 0, "unknown")

    if kind == "video":
        return {"format": name(VIDEO_LOOKS, list_at(row, 8, 2), 4), "length": None}
    if kind == "audio":
        return {"format": name(AUDIO_LOOKS, list_at(row, 6, 1), 6), "length": None}
    if kind == "comic":
        return {"format": None, "length": name(COMIC_SIZES, list_at(row, 38, 0), 7)}
    if kind == "interactive-report":
        return {"format": REPORT_LOOKS.get(int_at(row, 34, 1, 3) or 0), "length": None}
    return {"format": None, "length": None}


def pages(row: Any) -> list[dict[str, str]]:
    """The pages of a deck or comic: what each picture shows and the words on it."""
    slot = {"slide-deck": 16, "comic": 38}.get(artifact_kind(row))
    return [] if slot is None else [{"shows": text_at(p, 1) or "", "text": text_at(p, 2) or ""}
                                    for p in list_at(row, slot, 2)]


def pages_markdown(row: Any) -> str | None:
    parts = []
    for number, page in enumerate(pages(row), 1):
        shows = "\n".join(f"> {line}" for line in page["shows"].strip().splitlines())
        parts += [t for t in (f"## {number}", page["text"].strip(), shows) if t]
    return "\n\n".join(parts) + "\n" if parts else None


def parse_plan(row: Any) -> list[str]:
    """The draft of a product that waits for a review: one text a slide or scene."""
    return [text for text in (text_at(part, 0) for part in list_at(row, 30, 0)) if text]


def parse_artifact(row: Any) -> dict[str, Any]:
    artifact_id = text_at(row, 0)
    if artifact_id is None:
        raise SchemaDriftError(Rpc.LIST_ARTIFACTS.value, (0,), "product id")
    kind, code = artifact_kind(row), int_at(row, 2) or 0
    status = ARTIFACT_STATUS.get(int_at(row, 4) or 0, "unknown")
    if status == "completed" and kind in ("audio", "video", "infographic", "slide-deck") \
            and not artifact_links(row):
        status = "in_progress"  # marked done before its file can be downloaded
    length = opt_index(row, 6, 6) if kind == "audio" else opt_index(row, 8, 5)
    draft = {"draft": parse_plan(row)} if status == "pending_review" else {}
    return {
        "id": artifact_id, "title": text_at(row, 1) or "", "kind": kind, "status": status,
        **_make_options(row, kind),
        "prompt": text_at(row, *_PROMPT_AT[code]) if code in _PROMPT_AT else None,
        "seconds": _seconds(length) if kind in ("audio", "video") else None,
        "source_ids": [i for i in (_source_id(opt_index(s, 0)) for s in list_at(row, 3)) if i],
        "created_at": time_at(row, 15), **draft,
    }


def artifact_rows(payload: Any) -> list[Any]:
    if payload is None or payload == []:
        return []
    rows = opt_index(payload, 0)
    if rows is None:
        return []
    if not isinstance(rows, list) or (rows and not isinstance(rows[0], list)):
        raise SchemaDriftError(Rpc.LIST_ARTIFACTS.value, (0,), "product list")
    return rows


def started_artifact(payload: Any, rpc: Rpc) -> dict[str, Any]:
    """The product a create, retry or slide change started."""
    row = opt_index(payload, 0)
    artifact_id = text_at(row, 0)
    if artifact_id is None:
        raise unreadable_change(rpc, (0, 0), "the new product's id")
    return {"id": artifact_id, "status": ARTIFACT_STATUS.get(int_at(row, 4) or 0, "pending")}


def app_json(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise SchemaDriftError(Rpc.GET_ARTIFACT_HTML.value, (0, 9, 3), "product JSON")
    return data


def app_data(payload: Any) -> tuple[str, Any]:
    """A quiz, flashcard or mind map product as ``(its web page, its data)``."""
    page = text_at(payload, 0, 9, 0) or ""
    raw: str | None = text_at(payload, 0, 9, 3)
    if raw is None:
        match = re.search(r'data-app-data="([^"]+)"', page)
        raw = html.unescape(match.group(1)) if match else None
    if raw is None:
        raise SchemaDriftError(Rpc.GET_ARTIFACT_HTML.value, (0, 9, 3), "product data")
    return page, app_json(raw)


def site_html(row: Any) -> str | None:
    """A site's page, when the reply carries its bytes (the product list leaves them out)."""
    raw = text_at(row, 24, 4)
    try:
        return base64.b64decode(raw).decode("utf-8") if raw else None
    except ValueError:
        return None


def _span(span: Any) -> str:
    """A piece of rich text: slot 1 holds its marks (bold, italic, … formula)."""
    text = text_at(span, 2, 0) or ""
    core = text.strip()
    if not core:
        return text
    if opt_index(span, 2, 1, 9):
        marked = f"${core}$"
    else:
        mark = "**" * bool(opt_index(span, 2, 1, 0)) + "*" * bool(opt_index(span, 2, 1, 1))
        marked = f"{mark}{core}{mark}"
    start = text.index(core)
    return text[:start] + marked + text[start + len(core):]


def embedded_ids(row: Any) -> list[str]:
    """The products an interactive report offers to make, in the order it shows them."""
    return [i for i in (text_at(b, 12, 0) for b in list_at(row, 34, 0, 0, 0)) if i]


def interactive_markdown(row: Any, embedded: dict[str, str]) -> str | None:
    """An interactive report as Markdown; ``embedded`` says what stands for each inner product."""
    parts: list[str] = []
    listed = False
    for block in list_at(row, 34, 0, 0, 0):
        inner = text_at(block, 12, 0)
        if inner is not None:
            text, item = embedded.get(inner, ""), False
        else:
            spans = list_at(block, 2, 0)
            text = "".join(_span(s) for s in spans)
            seen = bool(text.strip())
            if not seen:  # a kind of block not seen yet: keep its words
                text = " ".join(strings(block))
            bullet = opt_index(block, 2, 3)
            item = bool(text.strip()) and isinstance(bullet, list) and bool(bullet)
            if not text.strip():
                continue
            if item:
                sign = next((v["101"] for v in _dicts(bullet) if "101" in v), None)
                number = isinstance(sign, str) and re.fullmatch(r"\d+\.", sign)
                text = "  " * (int_at(bullet, 2) or 0) + f"{sign if number else '-'} {text}"
            elif level := {4: 1, 5: 2, 6: 3, 7: 4}.get(int_at(block, 2, 1, 1) or 0):
                plain = "".join(text_at(s, 2, 0) or "" for s in spans) if seen else text
                text = "#" * level + " " + plain
        if text.strip():
            parts.append(("\n" if item and listed else "\n\n" if parts else "") + text)
            listed = item
    return "".join(parts) + "\n" if parts else None


def report_markdown(row: Any) -> str | None:
    return text_at(row, 7) or text_at(row, 7, 0)


def table_rows(row: Any) -> list[list[str]]:
    """A data table's cells, header row first."""
    rows = opt_index(row, 18, 0, 0, 0, 0, 4, 2)
    if not isinstance(rows, list):
        raise SchemaDriftError(Rpc.LIST_ARTIFACTS.value, (18, 0, 0, 0, 0, 4, 2), "table rows")
    return [["".join(strings(cell)) for cell in list_at(r, 2)] for r in rows if list_at(r, 2)]


def _side(value: Any) -> str:
    """A flashcard's side: plain text, or (since December 2026) a list of content blocks."""
    if isinstance(value, str):
        return value
    blocks = value.get("flashcardContentBlock") if isinstance(value, dict) else None
    parts = [b.get("content") if b.get("type") == "text" else f"[{b.get('type', 'block')}]"
             for b in _dicts(blocks)]
    return "\n".join(p for p in parts if isinstance(p, str))


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def app_markdown(kind: str, title: str, data: Any) -> str:
    """A quiz, flashcard set or mind map as Markdown."""
    lines = [f"# {title}", ""]
    if kind == "quiz":
        for n, q in enumerate(_dicts(data.get("quiz")), start=1):
            lines += [f"## Question {n}", "", str(q.get("question") or ""), ""]
            lines += [f"- [{'x' if o.get('isCorrect') else ' '}] {o.get('text', '')}"
                      for o in _dicts(q.get("answerOptions"))]
            lines += ["", f"**Hint:** {q['hint']}", ""] if q.get("hint") else [""]
    elif kind == "flashcards":
        for n, card in enumerate(_dicts(data.get("flashcards")), start=1):
            lines += [f"## Card {n}", "", f"**Q:** {_side(card.get('f'))}", "",
                      f"**A:** {_side(card.get('b'))}", ""]
    else:
        stack = [(data, 0)]
        while stack:
            node, depth = stack.pop()
            lines.append(f"{'  ' * depth}- {node.get('name', '')}")
            stack += [(c, depth + 1) for c in reversed(_dicts(node.get("children")))]
    return "\n".join(lines).rstrip() + "\n"


def parse_choices(payload: Any) -> dict[str, Any]:
    """The formats and report presets this account can pick right now."""
    def rows(family: int) -> list[dict[str, Any]]:
        return [{"code": r[0], "title": text_at(r, 1), "description": text_at(r, 2)}
                for r in list_at(payload, 0, family, 0) if int_at(r, 0) is not None]

    reports = [{"title": text_at(r, 0), "description": text_at(r, 1), "prompt": text_at(r, 2)}
               for r in list_at(payload, 0, 3, 0) if text_at(r, 0)]
    return {"audio": rows(0), "video": rows(1), "slide_deck": rows(2), "report": reports}


def parse_report_ideas(payload: Any) -> list[dict[str, Any]]:
    return [{"title": text_at(r, 0), "description": text_at(r, 1), "prompt": text_at(r, 4)}
            for r in list_at(payload, 0) if text_at(r, 0)]


# --- research ----------------------------------------------------------------------------------


def _research_source(row: Any) -> dict[str, Any] | None:
    url, title = text_at(row, 0), text_at(row, 1)
    report = None
    payload = opt_index(row, 1)
    if isinstance(payload, list):  # an older deep report: [title, markdown]
        title, report = text_at(payload, 0), text_at(payload, 1)
    if report is None and opt_index(row, 6, 1) == 3:
        report = text_at(row, 6, 0)
    if not url and not title:
        return None
    is_report = report is not None or int_at(row, 3) == 5
    return {"kind": "report" if is_report else "web", "title": title or "", "url": url,
            "hint": text_at(row, 2), "report": report}


def parse_research(payload: Any) -> list[dict[str, Any]]:
    """The notebook's research runs, newest first as the server lists them."""
    tasks = []
    for row in list_at(payload, 0):
        task_id, info = text_at(row, 0), opt_index(row, 1)
        if task_id is None:
            raise SchemaDriftError(Rpc.POLL_RESEARCH.value, (0, 0), "research id")
        sources = [s for s in map(_research_source, list_at(info, 3, 0)) if s]
        tasks.append({
            "id": task_id, "query": text_at(info, 1, 0) or "",
            "mode": "deep" if int_at(info, 2) == 5 else "fast",
            "status": RESEARCH_STATUS.get(int_at(info, 4) or 0, "unknown"),
            "summary": text_at(info, 3, 1) or "", "sources": sources,
            "created_at": time_at(row, 3),
        })
    return tasks


def parse_discovery(payload: Any) -> dict[str, Any]:
    sources = [s for s in map(_research_source, list_at(payload, 0)) if s]
    return {"id": text_at(payload, 2, 0), "summary": text_at(payload, 1) or "",
            "sources": sources}
