"""Pure wire parsers, ID normalisers and model matchers for gemini.google.com.

Free of Playwright: parses ``/_/BardChatUi/data/batchexecute`` replies (``otAQ7b``, ``MaZiqc``,
``hNvQHb``), normalises conversation IDs and matches picker model names.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar
from urllib.parse import urlparse

from aistudio._rpc import wire as rpc_wire
from aistudio._rpc.wire import opt_index
from aistudio.exceptions import AuthError, SchemaDriftError, ServerError, ValidationError

APP_URL = "https://gemini.google.com/app"
RPC_MODELS = "otAQ7b"
RPC_CHATS = "MaZiqc"
RPC_TURNS = "hNvQHb"

_LOGIN_HINT = 'run "aistudio login"'
_SERVER_HINT = "re-run; if it persists, check gemini.google.com with --visible"
_ID_HINT = "pass c_<hex>, <hex>, or https://gemini.google.com/app/<hex>"

_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_APP_PATH_RE = re.compile(r"^/(?:u/\d+/)?app/(?:c_)?([0-9a-fA-F]+)/?$")
_CURRENT_MODEL_RE = re.compile(r"currently\s+(.+?)\s*$", re.I)
_VERSIONED_MODEL_RE = re.compile(
    r"\b(\d+(?:\.\d+)?\s+[A-Z][A-Za-z0-9]*(?:\s+(?:Pro|Flash|Lite|Ultra|Thinking))?)\b"
)
_BADGE_WORDS = frozenset({"upgrade", "try ultra", "ultra", "new"})
_AUTH_CODES = frozenset({7, 16, 401, 403})
_AUTH_WORDS = ("unauthenticated", "unauthorized", "permission", "sign in", "login", "auth")


class NamedModel(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def is_upsell(self) -> bool: ...


M = TypeVar("M", bound=NamedModel)


@dataclass(frozen=True)
class GeminiModel:
    id: str
    name: str
    description: str
    label: str

    @property
    def is_upsell(self) -> bool:
        return self.id.startswith("upsell_")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "label": self.label,
        }


@dataclass(frozen=True)
class GeminiChat:
    id: str
    title: str
    updated: int
    url: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "updated": self.updated,
            "url": self.url,
        }


@dataclass(frozen=True)
class GeminiTurn:
    prompt: str
    text: str
    model: str | None
    created: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "text": self.text,
            "model": self.model,
            "created": self.created,
        }


@dataclass(frozen=True)
class PickerModel:
    mode_id: str
    name: str
    text: str = ""
    checked: bool = False

    @property
    def is_upsell(self) -> bool:
        return self.mode_id.startswith("upsell_")


def normalize_chat_id(value: str) -> str:
    """Accept ``c_<hex>``, bare ``<hex>``, or ``https://gemini.google.com/app/<hex>``."""
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError("chat id cannot be empty", hint=_ID_HINT)
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        if parsed.scheme != "https" or parsed.netloc.lower() != "gemini.google.com":
            raise ValidationError(f"invalid Gemini chat URL {value!r}", hint=_ID_HINT)
        match = _APP_PATH_RE.match(parsed.path)
        if not match:
            raise ValidationError(f"invalid Gemini chat URL {value!r}", hint=_ID_HINT)
        return f"c_{match.group(1).lower()}"
    hex_part = cleaned[2:] if cleaned.lower().startswith("c_") else cleaned
    if not hex_part or not _HEX_RE.fullmatch(hex_part):
        raise ValidationError(f"invalid Gemini chat id {value!r}", hint=_ID_HINT)
    return f"c_{hex_part.lower()}"


def chat_url(chat_id: str) -> str:
    """The ``https://gemini.google.com/app/<hex>`` URL for a conversation."""
    normalized = normalize_chat_id(chat_id)
    return f"{APP_URL}/{normalized[2:]}"


def chat_id_from_url(url: str) -> str | None:
    """Extract ``c_<hex>`` from a Gemini app URL, or ``None`` if on ``/app``."""
    parsed = urlparse(url.strip())
    if parsed.netloc and parsed.netloc.lower() != "gemini.google.com":
        return None
    match = _APP_PATH_RE.match(parsed.path)
    return f"c_{match.group(1).lower()}" if match else None


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _iter_scalars(value: Any) -> Iterator[int | str]:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, str)):
        yield value
        return
    if isinstance(value, list):
        for item in value:
            yield from _iter_scalars(item)


def _frame_error(rpcid: str, details: list[Any]) -> AuthError | ServerError:
    scalars = list(_iter_scalars(details))
    ints = {v for v in scalars if isinstance(v, int)}
    texts = [v for v in scalars if isinstance(v, str) and v.strip()]
    summary = ", ".join(str(v) for v in scalars[:4]) or "unknown error"
    is_auth = bool(ints & _AUTH_CODES) or any(
        word in text.lower() for text in texts for word in _AUTH_WORDS
    )
    if is_auth:
        return AuthError(
            f"Gemini {rpcid} refused the session ({summary})",
            hint=_LOGIN_HINT,
        )
    return ServerError(
        f"Gemini {rpcid} returned an error ({summary})",
        hint=_SERVER_HINT,
    )


def _decode_frames(rpcid: str, text: str) -> list[Any]:
    body = text.lstrip()
    if body.startswith(rpc_wire.XSSI_PREFIX):
        body = body[len(rpc_wire.XSSI_PREFIX) :]
    body = body.lstrip()
    if not body:
        raise SchemaDriftError(rpcid, (), "batchexecute response")

    decoder = json.JSONDecoder(parse_constant=_reject_constant)
    frames: list[Any] = []
    pos = 0
    length = len(body)
    while pos < length:
        while pos < length and body[pos].isspace():
            pos += 1
        if pos >= length:
            break
        if body[pos].isdigit():
            nl = body.find("\n", pos)
            if nl != -1 and body[pos:nl].strip().isdigit():
                pos = nl + 1
                while pos < length and body[pos].isspace():
                    pos += 1
                if pos >= length:
                    break
        try:
            frame, end = decoder.raw_decode(body, pos)
        except ValueError as exc:
            raise SchemaDriftError(rpcid, (), "batchexecute JSON frame") from exc
        frames.append(frame)
        pos = end
    if not frames:
        raise SchemaDriftError(rpcid, (), "batchexecute frames")
    return frames


def unwrap_rpc(rpcid: str, status: int, text: str) -> Any:
    """Validate HTTP status, scan ``batchexecute`` frames for ``rpcid`` and decode its JSON."""
    if status in (401, 403):
        raise AuthError(f"Gemini refused {rpcid} (HTTP {status})", hint=_LOGIN_HINT)
    if status != 200:
        raise ServerError(f"Gemini {rpcid} failed (HTTP {status})", hint=_SERVER_HINT)

    for frame in _decode_frames(rpcid, text):
        if not isinstance(frame, list):
            raise SchemaDriftError(rpcid, (), "batchexecute frame list")
        entries: list[Any] = (
            [frame] if frame and isinstance(frame[0], str) else frame
        )
        for entry in entries:
            if not isinstance(entry, list) or not entry:
                continue
            tag = entry[0]
            if tag == "er":
                raise _frame_error(rpcid, entry[1:])
            if tag == "wrb.fr" and len(entry) >= 3 and entry[1] == rpcid:
                inner = entry[2]
                if isinstance(inner, str):
                    try:
                        return rpc_wire.decode(inner)
                    except ValueError as exc:
                        raise SchemaDriftError(rpcid, (2,), "inner JSON payload") from exc
                if inner is None and len(entry) > 5 and entry[5] is not None:
                    raise _frame_error(rpcid, [entry[5]])
                raise SchemaDriftError(rpcid, (2,), "inner JSON string")
    raise SchemaDriftError(rpcid, (), f"wrb.fr frame for {rpcid}")


def parse_models(payload: Any) -> list[GeminiModel]:
    """Parse ``otAQ7b`` inner JSON: ``inner[15]`` holds the account's model entries."""
    if not isinstance(payload, list) or len(payload) <= 15 or not isinstance(payload[15], list):
        raise SchemaDriftError(RPC_MODELS, (15,), "model list")
    models: list[GeminiModel] = []
    for i, entry in enumerate(payload[15]):
        if not isinstance(entry, list):
            raise SchemaDriftError(RPC_MODELS, (15, i), "model entry")
        model_id = opt_index(entry, 0)
        if not isinstance(model_id, str) or not model_id.strip():
            raise SchemaDriftError(RPC_MODELS, (15, i, 0), "model id")
        # entry[19] is the picker's name ("Auto", "4 Hydrogen", "4 Neon"); entry[12] is not a
        # name for Auto ("Adapts to your needs"), and entry[1] says "Neon" (live 2026-12-15).
        display = opt_index(entry, 19)
        fallback = opt_index(entry, 1)
        if isinstance(display, str) and display.strip():
            name = display.strip()
        elif isinstance(fallback, str) and fallback.strip():
            name = fallback.strip()
        else:
            raise SchemaDriftError(RPC_MODELS, (15, i, 1), "model name")
        desc = opt_index(entry, 2)
        if desc is not None and not isinstance(desc, str):
            raise SchemaDriftError(RPC_MODELS, (15, i, 2), "model description")
        label = opt_index(entry, 11)
        if label is not None and not isinstance(label, str):
            raise SchemaDriftError(RPC_MODELS, (15, i, 11), "model label")
        models.append(
            GeminiModel(
                id=model_id.strip(),
                name=name,
                description=desc if isinstance(desc, str) else "",
                label=label if isinstance(label, str) else "",
            )
        )
    return models


def decode_models(status: int, text: str) -> list[GeminiModel]:
    return parse_models(unwrap_rpc(RPC_MODELS, status, text))


def parse_chats(payload: Any) -> list[GeminiChat]:
    """Parse ``MaZiqc`` inner JSON: ``inner[2]`` holds conversations newest first."""
    if not isinstance(payload, list) or len(payload) <= 2:
        raise SchemaDriftError(RPC_CHATS, (2,), "chat list")
    rows = payload[2]
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise SchemaDriftError(RPC_CHATS, (2,), "chat list")
    chats: list[GeminiChat] = []
    for i, row in enumerate(rows):
        if not isinstance(row, list):
            raise SchemaDriftError(RPC_CHATS, (2, i), "chat entry")
        raw_id = opt_index(row, 0)
        if not isinstance(raw_id, str):
            raise SchemaDriftError(RPC_CHATS, (2, i, 0), "chat id")
        try:
            cid = normalize_chat_id(raw_id)
        except ValidationError as exc:
            raise SchemaDriftError(RPC_CHATS, (2, i, 0), "c_<hex> chat id") from exc
        raw_title = opt_index(row, 1)
        if raw_title is not None and not isinstance(raw_title, str):
            raise SchemaDriftError(RPC_CHATS, (2, i, 1), "chat title")
        ts = opt_index(row, 5)
        if (
            not isinstance(ts, list)
            or not ts
            or not isinstance(ts[0], int)
            or isinstance(ts[0], bool)
        ):
            raise SchemaDriftError(RPC_CHATS, (2, i, 5), "[seconds, nanos] timestamp")
        chats.append(
            GeminiChat(
                id=cid,
                title=raw_title or "",
                updated=ts[0],
                url=chat_url(cid),
            )
        )
    chats.sort(key=lambda c: c.updated, reverse=True)
    return chats


def decode_chats(status: int, text: str) -> list[GeminiChat]:
    return parse_chats(unwrap_rpc(RPC_CHATS, status, text))


def _iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


def _extract_turn_model(t3: list[Any]) -> str | None:
    """Find ``gemini-*`` model slug in ``t[3]`` (excluding candidate answer text), else display."""
    tail_strings = [s.strip() for s in _iter_strings(t3[1:]) if s.strip()]
    for item in tail_strings:
        if item.startswith("gemini-") and " " not in item:
            return item
    # Also scan candidate metadata beyond [0]=rc_id and [1]=answer_parts if not in tail
    candidates = opt_index(t3, 0)
    if isinstance(candidates, list):
        for cand in candidates:
            if isinstance(cand, list) and len(cand) > 2:
                for item in _iter_strings(cand[2:]):
                    stripped = item.strip()
                    if stripped.startswith("gemini-") and " " not in stripped:
                        return stripped
    for item in tail_strings:
        if not item.startswith(("rc_", "r_", "c_")):
            return item
    return None


def parse_turns(payload: Any) -> list[GeminiTurn]:
    """Parse ``hNvQHb`` inner JSON (wire is newest first) and return turns oldest first."""
    if isinstance(payload, list) and payload and payload[0] is None:
        return []  # a conversation with no stored turn yet
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise SchemaDriftError(RPC_TURNS, (0,), "turn list")
    turns: list[GeminiTurn] = []
    for i, turn in enumerate(payload[0]):
        if not isinstance(turn, list):
            raise SchemaDriftError(RPC_TURNS, (0, i), "turn")
        ids = opt_index(turn, 0)
        if (
            not isinstance(ids, list)
            or len(ids) < 2
            or not isinstance(ids[0], str)
            or not isinstance(ids[1], str)
        ):
            raise SchemaDriftError(RPC_TURNS, (0, i, 0), "[chat_id, response_id]")
        prompt_text = opt_index(turn, 2, 0, 0)
        if not isinstance(prompt_text, str):
            raise SchemaDriftError(RPC_TURNS, (0, i, 2, 0, 0), "prompt text")
        t3 = opt_index(turn, 3)
        if not isinstance(t3, list):
            raise SchemaDriftError(RPC_TURNS, (0, i, 3), "response block")
        candidate = opt_index(turn, 3, 0, 0)
        if not isinstance(candidate, list):
            raise SchemaDriftError(RPC_TURNS, (0, i, 3, 0, 0), "response candidate")
        rc_id = opt_index(candidate, 0)
        if not isinstance(rc_id, str) or not rc_id.startswith("rc_"):
            raise SchemaDriftError(RPC_TURNS, (0, i, 3, 0, 0, 0), "rc_<hex> candidate id")
        answer_text = opt_index(candidate, 1, 0)
        if not isinstance(answer_text, str):
            raise SchemaDriftError(RPC_TURNS, (0, i, 3, 0, 0, 1, 0), "answer text")
        ts = opt_index(turn, 4)
        if (
            not isinstance(ts, list)
            or not ts
            or not isinstance(ts[0], int)
            or isinstance(ts[0], bool)
        ):
            raise SchemaDriftError(RPC_TURNS, (0, i, 4), "[seconds, nanos] timestamp")
        turns.append(
            GeminiTurn(
                prompt=prompt_text,
                text=answer_text,
                model=_extract_turn_model(t3),
                created=ts[0],
            )
        )
    turns.reverse()
    return turns


def decode_turns(status: int, text: str) -> list[GeminiTurn]:
    return parse_turns(unwrap_rpc(RPC_TURNS, status, text))


_TOOL_TRACE_RE = re.compile(r"```[A-Za-z0-9_+-]*\?code_[^\n]*\n.*?```[ \t]*\n?", re.S)


def clean_answer(text: str) -> str:
    """The reply without Gemini's tool traces: fenced blocks tagged ``python?code_reference`` or
    ``text?code_stdout`` hold the code it ran and that code's output (live 2026-12-15)."""
    return _TOOL_TRACE_RE.sub("", text).strip()


def parse_current_model(aria_label: str, fallback_text: str = "") -> str | None:
    """Extract ``4 Hydrogen`` from ``Open mode picker, currently 4 Hydrogen``."""
    cleaned_label = " ".join(aria_label.split())
    match = _CURRENT_MODEL_RE.search(cleaned_label)
    if match:
        return match.group(1).strip()
    cleaned_text = " ".join(fallback_text.split())
    if cleaned_text:
        return cleaned_text
    if cleaned_label and "mode picker" not in cleaned_label.lower():
        return cleaned_label
    return None


def extract_picker_model_name(text: str) -> str:
    """Extract the shown model name (``Auto``, ``4 Hydrogen``, ``4 Neon``, ``4 Carbon``)
    from a ``gem-menu-item``'s multiline or collapsed text."""
    lines = [
        " ".join(line.split())
        for line in text.splitlines()
        if line.strip() and " ".join(line.split()).casefold() not in _BADGE_WORDS
    ]
    collapsed = " ".join(lines) if lines else " ".join(text.split())
    match = _VERSIONED_MODEL_RE.search(collapsed)
    if match:
        return match.group(1)
    if re.match(r"^auto\b", collapsed, re.I):
        return "Auto"
    if len(lines) >= 2:
        return lines[-1]
    return collapsed


def parse_picker_option(mode_id: str, text: str, *, checked: bool = False) -> PickerModel:
    return PickerModel(
        mode_id=mode_id.strip(),
        name=extract_picker_model_name(text),
        text=" ".join(text.split()),
        checked=checked,
    )


def match_model(models: Sequence[M], query: str) -> M:
    """Case-insensitive match by exact name, unique prefix, or unique substring.

    Refuses upsell entries (``mode_id`` starting ``upsell_``) with a plan ``ValidationError``.
    """
    wanted = query.strip()
    if not wanted:
        raise ValidationError("--model cannot be empty")
    if not models:
        raise ValidationError("no Gemini models are listed on the page")

    folded = wanted.casefold()
    exact = [m for m in models if m.name.casefold() == folded]
    if len(exact) == 1:
        chosen = exact[0]
    elif len(exact) > 1:
        names = ", ".join(m.name for m in exact)
        raise ValidationError(f"model {wanted!r} is ambiguous; matches: {names}")
    else:
        prefix = [m for m in models if m.name.casefold().startswith(folded)]
        if len(prefix) == 1:
            chosen = prefix[0]
        elif len(prefix) > 1:
            names = ", ".join(m.name for m in prefix)
            raise ValidationError(f"model {wanted!r} is ambiguous; matches: {names}")
        else:
            sub = [m for m in models if folded in m.name.casefold()]
            if len(sub) == 1:
                chosen = sub[0]
            elif len(sub) > 1:
                names = ", ".join(m.name for m in sub)
                raise ValidationError(f"model {wanted!r} is ambiguous; matches: {names}")
            else:
                available = ", ".join(m.name for m in models if not m.is_upsell)
                listed = available or ", ".join(m.name for m in models)
                raise ValidationError(
                    f"unknown Gemini model {wanted!r}; available: {listed}",
                    hint='see "aistudio gemini models"',
                )

    if chosen.is_upsell:
        raise ValidationError(
            f"{chosen.name} needs a higher Gemini plan",
            hint='see "aistudio gemini models" for models available on this account',
        )
    return chosen
