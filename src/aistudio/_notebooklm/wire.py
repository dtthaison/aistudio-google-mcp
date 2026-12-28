"""NotebookLM's batchexecute framing: request bodies, reply frames and their errors.

The request shapes in this package were checked against the live site; where a shape could not be
seen without changing or generating something, it follows notebooklm-py 0.8.7 (MIT, Teng Lin),
see docs/wire/findings.md ("NotebookLM").
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from enum import Enum
from typing import Any
from urllib.parse import quote

from aistudio._rpc.wire import opt_index
from aistudio.exceptions import (
    AIStudioError,
    AuthError,
    SchemaDriftError,
    ServerError,
    ValidationError,
    error_from_http,
    error_from_status,
)

HOST = "notebook.google.com"
BASE_URL = f"https://{HOST}"
BATCH_URL = f"{BASE_URL}/_/LabsTailwindUi/data/batchexecute"
CHAT_URL = (f"{BASE_URL}/_/LabsTailwindUi/data/google.internal.labs.tailwind.orchestration.v1."
            "LabsTailwindOrchestrationService/GenerateFreeFormStreamed")
UPLOAD_URL = f"{BASE_URL}/upload/_/"

_QUOTA_HINT = 'see what is left: "aistudio notebooklm usage"'
_FIRST_RUN_HINT = ('check the id with "aistudio notebooklm list"; an account that has never '
                   f"opened NotebookLM must open {BASE_URL} once in its own browser first")


class Rpc(str, Enum):
    """batchexecute ids of NotebookLM's web app."""

    LIST_NOTEBOOKS = "wXbhsf"
    CREATE_NOTEBOOK = "CCqFvf"
    COPY_NOTEBOOK = "te3DCe"
    GET_NOTEBOOK = "rLM1Ne"
    UPDATE_NOTEBOOK = "s0tc2d"
    DELETE_NOTEBOOK = "WWINqb"
    SUMMARIZE = "VfAZjd"
    ADD_SOURCE = "izAoDd"
    ADD_SOURCE_FILE = "o4cbdc"
    ADD_SOURCES_ASYNC = "X1snv"
    DELETE_SOURCE = "tGMBJ"
    GET_SOURCE = "hizoJc"
    REFRESH_SOURCE = "FLmJqe"
    CHECK_SOURCE = "yR9Yof"
    UPDATE_SOURCE = "b7Wfje"
    SEARCH_SOURCES = "ASU5Oe"
    APPEND_SOURCE = "QsNTEd"
    COPY_SOURCES = "R27wvc"
    LIST_BOOKS = "mVtEUb"
    GET_SOURCE_GUIDE = "tr032e"
    CREATE_LABEL = "agX4Bc"
    LIST_LABELS = "I3xc3c"
    UPDATE_LABEL = "le8sX"
    DELETE_LABEL = "GyzE7e"
    SUGGEST_REPORTS = "ciyUvf"
    CREATE_ARTIFACT = "R7cb6c"
    LIST_ARTIFACTS = "gArtLc"
    DELETE_ARTIFACT = "V5N4be"
    RENAME_ARTIFACT = "rc3d8d"
    EXPORT_ARTIFACT = "Krh3pd"
    GET_ARTIFACT_HTML = "v9rmvd"
    REVISE_SLIDE = "KmcKPe"
    RETRY_ARTIFACT = "Rytqqe"
    UPDATE_DRAFT = "hRBcub"
    COPY_ARTIFACTS = "mKDdke"
    ARTIFACT_CHOICES = "sqTeoe"
    DISCOVER_SOURCES = "Es3dTe"
    START_FAST_RESEARCH = "Ljjv0c"
    START_DEEP_RESEARCH = "QA9ei"
    POLL_RESEARCH = "e3bVqc"
    IMPORT_RESEARCH = "LBwxtb"
    CANCEL_RESEARCH = "Zbrupe"
    CREATE_NOTE = "CYK0Xb"
    LIST_NOTES = "cFji9"
    UPDATE_NOTE = "cYAfTb"
    DELETE_NOTE = "AH0mwd"
    LAST_CHAT = "hPTbtc"
    CHAT_TURNS = "khqZz"
    DELETE_CHAT = "J7Gthc"
    SUGGEST_PROMPTS = "otmP3b"
    SUGGEST_NEXT_STEPS = "OcvKNc"
    SHARE_NOTEBOOK = "QDyure"
    GET_SHARING = "JFMDGd"
    GET_SETTINGS = "ZwVcOc"
    SET_SETTINGS = "hT54vc"
    LIST_QUOTA = "EylDcb"


MAYBE_DONE = ("the change may have been made: look at the notebook before running this again")


def unreadable_change(rpc: Rpc, path: tuple[int, ...], what: str) -> SchemaDriftError:
    """A change was accepted but its reply cannot be read, so it must not simply be run again."""
    err = SchemaDriftError(rpc.value, path, what)
    err.hint = MAYBE_DONE
    return err


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def form_body(f_req: Any, token: str) -> str:
    return f"f.req={quote(_dumps(f_req), safe='')}&at={quote(token, safe='')}&"


def chat_body(params: list[Any], token: str) -> str:
    return form_body([None, _dumps(params)], token)


def batch_body(rpc: Rpc, params: list[Any], token: str) -> str:
    return form_body([[[rpc.value, _dumps(params), None, "generic"]]], token)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def frames(text: str) -> Iterator[list[Any]]:
    """Every entry of every ``[[...]]`` line of a reply, in order."""
    for line in text.split("\n"):  # splitlines() would also cut at U+2028 inside a string
        if not line.startswith("[["):
            continue
        try:
            entries = json.loads(line, parse_constant=_reject_constant)
        except ValueError:
            continue
        for entry in entries:
            if isinstance(entry, list) and entry:
                yield entry


class SignedOutError(AuthError):
    """Google no longer knows this session (not: this account may not do that). Nothing was done."""


def status_error(what: str, status: Any) -> AIStudioError | None:
    """The error in a frame's status slot ``[code, message?, details?]``, if it holds one."""
    code = opt_index(status, 0)
    if not isinstance(code, int) or isinstance(code, bool) or code == 0:
        return None
    detail = opt_index(status, 1)
    message = f"NotebookLM refused {what} (status {code}"
    message += f": {detail[:300]})" if isinstance(detail, str) and detail else ")"
    err = error_from_status(code, message)
    if code == 16:
        return SignedOutError(message, hint=err.hint)
    if code == 5:
        err.hint = _FIRST_RUN_HINT
    elif code == 8:
        err.hint = _QUOTA_HINT
    return err


def http_error(what: str, status: int) -> AIStudioError:
    """An HTTP error reply; its body is an HTML page, so it is left out."""
    message = f"NotebookLM {what} failed (HTTP {status})"
    if status == 400:  # sent with a page token read just before, so the sign-in is not the cause
        return ValidationError(message)
    base = error_from_http(status, "")
    return type(base)(message, hint=base.hint, retriable=base.retriable)


def unwrap(rpc: Rpc, text: str) -> Any:
    """The payload of ``rpc``'s frame; None when the server answers with no payload."""
    what = rpc.name.lower().replace("_", " ")
    for entry in frames(text):
        if entry[0] == "er":
            raise status_error(what, [opt_index(entry, 2)]) or ServerError(
                f"NotebookLM answered {what} with an error")
        if entry[0] != "wrb.fr" or opt_index(entry, 1) != rpc.value:
            continue
        inner = opt_index(entry, 2)
        if isinstance(inner, str):
            try:
                return json.loads(inner, parse_constant=_reject_constant)
            except ValueError as exc:
                raise SchemaDriftError(rpc.value, (2,), "JSON payload") from exc
        err = status_error(what, opt_index(entry, 5))
        if err is not None:
            raise err
        return None
    raise SchemaDriftError(rpc.value, (), f"a reply frame for {what}")


def page_field(html: str, key: str) -> str | None:
    """One string of the page's ``WIZ_global_data``."""
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:[^"\\]|\\.)*)"', html)
    if match is None:
        return None
    try:
        value = json.loads(f'"{match.group(1)}"')
    except ValueError:
        return None
    return value or None
