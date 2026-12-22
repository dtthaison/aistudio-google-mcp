"""Drive Google Flow's project page and agent (docs/wire/findings.md, "Google Flow").

The project page is agent-only. The prompt is a ProseMirror editor (keyboard typing only), the
agent settings hold the defaults, and permission questions are radios inside
``flow-permission-message``. Keyboard activation is used throughout because pointer clicks time
out in a minimized window.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from aistudio._browser.ui import ResponseLog, Ui
from aistudio._flow.models import ASPECTS, RESOLUTIONS, THINKING_LEVELS
from aistudio._flow.rows import (
    BODY_SLOT,
    PORTRAIT_SLOT,
    FlowCharacter,
    FlowMedia,
    FlowProject,
    FlowTool,
    Generated,
    ProjectContents,
    Quote,
    ToolFile,
    agent_generated,
    agent_pending,
    appear_in_order,
    body_request_target,
    channel_ids,
    channel_text,
    character_id,
    character_name,
    character_voice,
    credits_left,
    decode_contents,
    decode_projects,
    decode_tool_files,
    decode_tools,
    extend_started,
    is_image_request,
    linked_image,
    media_records,
    parse_permission,
    personality_notes,
    saved_frame,
    saved_voice,
    sent_characters,
    sent_media,
    stitch_job,
    stitch_state,
)
from aistudio._flow.rows import character_id as record_character_id
from aistudio._flow.wire import decode_batch, payloads
from aistudio._rpc.wire import opt_index
from aistudio.exceptions import (
    BrowserError,
    NotFoundError,
    PlanMismatchError,
    ServerError,
    ValidationError,
    WaitTimeoutError,
    WindowClosedError,
)

_T = TypeVar("_T")
_LOG = logging.getLogger(__name__)
log_debug = _LOG.debug  # a local ``log`` (a ResponseLog) shadows the module's logger

HOME_URL = "https://flow.google.com/"
PAGE_READY_S = 60.0  # a Flow page's own box after opening it (over 30 s live on 2026-12-22)
PROJECT_URL = "https://flow.google.com/project/{id}"
CREATE_TOOL_URL = "https://flow.google.com/project/{id}/create-tool"
TOOL_URL = "https://flow.google.com/project/{project}/tool/{tool}"
PROJECT_ID = re.compile(r"/project/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
PROMPT_EDITOR = "flow-rich-text-editor.prompt-input .ProseMirror"
AGENT_MESSAGE = ".agent-message-content"
PERMISSION_LAST = "flow-permission-message >> nth=-1"  # the newest permission request
_SHOWN_COST = re.compile(r"costing ([\d,]+) credits?")
# The card's options by their accessible names. Flow's card page text now reads "check Approve
# check Always approve in project close Reject" (live 2026-11-11): the icon's name can come
# before the label (other Flow controls do, see CREATE_BODY), so an exact "Approve" may no longer
# match. One lower-case icon word may precede the label; "Always approve in project" never
# matches either name.
APPROVE = re.compile(r"^(?:[a-z_]+\s+)?Approve$")
REJECT = re.compile(r"^(?:[a-z_]+\s+)?Reject$")
# Flow's own question in the permission card (live 2026-11-11: "Would you like me to kick off
# this 1 video generation, costing 18 credits?"). The only sentence a page-read quote is taken from.
_ASKED = re.compile(r"kick off this (\d+) (video|image) generations?, costing ([\d,]+) credits?\b")
PAGE_QUOTE_GRACE_S = 8.0  # the card must stay up this long with no structured request read
TITLE = "Editable text"
TUNE = "Settings"
# Live 2026-11-02: the top bar gained its own "Settings" (tooltip "View settings": grid size,
# sound on hover), which comes first; the agent's settings are the prompt box's button, the last.
TUNE_NTH = -1
# Live 2026-11-23 (a ShardX profile; findings "A ShardX browser"): the agent panel's gear is a
# button named "Agent settings" and the only exact "Settings" left is the top bar's. It opens a
# list: "Back", the Always/Never radios, one row per kind ("Image defaults 🍌 Nano Banana 2.1,
# 16:9, 2 outputs") and "Add new". A row opens that kind's page (model, aspect and count radios,
# no Save: each choice is saved at once). The older layout is still tried when no gear is there.
AGENT_SETTINGS = "Agent settings"
AGENT_SETTINGS_POLLS = 6  # x 500 ms for the gear before the older layout is assumed
DEFAULTS_ROW = {"image": re.compile(r"^Image defaults\b"),
                "video": re.compile(r"^Video defaults\b")}
# The row's text: "image Image defaults 🍌 Nano Banana 2.1, 16:9, 2 outputs arrow_forward"
_DEFAULTS_ROW = re.compile(r"\bdefaults\s+(.+?),\s*(\d+:\d+),\s*(\d+)\s+outputs?\b")
_LEAVING = re.compile(r"\s+Leaving\b.*$")  # a model radio's note: "Omni 1.1 Flash Leaving Dec 5"
NEW_PROJECT = re.compile(r"New project")
NEW_SESSION = "Start new session"
SESSION_HISTORY = "Open session history"  # 2026-11-23 header: history, Agent settings, Close
CREATE_SESSION = "Create new session"  # the history list's button (after "Back")
EXPAND = "Expand"  # a collapsed prompt box hides "Start new session" (live)
ACCOUNT = "Account details"
# Live 2026-12-04 (findings "Flow Agent switch"): the home page lost "Account details" (only a
# project page has it), and a project's prompt box can be the plain generator, with a "Flow
# Agent" switch (aria-pressed) instead of the agent's controls. Switched on, the agent shows
# inline ("Describe your goal", "Agent settings", "Use side panel"); "Use side panel" gives the
# 2026-11-23 panel ("Open session history", "Agent settings", "Close"). Both choices persist.
FLOW_AGENT = "Flow Agent"
SIDE_PANEL = "Use side panel"
AGENT_POLLS = 6  # x 500 ms for the prompt box's controls after the editor shows
ACCOUNT_POLLS = 6  # x 500 ms for "Account details" on the home page before opening a project
# Live 2026-12-04: Image defaults has no aspect radios; a menu button "Aspect ratio: 16:9" opens
# menuitemradio items ("1:1 Profile", "16:9 Widescreen", ...). Video defaults keep the radios.
ASPECT_MENU = re.compile(r"^Aspect ratio: ")
ASPECT_ITEM_ROLE = "menuitemradio"
IMAGE_RESOLUTION_RADIOS = {value: re.compile(rf"^{value}$", re.I) for value in RESOLUTIONS}
IMAGE_THINKING_RADIOS = {value: re.compile(rf"^{value}$", re.I) for value in THINKING_LEVELS}
DOWNLOAD_MEDIA = "Download media"
DOWNLOAD_MENU_POLLS = 6  # x 500 ms for the Download media menu items to render
UPSCALE_ITEMS = {"2k": "2K Upscaled", "4k": "4K Upscaled", "8k": "8K Upscaled"}
UPSCALE_METHOD = "SPrCad"
UPSCALE_TIMEOUT_S = 180.0
INGREDIENTS = "Add ingredients to the prompt box"
UPLOAD_MEDIA = "Upload media"
AGREE = "I agree"  # Flow's "Rights to use this image" dialog
MORE = "More options"
ADD_TO_PROMPT = "Add to prompt"
EDITOR_ANY = "[contenteditable=true]"
EDITOR_LAST = "[contenteditable=true] >> nth=-1"
START = "Start generation"
ADD_CLIP = "Add clip"
EXTEND = re.compile(r"^Extend")
CHARACTER_MODEL = "Select model family"
# A character page's body slot chip (findings, plan G): "Create body" while the slot is empty,
# "Body" once it has an image (live 2026-11-07). Its accessible name may start with its icon.
CREATE_BODY = re.compile(r"(?:^|\s)(?:Create body|Body)$")
# The slot chip that is active (live 2026-11-07). "Ingredient" shows in both slots once the
# portrait has an image, so only the chip tells the body slot from the portrait slot.
BODY_CHIP = 'flow-slot-chip-button button.chip-button-active:has-text("Body")'  # either label
# Flow ignores "Create body" until the character has loaded, and its editor shows before that
# (live, 2026-11-02: a click at once did nothing, one 3 s later worked): click again until the
# body mode shows. The click itself sends nothing.
BODY_TRIES = 8
# Writes a body run must keep off the portrait: the image itself, and a workflow update (one
# probe, 2026-11-07, saw the portrait's current version move to the body image).
BODY_GUARDED = ("ogiZ0b", "mYWVGd")
BODY_PAUSE_MS = 1500
# The character page's voice control (live, 2026-11-02): "Select a voice" without a voice, a
# card with the voice's name once it has one; both open the "Select a voice" dialog.
VOICE_BUTTON = ".voice-card-start-btn, .voice-selector-empty-btn"
VOICE_STYLE = "Customize performance"  # the dialog's style box (a textbox)
VOICE_NAME = 'input[placeholder="Enter voice name"]'  # shown once a style is typed
SAVE_VOICE = "Save new voice"
VOICE_FIELD = "entity_info.character_info.audio_references"
VOICE_SAVE_TIMEOUT_S = 120.0  # live: the sample took about 30 s
EDIT_MODEL_KEYS = re.compile(r"_edit$")  # a clip an Omni edit makes: abra_edit, since December
# 2026 macaron_cookie_edit (live); the prefix changes with the model
FOLLOW_ASK_S = 20.0  # ask Flow for the job this often when the page itself does not
# The clip editor's own box: "Describe how to edit this video… add pen_magic Omni 1.1 Flash →"
_EDIT_MODEL = re.compile(r"Describe how to edit this video…\s+(?:add\s+)?(?:pen_magic\s+)?"
                         r"(.+?)\s+arrow_forward")
# A scene's timeline clips (live): plain elements marked is-first / is-last / selected
CLIPS = ".timeline-contents .clip"
LAST_CLIP = ".clip.is-last .clip-body"
LAST_CLIP_SELECTED = ".clip.is-last.selected"
PANEL_PROMPT_CHARS = 40  # the side panel shows the selected clip's prompt, cut short
EXTEND_PANEL = "What happens next?"  # the Extend box's placeholder (the edit box differs)
# Omni Extend (live 2026-11-11, findings "Omni Extend"): the menu item reads just "Extend", and
# the Extend box has a length chip ("4s", button "Settings trigger") whose pop-up holds a slider
# and Flow's own cost line, "Generating will use 12 credits" (3 credits a second, 3 to 10 s).
EXTEND_ITEM = re.compile(r"(?:^|\s)Extend$")
EXTEND_SETTINGS = "Settings trigger"
EXTEND_SLIDER = "Extend Length"
EXTEND_EXIT = "Exit extend mode"  # the chip that marks the box as Extend
EXTEND_POPUP = ".settings-content-overlay"
EXTEND_MIN_S, EXTEND_MAX_S = 3, 10
EXTEND_CLOSE_TRIES = 3
FOLLOW_STARTED_S = 8.0  # how long a start reply (fZytfe) is waited for before following polls
_EXTEND_POPUP = re.compile(r"Extend Length\s+(\d+)\s*Sec\b.*?use\s+([\d,]+)\s+credits")
_EXTEND_CHIP = re.compile(r"\b(\d+)s\s+(?:pen_magic\s+)?(.+?)\s+Extend\s+close\b")
# The player of a clip's editor or a scene (live, findings "Saving a frame"): a canvas, a
# timecode MM:SS:FF at 24 fps, and a ruler row on the timeline that seeks where it is clicked
CANVAS = "canvas.video-canvas"
TIMECODE = ".timecode-value"
DURATION = ".duration-timecode-value"
RULER = ".time-unit"
TIMELINE = ".timeline-area"
SAVE_FRAME = "Save frame"
ZOOM_OUT = "Zoom out"
FPS = 24
_TIMECODE = re.compile(r"^(\d+):(\d\d):(\d\d)$")
RULER_ROW_Y = 8  # px below the ruler's top: its labels row (a click there seeks)
ZOOM_OUTS = 4  # the ruler shows about 15 s at first (live); each step shows more
SEEK_PAUSE_MS = 700
TUNE_ROLE = "radio"  # confirmed in Step 0
MODEL_OPTION_ROLE = "menuitem"  # confirmed in Step 0
MODEL_BUTTON = {"video": "Video generation default model",
                "image": "Image generation default model"}
GROUP = {"image": 0, "video": 1}  # tune panel: the image group comes first
FLOW_RPC = "batchexecute"
CHAT_RPC = "FlowCreationAgentService/StreamChat"
CHAT_METHOD = "StreamChat"
# Since 2026-11-11 the page sends its chat messages to a Google WebChannel instead (findings):
# POSTs to aisandbox-pa-webchannel.clients6.google.com/v1/flowCreationAgent/
# streamCreationAgentChat/channel, whose reply is a long-lived stream that is never routed.
CHANNEL_RPC = "flowCreationAgent/streamCreationAgentChat/channel"
CHANNEL_METHOD = "channel"
# "Confirm before generating": live 2026-12-08 its radio is named "Always info" (an info icon),
# before that "Always ... ask for confirmation". Never the chat cards' "Always approve in project".
ASKS_FIRST = re.compile(r"^Always(?:\s+info)?$|^Always\b.*ask for confirmation")
CREATED_SLACK_S = 120  # clock skew allowed when matching job records to this run
REPLY_GRACE_S = 10.0  # after a reply without a permission request, wait this long for one
PROMPT_POLLS = 20  # x 250 ms for the editor to show a typed or inserted prompt
PROMPT_TAIL = 40  # the editor must show the prompt's last characters (a cut prompt fails)
SAVE = "Save"  # the tune panel keeps changes only after Save (live probe)
SAVE_METHOD = "Kcr7Ub"  # the save call Save sends
SAVE_TIMEOUT_S = 10.0
MEDIA_METHODS = ("as29s", "jwpduf", "bOKtO")
CHARACTERS_TAB = re.compile(r"Characters$")  # the + panel's tab (mat-list-item, role=tab)
SEARCH_ASSETS = 'input[placeholder="Search assets"]'  # the + panel's search box
STITCH_POLL_MS = 3000  # the page itself polls IxdSwd every 3 s (live)
_STITCH_RUNNING, _STITCH_DONE = 2, 3
CREDIT_POLLS = 8  # x 800 ms for the account menu to show the credits
TILE_RELOADS = 4  # reloads to wait for a new upload's tile (the list can lag the upload)
TILE_POLLS = 8  # x 1 s per reload
REJECT_ROUNDS = 5  # waiting requests rejected per call, at most
CHAT_YES, CHAT_NO = "yes", "no"  # answers to a question Flow asks in chat text (2026-12-04)
REJECT_WAIT_POLLS = 10  # x 500 ms for a just-quoted request to show its radios
REJECT_REPLY_TIMEOUT_S = 60.0  # the agent's reply to a Reject (~24 s live)
STITCH_FAILURES = 5  # failed polls in a row (an expired session, say) before giving up
# Tool builds (live, findings "Flow Tools discovery"): one took 95 s with the page text unchanged
# for 50 s, so Stop is the only sign of progress, and a reload at 50 s lost the build
TOOL_EDITOR = "flow-rich-text-editor .ProseMirror"
TOOL_ID = re.compile(r"/tool/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
AGENT_STOP = "Stop"  # shown while the agent works
AGENT_FAILED = "Try again"  # shown with "Something went wrong. Please try again."
TOOL_DONE = "Done"
TOOL_START_S = 60.0  # the agent showed Stop within 10 s
TOOL_POLL_MS = 2000
TOOL_QUIET_POLLS = 3  # polls in a row without Stop before a build counts as ended
TOOL_LIST_POLLS = 10  # x TOOL_POLL_MS for the list to show a finished build
_CREDITS = re.compile(r"([\d,]+) Google Flow credits")
_DONE = 3
_FAILED = 4  # live (2026-11-02): with Flow's reason, e.g. a filter; the credits came back
ERROR_TILE = "flow-error-tile"  # the chat's "Failed – Something went wrong" card (live)
SHOWED_FAILED = "FLOW_SHOWED_FAILED"  # a new card, with no reason aistudio could read


@dataclass(frozen=True)
class Defaults:
    model: str  # picker label, e.g. "Veo 3.1 - Lite"
    aspect: str
    count: int
    # "Confirm before generating: Always". With "Never" Flow spends without asking, so the CLI
    # refuses to send anything. Read only; never changed by aistudio.
    asks: bool = field(default=True, compare=False)
    resolution: str | None = None
    thinking: str | None = None


@dataclass(frozen=True)
class AgentTurn:
    text: str
    quote: Quote | None
    characters: tuple[str, ...] = ()  # character ids sent with the request that was quoted
    media: tuple[str, ...] = ()  # attached media ids sent with it
    generated: tuple[Generated, ...] = ()  # made without asking (free models)
    generating: bool = False  # a free generation was still running when the wait ended
    answered: bool = True  # a StreamChat reply ended; False: the stream was still open
    lost: bool = False  # a reply ended but its body never reached aistudio (Chrome dropped it)
    # "stream": Flow's structured request; "page": no reply was read, so the quote is Flow's own
    # question in the permission card (findings, "Flow's chat moved to a WebChannel")
    quote_source: str = "stream"
    chat_ask: ChatAsk | None = None  # Flow asked in chat text: "Do you want to proceed?"


@dataclass(frozen=True)
class ChatAsk:
    """Flow's agent asking in chat text, with no permission card (live 2026-12-04): "I will
    generate 2 images using Nano Banana 2.1 in 3:4 aspect ratio, ... Generating 2 images will
    cost 0 credits (Free). Do you want to proceed?". A question with a price becomes the turn's
    quote (``quote_source`` "chat"), checked against --max-credits like Flow's card."""
    count: int
    kind: str  # "image" or "video"
    model: str | None
    aspect: str | None
    credits: int = 0


_CHAT_ASK = re.compile(r"Generating (\d+) (image|video)s? will cost ([\d,]+) credits?\b[^?]*?"
                       r"Do you want to proceed\?", re.I)
_CHAT_ASK_PLAN = re.compile(r"I will generate \d+ (?:\S+ )?(?:image|video)s? using (.+?)"
                            r"(?: in (\d+:\d+) aspect ratio)?(?:,|\.(?:\s|$)| to | with | at )",
                            re.I)


def chat_ask(text: str) -> ChatAsk | None:
    """The last "will cost N credits ... Do you want to proceed?" in an agent message, or
    None."""
    asks = list(_CHAT_ASK.finditer(text))
    if not asks:
        return None
    last = asks[-1]
    plans = list(_CHAT_ASK_PLAN.finditer(text, 0, last.start()))
    plan = plans[-1] if plans else None
    return ChatAsk(int(last.group(1)), last.group(2).lower(),
                   plan.group(1).strip() if plan else None,
                   plan.group(2) if plan else None,
                   int(last.group(3).replace(",", "")))


@dataclass(frozen=True)
class ExtendQuote:
    """What Omni Extend's box shows before Start: the length and Flow's own cost line."""
    seconds: int
    credits: int
    model: str | None  # the box's model chip, e.g. "Omni 1.2 Flash"


@dataclass(frozen=True)
class CharacterOutcome:
    character_id: str | None
    media: list[FlowMedia]


@dataclass(frozen=True)
class ToolBuild:
    tool_id: str
    timed_out: bool  # the agent was still working when aistudio stopped waiting


@dataclass(frozen=True)
class FlowOutcome:
    media: list[FlowMedia]
    credits_left: int | None
    timed_out: bool
    failed: list[FlowMedia] = field(default_factory=list)  # Flow failed them (status 4)


def _aspect_name(aspect: str) -> re.Pattern[str]:
    return re.compile(rf"(^|\s){re.escape(aspect)}$")


def _aspect_menu(aspect: str) -> re.Pattern[str]:
    return re.compile(rf"^Aspect ratio: {re.escape(aspect)}$")


def _aspect_item(aspect: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(aspect)}(?:\s|$)")


def _count_name(count: int) -> re.Pattern[str]:
    return re.compile(rf"^x{count}$")


def _group(kind: str, aspect: str | None = None) -> int:
    """Index of a tune control: shared names (16:9, 9:16, xN) appear once per group."""
    if aspect is not None and aspect not in ("16:9", "9:16"):
        return 0  # only images offer the other ratios
    return GROUP[kind]


def timecode_frame(text: str) -> int | None:
    """The player's timecode (live: "00:03:12" is 3.5 s) as a frame number at 24 fps."""
    match = _TIMECODE.match(text.strip())
    if match is None:
        return None
    minutes, seconds, frames = (int(g) for g in match.groups())
    return (minutes * 60 + seconds) * FPS + frames


def _channel_attachments(body: str, slot: int, expected: Sequence[str]
                         ) -> tuple[tuple[str, ...], str]:
    """The ids a WebChannel body carries, as far as can be told (its shape is not confirmed):
    ``expected`` when each appears verbatim in the message, in order; else what the old message
    slots hold (usually nothing), so the caller's check sees a mismatch. Also says how."""
    text = channel_text(body) or ""
    slots = channel_ids(body, slot)
    if appear_in_order(text, expected):
        how = "none expected" if not expected else "each expected id appears verbatim, in order"
        return tuple(expected), f"{how}; old slot {slot} read {slots}"
    missing = [i for i in expected if i not in text]
    return tuple(slots), (f"expected ids not found in order (missing {missing}); old slot "
                          f"{slot} read {slots}")


def _credits(text: str) -> int:
    """'1,200' -> 1200."""
    return int(text.replace(",", ""))


def _label(text: str) -> str:
    """'🍌 Nano Banana 2.1 arrow_drop_down' -> 'Nano Banana 2.1'."""
    label = " ".join(w for w in text.split() if w != "arrow_drop_down")
    while label and not label[0].isalnum():  # a leading emoji such as 🍌
        label = label[1:].lstrip()
    return label


def _defaults_row(text: str) -> tuple[str, str, int] | None:
    """'image Image defaults 🍌 Nano Banana 2.1, 16:9, 2 outputs arrow_forward' ->
    ('Nano Banana 2.1', '16:9', 2); None when the row reads otherwise."""
    match = _DEFAULTS_ROW.search(text)
    if match is None:
        return None
    return _LEAVING.sub("", _label(match.group(1))), match.group(2), int(match.group(3))


class FlowPage:
    def __init__(self, ui: Ui, *, now: Callable[[], float] = time.monotonic,
                 clock: Callable[[], float] = time.time, poll_s: float = 1.0) -> None:
        self._ui = ui
        self._now = now
        self._clock = clock  # wall clock, compared with Flow's job creation times
        self._poll_s = poll_s
        self._last_probe: list[str] | None = None  # the card probe last logged (-vv)
        self.paid_media: list[str] = []  # media ids of the approved job, as soon as seen
        self.started = False  # Start was pressed: from here on, failures may have spent
        self._chat_asked = False  # Flow's chat waits for a typed yes/no (no card to press)

    async def open_project(self, project_id: str) -> None:
        await self._ui.goto(PROJECT_URL.format(id=project_id))
        try:
            await self._ui.wait_for(PROMPT_EDITOR, timeout_s=PAGE_READY_S)
        except BrowserError as exc:
            raise NotFoundError(f"Flow project {project_id} did not open",
                                hint="check the id, or leave out --project") from exc
        landed = PROJECT_ID.search(self._ui.current_url())
        if landed is None or landed.group(1) != project_id:
            raise NotFoundError(f"Flow project {project_id} did not open (landed elsewhere)",
                                hint="check the id, or leave out --project")

    async def _button_ready(self, name: str | re.Pattern[str], *, exact: bool = False) -> None:
        """Wait for a page's own button after opening the page: a slow one shows it late. When it
        never comes, the caller's click reports it."""
        for _ in range(int(PAGE_READY_S * 2)):
            try:
                if await self._ui.visible("button", name, exact=exact):
                    return
            except WindowClosedError:
                raise
            except BrowserError:  # read in the middle of a redirect
                pass
            await self._ui.pause(500)

    async def create_project(self, title: str) -> str:
        await self._ui.goto(HOME_URL)
        await self._button_ready(NEW_PROJECT)
        await self._ui.activate("button", NEW_PROJECT)
        project_id = None
        for _ in range(60):
            match = PROJECT_ID.search(self._ui.current_url())
            if match:
                project_id = match.group(1)
                break
            await self._ui.pause(500)
        if project_id is None:
            raise BrowserError("Flow did not open the new project",
                               hint="re-run; if it persists, the Flow UI changed")
        try:
            await self._ui.fill("textbox", TITLE, title)
            await self._ui.press("textbox", TITLE, "Enter")
        except BrowserError as exc:
            # The project exists already: say which, so a second run does not make another.
            raise BrowserError(
                f"Flow made project {project_id} but aistudio could not name it: {exc}",
                hint=f"rename it in Flow ({PROJECT_URL.format(id=project_id)}); running the "
                     "command again makes another project") from exc
        return project_id

    async def _agent_panel(self) -> None:
        """Make the prompt box the agent's side panel: switch "Flow Agent" on and move it to the
        side panel when the page shows the plain generator or the inline agent (2026-12-04)."""
        for _ in range(AGENT_POLLS):
            if await self._ui.visible("button", SIDE_PANEL, exact=True):
                break
            if (await self._ui.visible("button", FLOW_AGENT, exact=True)
                    and not await self._ui.visible("button", AGENT_SETTINGS, exact=True)):
                await self._ui.activate("button", FLOW_AGENT, exact=True)
                await self._ui.pause(1500)
                continue
            if await self._ui.visible("button", AGENT_SETTINGS, exact=True):
                return  # the side panel already, or the older layouts
            await self._ui.pause(500)
        else:
            return
        await self._ui.activate("button", SIDE_PANEL, exact=True)
        await self._ui.pause(1500)

    async def new_session(self) -> None:
        await self._agent_panel()
        if (not await self._ui.visible("button", NEW_SESSION, exact=True)
                and await self._ui.visible("button", EXPAND, exact=True)):
            await self._ui.activate("button", EXPAND, exact=True)
            await self._ui.pause(1000)
        if (not await self._ui.visible("button", NEW_SESSION, exact=True)
                and await self._ui.visible("button", SESSION_HISTORY, exact=True)):
            # Live 2026-11-23: the chat header has no "Start new session"; "Open session history"
            # opens a list whose "Create new session" starts one.
            await self._ui.activate("button", SESSION_HISTORY, exact=True)
            await self._ui.pause(1000)
            await self._ui.activate("button", CREATE_SESSION, exact=True)
            await self._ui.pause(1000)
            return
        await self._ui.activate("button", NEW_SESSION, exact=True)
        await self._ui.pause(1000)

    async def read_defaults(self, kind: str) -> Defaults:
        listed = await self._open_settings()
        resolution = thinking = None
        if listed:
            asks = await self._ui.checked("radio", ASKS_FIRST)
            shown = _defaults_row(await self._ui.inner_text("button", DEFAULTS_ROW[kind]))
            model, aspect, count = shown if shown else ("", None, None)
        else:
            model = _label(await self._ui.inner_text("button", MODEL_BUTTON[kind], exact=True))
            aspect = await self._checked_one(kind, ASPECTS[kind], _aspect_name, aspect=True)
            count = await self._checked_one(kind, (1, 2, 3, 4), _count_name, aspect=False)
            asks = await self._ui.checked("radio", ASKS_FIRST)
        if kind == "image" and model:
            if listed:
                await self._open_defaults_page(kind)
            resolution = await self._checked_image_radio(IMAGE_RESOLUTION_RADIOS)
            thinking = await self._checked_image_radio(IMAGE_THINKING_RADIOS)
        await self._close_tune()
        if not model or aspect is None or count is None:
            raise BrowserError(f"could not read Flow's {kind} defaults",
                               hint="re-run; if it persists, the Flow UI changed")
        return Defaults(model, str(aspect), int(count), asks=asks,
                        resolution=resolution, thinking=thinking)

    async def _checked_image_radio(self, radios: dict[str, re.Pattern[str]]) -> str | None:
        for value, name in radios.items():
            if await self._ui.visible("radio", name) and await self._ui.checked("radio", name):
                return value
        return None

    async def apply_defaults(self, kind: str, wanted: Defaults) -> None:
        if await self._open_settings():
            await self._choose_defaults(kind, wanted)
        else:
            await self._choose_tune(kind, wanted)
        await self._close_tune()
        actual = await self.read_defaults(kind)
        if actual != dataclasses.replace(wanted, resolution=wanted.resolution or actual.resolution,
                                          thinking=wanted.thinking or actual.thinking):
            raise BrowserError(f"Flow's {kind} settings did not take effect",
                               hint="re-run; if it persists, the Flow UI changed")

    async def _open_settings(self) -> bool:
        """Open the agent's settings. True: the list with a row per kind (Agent settings); False:
        the older tune panel, opened by the prompt box's "Settings"."""
        await self._agent_panel()
        for _ in range(AGENT_SETTINGS_POLLS):
            if await self._ui.visible("button", AGENT_SETTINGS, exact=True):
                await self._ui.activate("button", AGENT_SETTINGS, exact=True)
                await self._ui.pause(1200)
                return True
            await self._ui.pause(500)
        await self._ui.activate("button", TUNE, exact=True, nth=TUNE_NTH)
        await self._ui.pause(1200)
        return False

    async def _open_defaults_page(self, kind: str) -> None:
        await self._ui.activate("button", DEFAULTS_ROW[kind])
        await self._ui.pause(1000)

    async def _choose_defaults(self, kind: str, wanted: Defaults) -> None:
        """Pick changed defaults. Flow saves each choice at once (a Kcr7Ub call)."""
        await self._open_defaults_page(kind)
        model = re.compile(rf"(?:^|\s){re.escape(wanted.model)}(?:\s+Leaving\b.*)?$")
        await self._save_default_radio(kind, model, by_event=True)
        if await self._ui.visible("button", ASPECT_MENU):
            await self._choose_aspect_menu(kind, wanted.aspect)
        else:
            await self._save_default_radio(kind, _aspect_name(wanted.aspect))
        await self._save_default_radio(kind, _count_name(wanted.count))
        for name in self._image_tuning_radios(wanted):
            await self._save_default_radio(kind, name, by_event=True)

    async def _save_default_radio(self, kind: str, name: re.Pattern[str], *,
                                  by_event: bool = False) -> None:
        if await self._ui.checked("radio", name):
            return
        async with self._ui.responses(marker=FLOW_RPC) as log:
            if by_event:
                await self._ui.dispatch_click("radio", name)
            else:
                await self._ui.activate("radio", name)
            saved = await log.next(SAVE_METHOD, timeout_s=SAVE_TIMEOUT_S)
        if saved is None or saved.status >= 400:
            raise BrowserError(f"Flow did not save the {kind} settings",
                               hint="re-run; if it persists, the Flow UI changed")

    @staticmethod
    def _image_tuning_radios(wanted: Defaults) -> list[re.Pattern[str]]:
        return [radios[value] for radios, value in ((IMAGE_RESOLUTION_RADIOS, wanted.resolution),
                                                   (IMAGE_THINKING_RADIOS, wanted.thinking))
                if value is not None]

    async def _choose_aspect_menu(self, kind: str, aspect: str) -> None:
        """Image defaults (live 2026-12-04): the aspect is a menu button, "Aspect ratio: 16:9",
        whose items are radios ("1:1 Profile"); a choice is saved at once, like the radios."""
        if await self._ui.visible("button", _aspect_menu(aspect)):
            return
        await self._ui.activate("button", ASPECT_MENU)
        await self._ui.pause(1000)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            await self._ui.dispatch_click(ASPECT_ITEM_ROLE, _aspect_item(aspect))
            saved = await log.next(SAVE_METHOD, timeout_s=SAVE_TIMEOUT_S)
        if saved is None or saved.status >= 400:
            raise BrowserError(f"Flow did not save the {kind} settings",
                               hint="re-run; if it persists, the Flow UI changed")

    async def _choose_tune(self, kind: str, wanted: Defaults) -> None:
        """The older tune panel (open): pick everything, then Save."""
        current = _label(await self._ui.inner_text("button", MODEL_BUTTON[kind], exact=True))
        if current != wanted.model:
            await self._ui.activate("button", MODEL_BUTTON[kind], exact=True)
            await self._ui.pause(1000)
            await self._ui.activate(MODEL_OPTION_ROLE, re.compile(re.escape(wanted.model)))
            await self._ui.pause(1000)
        await self._ui.activate(TUNE_ROLE, _aspect_name(wanted.aspect),
                                nth=_group(kind, wanted.aspect))
        await self._ui.activate(TUNE_ROLE, _count_name(wanted.count), nth=_group(kind))
        for name in self._image_tuning_radios(wanted):
            if not await self._ui.checked(TUNE_ROLE, name):
                await self._ui.dispatch_click(TUNE_ROLE, name)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            await self._ui.activate("button", SAVE, exact=True)
            saved = await log.next(SAVE_METHOD, timeout_s=SAVE_TIMEOUT_S)
        if saved is None or saved.status >= 400:
            raise BrowserError(f"Flow did not save the {kind} settings",
                               hint="re-run; if it persists, the Flow UI changed")

    async def submit_for_quote(self, text: str, *, timeout_s: float = 90.0,
                               expect_generation: bool = False,
                               attached: Sequence[str] = (),
                               characters: Sequence[str] = ()) -> AgentTurn:
        """Send the instruction and read Flow's structured permission request for it.

        The quote comes from the StreamChat response to this message. Page text is a fallback
        for one case only: no reply was read (Flow can keep the stream open while its permission
        card waits for a click, live 2026-11-11) and Flow's own card is up; see ``_quote_on_page``
        for the guards that keep an echoed prompt or an older message from faking a price.

        ``expect_generation``: the model generates without asking (free images), so a reply
        without a quote is no answer yet. The agent can end one reply with "I will generate…"
        and send the generation in a later one, well after REPLY_GRACE_S (live, 2026-11-02):
        wait for it, and never call such a reply "nothing was made".

        ``attached`` and ``characters``: the media and character ids attached to this message, in
        order. A page-read quote verifies them in the chat request's body (``_quote_on_page``).
        """
        self._chat_asked = False  # a new message answers (or drops) any earlier question
        async with self._ui.responses(marker=CHAT_RPC, fetch_bodies=True,
                                      watch=(CHANNEL_RPC,)) as log:
            await self._ui.type_text(PROMPT_EDITOR, text)
            await self._wait_for_prompt(PROMPT_EDITOR, text)
            before = await self._approve_options()  # requests already in the chat
            self._last_probe = None
            await self._ui.key("Enter")
            log_debug("sent the message; waiting up to %.0f s for Flow's reply", timeout_s)
            deadline = self._now() + timeout_s
            seen: list[object] = []
            answered = lost = False
            card_since: float | None = None  # when the page's card first showed a quote
            while self._now() < deadline:
                response = await log.next(CHAT_METHOD, timeout_s=self._poll_s)
                if response is None:
                    # Nothing was read: the stream may still be open. A structured request would
                    # end it, so the card must stay up for a grace period before it is trusted.
                    if await self._quote_on_page(log, before, attached, characters) is None:
                        card_since = None
                        continue
                    card_since = self._now() if card_since is None else card_since
                    if self._now() - card_since >= PAGE_QUOTE_GRACE_S:
                        log_debug("page quote: the card stayed up %.0f s with no reply read",
                                  PAGE_QUOTE_GRACE_S)
                        break
                    continue
                answered = True
                log_debug("StreamChat reply read: status %s, %d chars", response.status,
                          len(response.text))
                if response.status >= 400:
                    continue
                lost = lost or not response.text  # live: Chrome can drop a reply body
                body = response.request_body
                quote = None
                for _, payload in payloads(response.text):
                    seen.append(payload)
                    quote = parse_permission(payload) or quote  # the last ask is the one waiting
                if quote is not None:  # a request to approve always wins
                    return AgentTurn(await self._ui.text_of(AGENT_MESSAGE), quote,
                                     tuple(sent_characters(body)), tuple(sent_media(body)),
                                     tuple(agent_generated(seen)))
                generated = agent_generated(seen)
                if generated:  # a free model: Flow generated without asking (live)
                    return AgentTurn(await self._ui.text_of(AGENT_MESSAGE), None,
                                     tuple(sent_characters(body)), tuple(sent_media(body)),
                                     tuple(generated))
                text = await self._ui.text_of(AGENT_MESSAGE)
                asked = chat_ask(text)
                if asked is not None:  # live 2026-12-04: it waits for a "yes" in the chat
                    self._chat_asked = True
                    priced = (Quote(asked.count, asked.kind, asked.credits) if asked.credits
                              else None)
                    return AgentTurn(text, priced, tuple(sent_characters(body)),
                                     tuple(sent_media(body)), chat_ask=asked,
                                     quote_source="chat" if priced else "stream")
                if not expect_generation:
                    deadline = min(deadline, self._now() + REPLY_GRACE_S)
        # A reply is captured only when its stream ends (live: ~47 s for free images): an open
        # stream at the deadline may still be generating, so it is never "nothing was spent"
        on_page = await self._quote_on_page(log, before, attached, characters)
        if on_page is not None:  # no structured request was read, but Flow's own card is up
            log_debug("page quote: using %s", on_page.quote)
            return on_page
        log_debug("no quote: reply read=%s, lost=%s, generated=%s", answered, lost,
                  bool(agent_generated(seen)))
        return AgentTurn(await self._ui.text_of(AGENT_MESSAGE), None,
                         generating=agent_pending(seen) or not answered or expect_generation,
                         answered=answered, lost=lost)

    async def _approve_options(self) -> int | None:
        """How many Approve options the chat holds (answered requests keep theirs, disabled);
        None when the page cannot be read."""
        try:
            count = len(await self._ui.enabled("radio", APPROVE))
        except BrowserError as exc:
            log_debug("page quote: could not count the Approve options before sending: %s", exc)
            return None
        log_debug("page quote: the chat held %d Approve option(s) before the message", count)
        return count

    async def _quote_on_page(self, log: ResponseLog, before: int | None,
                             attached: Sequence[str] = (),
                             characters: Sequence[str] = ()) -> AgentTurn | None:
        """Flow's request as the permission card shows it, for when no reply could be read.

        Live (2026-11-11) Flow's chat reply never ended while its card waited, so no body was
        read; then the chat moved to a WebChannel (findings). The price is then Flow's own
        question in its newest agent message, and only when every guard holds, so the prompt (or
        an older message) cannot fake it:

        - a chat message was sent in this run (``log``): a StreamChat request, or a WebChannel
          POST that carries a message (the opening ``count=0`` does not);
        - the chat holds more Approve options than before the message (``before``), so the card
          is new, not a request left waiting by an earlier run;
        - exactly one Approve option is enabled, on the newest request (what
          ``approve_and_follow`` needs, and the card is up);
        - the newest agent message holds one question of Flow's exact shape, and the newest
          permission card shows the same credits;
        - the caller still runs every check on the Quote (kind, count, plan, ``--max-credits``)
          and on the attachments the turn reports, and ``approve_and_follow`` reads the card's
          cost again before it presses Approve.

        The attachments come from the request body. A StreamChat body is read by its slots. A
        WebChannel body's shape is not confirmed, so ``attached`` and ``characters`` must each
        appear in it verbatim and in order (or be read by the old slots, exactly); what was not
        found is reported as sent, so the caller's check refuses it.

        Every guard is read before any is judged, and each is logged (``-vv``) when what was
        seen changes, so a run that fell short says which guard and what it saw.
        """
        stream_sent = log.requests(CHAT_METHOD)
        channel_posts = log.requests(CHANNEL_METHOD)
        channel_sent = [body for body in channel_posts if channel_text(body) is not None]
        sent = channel_sent or stream_sent
        seen: list[str] = []  # one line per guard: PASS or FAIL, and what was observed
        flags: list[bool] = []
        message = card_text = ""
        try:
            flags = await self._ui.enabled("radio", APPROVE)
            message = await self._ui.text_of(AGENT_MESSAGE)
            card_text = await self._ui.text_of(PERMISSION_LAST)
        except BrowserError as exc:  # a page that cannot be read now is no quote
            seen.append(f"FAIL page read: {exc}")
        waiting = [i for i, ok in enumerate(flags) if ok]
        asked = {m.groups() for m in _ASKED.finditer(message)}
        shown = _SHOWN_COST.search(card_text)
        seen.append(f"{'PASS' if sent else 'FAIL'} chat request sent in this run: "
                    f"{len(stream_sent)} StreamChat request(s), {len(channel_posts)} WebChannel "
                    f"POST(s) of which {len(channel_sent)} carry a message, body lengths "
                    f"{[len(body) for body in sent]}")
        fresh = before is not None and len(flags) > before
        seen.append(f"{'PASS' if fresh else 'FAIL'} a new Approve option showed: before="
                    f"{before}, now={len(flags)}")
        only = waiting == [len(flags) - 1]
        seen.append(f"{'PASS' if only else 'FAIL'} exactly one Approve option enabled, the "
                    f"newest: enabled at {waiting} of {len(flags)}")
        seen.append(f"{'PASS' if len(asked) == 1 else 'FAIL'} one question of Flow's shape in "
                    f"the newest agent message: {len(message)} chars, found {sorted(asked)}, "
                    f"tail {message[-160:]!r}")
        agree = (len(asked) == 1 and shown is not None
                 and _credits(next(iter(asked))[2]) == _credits(shown.group(1)))
        seen.append(f"{'PASS' if agree else 'FAIL'} the permission card shows the same credits: "
                    f"{len(card_text)} chars, read {shown.group(1) if shown else None}, "
                    f"tail {card_text[-120:]!r}")
        verdict = bool(sent) and fresh and only and agree
        media: tuple[str, ...] = ()
        characters_sent: tuple[str, ...] = ()
        if sent:
            body = sent[-1]
            if channel_sent:
                media, how_media = _channel_attachments(body, 1, attached)
                characters_sent, how_chars = _channel_attachments(body, 3, characters)
                found = f"WebChannel body: media {how_media}; characters {how_chars}"
            else:
                media, characters_sent = tuple(sent_media(body)), tuple(sent_characters(body))
                found = (f"StreamChat body slots: media {list(media)}, "
                         f"characters {list(characters_sent)}")
            right = (list(dict.fromkeys(media)) == list(dict.fromkeys(attached))
                     and set(characters_sent) == set(characters))
            seen.append(f"{'PASS' if right else 'FAIL'} the attachments are in the chat request "
                        f"(the caller refuses a run if not): expected media {list(attached)}, "
                        f"characters {list(characters)}; {found}")
        await self._debug_card(seen, verdict)
        if not verdict:
            return None
        count, kind, credits = next(iter(asked))
        return AgentTurn(message, Quote(int(count), kind, _credits(credits)), characters_sent,
                         media, quote_source="page")

    async def _debug_card(self, seen: list[str], verdict: bool) -> None:
        """Log what the card probe saw, once per change, with a look at the option controls'
        roles and names (the cause if Approve is not found by its label)."""
        if not _LOG.isEnabledFor(logging.DEBUG):
            return
        probe = [*seen, str(verdict)]
        if probe == self._last_probe:
            return
        self._last_probe = probe
        try:
            roles = {
                f"{role} {word}": await self._ui.enabled(role, re.compile(word, re.I))
                for role in ("radio", "button") for word in ("approve", "reject")}
            names = await self._ui.labels("radio", re.compile("approve|reject", re.I))
            names += await self._ui.labels("button", re.compile("approve|reject", re.I))
        except BrowserError as exc:
            roles, names = {}, [f"unreadable: {exc}"]
        log_debug("page quote probe (%s)", "QUOTE TAKEN" if verdict else "no quote")
        for line in seen:  # one record per line, so each carries the logger's name
            log_debug("page quote: %s", line)
        log_debug("page quote: options by role, enabled flags: %s", roles)
        log_debug("page quote: option labels the page shows: %s", names)

    async def _wait_for_prompt(self, editor: str, text: str) -> None:
        """Send only once the editor shows the prompt: a long prompt is inserted at once, and an
        immediate Enter sent an empty box (live)."""
        tail = " ".join(text.split())[-PROMPT_TAIL:]
        for _ in range(PROMPT_POLLS):
            if tail in " ".join((await self._ui.text_of(editor)).split()):
                return
            await self._ui.pause(250)
        raise BrowserError("Flow's editor does not show the whole prompt; nothing was sent",
                           hint="re-run; if it persists, shorten the prompt or add --visible to "
                                "watch it")

    async def reject(self, *, expect: bool = True) -> int:
        """Reject every request still waiting in the chat and say how many were pressed.

        Answered requests keep disabled radios, so the first "Reject" on the page can be an old
        one (live). With ``expect`` (a quote was just read) the request may render a moment
        after the stream, so wait for it before concluding there is nothing to reject."""
        pressed = 0
        if self._chat_asked:  # the question is plain chat text: decline it the same way
            async with self._ui.responses(marker=CHAT_RPC) as log:
                await self._send_chat(CHAT_NO)
                self._chat_asked = False
                await log.next(CHAT_METHOD, timeout_s=REJECT_REPLY_TIMEOUT_S)
            pressed, expect = 1, False
        for _ in range(REJECT_WAIT_POLLS if expect else 0):
            if any(await self._ui.enabled("radio", REJECT)):
                break
            await self._ui.pause(500)
        cards = 0
        # Each Reject starts an agent turn ("I've cancelled…", ~24 s live). Wait for its reply:
        # left unfinished, Flow gave it as the answer to the next run's prompt (2026-11-02).
        async with self._ui.responses(marker=CHAT_RPC) as log:
            for _ in range(REJECT_ROUNDS):
                waiting = [i for i, ok in enumerate(await self._ui.enabled("radio", REJECT))
                           if ok]
                if not waiting:
                    break
                await self._ui.activate("radio", REJECT, exact=True, nth=waiting[0])
                await self._ui.pause(1000)
                cards += 1
            else:
                raise BrowserError("Flow still shows a waiting request after Reject",
                                   hint="press Reject on it in Flow, never Approve")
            for _ in range(cards):
                await log.next(CHAT_METHOD, timeout_s=REJECT_REPLY_TIMEOUT_S)
        return pressed + cards

    async def _send_chat(self, text: str) -> None:
        await self._ui.type_text(PROMPT_EDITOR, text)
        await self._wait_for_prompt(PROMPT_EDITOR, text)
        await self._ui.key("Enter")

    async def say_yes_and_follow(self, *, count: int, credits: int, timeout_s: float,
                                 kind: str, known: set[str] | frozenset[str] = frozenset()
                                 ) -> FlowOutcome:
        """Answer Flow's plain-text question (no card) with yes, then follow the paid job, like
        ``approve_and_follow``. Only after a turn whose chat question quoted ``credits``."""
        if not self._chat_asked:
            raise BrowserError("Flow has no question waiting in its chat; nothing was spent",
                               hint="re-run to get a fresh quote")
        error_tiles = await self._ui.count(ERROR_TILE)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            since = self._clock()
            self.started = True
            await self._send_chat(CHAT_YES)
            self._chat_asked = False
            log_debug("answered Flow's chat question (%d credits) with yes", credits)
            return await self._follow(log, count, timeout_s, kind, since, exclude=known,
                                      error_tiles=error_tiles)

    async def approve_and_follow(self, *, count: int, credits: int, timeout_s: float,
                                 kind: str, known: set[str] | frozenset[str] = frozenset()
                                 ) -> FlowOutcome:
        """Approve the one waiting request, only if it shows the cost that was checked."""
        flags = await self._ui.enabled("radio", APPROVE)
        waiting = [i for i, ok in enumerate(flags) if ok]
        # The quote just read must be the only request that can be approved, and the newest one:
        # its cost is read from the newest permission message below.
        if waiting != [len(flags) - 1]:
            raise BrowserError(f"found {len(waiting)} waiting Approve options, not exactly one "
                               "on the newest request; nothing was spent",
                               hint="re-run; if it persists, check Flow's chat for old requests")
        # Live: the agent can ask twice in one run; the waiting request may not be the quote read.
        shown = _SHOWN_COST.search(await self._ui.text_of(PERMISSION_LAST))
        shown_credits = int(shown.group(1).replace(",", "")) if shown else None
        if shown_credits != credits:
            raise PlanMismatchError(f"Flow's waiting request shows {shown_credits} credits, not "
                                    f"the {credits} that were checked; nothing was spent",
                                    hint="re-run to get a fresh quote")
        error_tiles = await self._ui.count(ERROR_TILE)  # "Failed" cards already in the chat
        async with self._ui.responses(marker=FLOW_RPC) as log:
            since = self._clock()
            self.started = True
            await self._ui.activate("radio", APPROVE, exact=True, nth=waiting[0])
            # ``known``: media that existed before the run, which a back-to-back run's clip
            # (inside the creation-time slack) would otherwise be taken for.
            return await self._follow(log, count, timeout_s, kind, since, exclude=known,
                                      error_tiles=error_tiles)

    async def projects(self) -> list[FlowProject]:
        async with self._ui.responses(marker=FLOW_RPC) as log:
            await self._ui.goto(HOME_URL)
            response = await log.next("UpteDb", timeout_s=30.0)
        if response is None:
            raise BrowserError("Flow did not list the projects",
                               hint="re-run; if it persists, the Flow UI changed")
        return decode_projects(decode_batch(response.text).get("UpteDb"))

    async def contents(self, project_id: str) -> ProjectContents:
        async with self._ui.responses(marker=FLOW_RPC) as log:
            await self.open_project(project_id)
            response = await log.next("Zzl0ze", timeout_s=30.0)
        if response is None:
            raise BrowserError("Flow did not list the project's media",
                               hint="re-run; if it persists, the Flow UI changed")
        if not response.text:  # Chrome sometimes drops the page's reply body (live)
            return await self.read_contents(project_id)
        return decode_contents(decode_batch(response.text).get("Zzl0ze"))

    async def read_contents(self, project_id: str) -> ProjectContents:
        """Read the project from the current Flow page without navigating away."""
        status, text = await self._ui.batch_rpc(
            "Zzl0ze", json.dumps([f"projects/{project_id}", None, None, None, [1]]))
        if status >= 400 or not text:
            raise BrowserError(f"Flow did not list the project's media (HTTP {status})",
                               hint="re-run; if it persists, the Flow UI changed")
        return decode_contents(decode_batch(text).get("Zzl0ze"))

    async def tools(self) -> list[FlowTool]:
        """Every Tool the account can see (free, and listing copies nothing)."""
        status, text = await self._ui.batch_rpc("tRARke", "[]")
        if status >= 400:
            raise BrowserError(f"Flow did not list its tools (HTTP {status})",
                               hint="re-run; if it persists, the Flow UI changed")
        return decode_tools(decode_batch(text).get("tRARke"))

    async def tool_files(self, tool_id: str, version_id: str) -> list[ToolFile]:
        """A Tool version's code. Reading a template makes Flow add a remix of it to the account
        (live), whether this call or the Tool's page sends the read: callers must ask first."""
        status, text = await self._ui.batch_rpc(
            "ZLaYcd", json.dumps([f"applets/{tool_id}/versions/{version_id}"]))
        if status >= 400:
            raise BrowserError(f"Flow did not return tool {tool_id} (HTTP {status})",
                               hint="re-run; if it persists, the Flow UI changed")
        return decode_tool_files(decode_batch(text).get("ZLaYcd"))

    async def build_tool(self, url: str, text: str, *, timeout_s: float) -> ToolBuild:
        """Send ``text`` to the Tool agent at ``url`` and wait until it has really finished."""
        text = " ".join(text.split())  # Enter sends, so a line break would cut the description
        await self._ui.goto(url)
        await self._ui.wait_for(TOOL_EDITOR, timeout_s=PAGE_READY_S)
        await self._ui.type_text(TOOL_EDITOR, text)
        await self._wait_for_prompt(TOOL_EDITOR, text)
        await self._ui.activate("button", START, exact=True)
        start = self._now()
        worked, quiet = False, 0
        while self._now() < start + timeout_s:
            if await self._ui.visible("button", AGENT_FAILED, exact=True):
                raise ServerError("Flow's tool agent said: Something went wrong",
                                  hint="wait a few minutes before re-running: each try counts "
                                       "toward Flow's daily limit for tools")
            busy = await self._ui.visible("button", AGENT_STOP, exact=True)
            worked = worked or busy
            quiet = 0 if busy else quiet + 1
            if worked and quiet >= TOOL_QUIET_POLLS:
                return ToolBuild(self._tool_id(), False)
            if not worked and self._now() >= start + TOOL_START_S:
                raise ServerError("Flow's tool agent did not start",
                                  hint="wait a few minutes before re-running: each try counts "
                                       "toward Flow's daily limit for tools")
            await self._ui.pause(TOOL_POLL_MS)
        return ToolBuild(self._tool_id(), True)

    def _tool_id(self) -> str:
        match = TOOL_ID.search(self._ui.current_url())
        if match is None:
            raise ServerError("Flow's tool agent opened no tool page",
                              hint="check the Tools page in Flow before re-running")
        return match.group(1)

    async def finish_tool(self) -> None:
        if await self._ui.visible("button", TOOL_DONE, exact=True):
            await self._ui.activate("button", TOOL_DONE, exact=True)
            await self._ui.pause(TOOL_POLL_MS)

    async def saved_tool(self, tool_id: str, *, not_version: str | None = None) -> FlowTool | None:
        """The Tool once the list shows a saved version (a different one, after an edit)."""
        for _ in range(TOOL_LIST_POLLS):
            found = next((t for t in await self.tools() if t.id == tool_id), None)
            if found is not None and found.version_id and found.version_id != not_version:
                return found
            await self._ui.pause(TOOL_POLL_MS)
        return None

    async def media_details(self, media_id: str) -> FlowMedia | None:
        """One media with its signed links (the project list leaves them out)."""
        status, text = await self._ui.batch_rpc("as29s", json.dumps([media_id]))
        if status >= 400:
            raise BrowserError(f"Flow did not return media {media_id} (HTTP {status})",
                               hint="re-run; if it persists, the Flow UI changed")
        records = media_records("as29s", decode_batch(text).get("as29s"))
        return next((r for r in records if r.media_id == media_id), None)

    async def download_upscaled(self, project_id: str, media_id: str, upscale: str) -> bytes:
        """Select the upscale item in "Download media" and decode Flow's ``SPrCad`` reply."""
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/edit/{media_id}")
        await self._button_ready(DOWNLOAD_MEDIA, exact=True)
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/edit/{media_id}"):
            raise BrowserError("Flow opened a different image; nothing was upscaled")
        await self._ui.click("button", DOWNLOAD_MEDIA, exact=True)
        items: list[str] = []
        for _ in range(DOWNLOAD_MENU_POLLS):
            items = await self._ui.labels("menuitem", re.compile("."))
            if items:
                break
            await self._ui.pause(500)
        wanted = UPSCALE_ITEMS[upscale]
        matched = [item for item in items if wanted in item]
        if not matched:
            original = f"{upscale.upper()} Original size".lower()
            if any(original in item.lower() for item in items):
                raise ValidationError(
                    f"this image is already {upscale}; download it without --upscale"
                )
            if items:
                raise ValidationError(
                    f"Flow's Download media menu does not offer {wanted!r} for this image"
                )
            raise BrowserError("Flow's Download media menu did not open; nothing was upscaled",
                               hint="re-run; if it persists, the Flow UI changed")
        if (any("upgrade" in item.lower() for item in matched)
                or await self._ui.disabled("menuitem", wanted)):
            raise ValidationError(
                f"Flow offers {upscale} upscale for this image only on a higher Google plan "
                "(the menu says Upgrade)"
            )
        async with self._ui.responses(marker=FLOW_RPC) as log:
            await self._ui.click("menuitem", wanted)
            reply = await log.next(UPSCALE_METHOD, timeout_s=UPSCALE_TIMEOUT_S)
        data = _upscaled_bytes(decode_batch(reply.text).get(UPSCALE_METHOD)
                               if reply is not None and reply.status < 400 else None)
        if not data:
            raise BrowserError(f"Flow's {UPSCALE_METHOD} reply carried no upscaled image",
                               hint="check the image and your credits in Flow before retrying")
        return data

    async def upload(self, path: Path, known_ids: set[str] | frozenset[str] = frozenset()) -> str:
        """Upload a local file (the caller has the person's --i-have-rights)."""
        await self._ui.activate("button", INGREDIENTS, exact=True)
        await self._ui.pause(1500)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            since = self._clock()
            await self._ui.choose_file("button", UPLOAD_MEDIA, path)
            # Flow asks "Rights to use this image" only on a first upload (live).
            for _ in range(10):
                await self._ui.pause(500)
                if await self._ui.visible("button", AGREE, exact=True):
                    await self._ui.dispatch_click("button", AGREE)
                    break
            if await log.next("maseQ", timeout_s=120.0) is None:
                raise BrowserError(f"Flow did not upload {path.name}",
                                   hint="re-run; if it persists, the Flow UI changed")
            deadline = self._now() + 60.0
            while self._now() < deadline:
                response = await log.next("as29s", timeout_s=self._poll_s)
                if response is None:
                    continue
                for media in media_records("as29s", decode_batch(response.text).get("as29s")):
                    if media.media_id in known_ids:
                        continue  # existed before this upload
                    if media.created is not None and media.created >= since - CREATED_SLACK_S:
                        return media.media_id
        raise BrowserError(f"Flow did not report the uploaded {path.name}",
                           hint="check the project's Uploads in Flow")

    async def show_tiles(self, project_id: str, titles: list[str]) -> None:
        """Reload until every title has its tile: right after an upload, a reload can list the
        project without it (live), and attach works by the tile."""
        for _ in range(TILE_RELOADS):
            await self.open_project(project_id)
            for _ in range(TILE_POLLS):
                missing = [t for t in titles if not await self._ui.has_text(t)]
                if not missing:
                    return
                await self._ui.pause(1000)
        raise BrowserError(f"Flow does not show {', '.join(missing)} yet; nothing was sent",
                           hint="re-run in a minute, passing the reported uploads' media ids")

    async def attach(self, title: str) -> None:
        await self._ui.hover_text(title)
        await self._ui.dispatch_click_near("button", MORE, title)
        await self._ui.pause(800)
        await self._ui.dispatch_click("menuitem", ADD_TO_PROMPT)
        await self._ui.pause(800)

    async def attach_character(self, name: str) -> None:
        """Attach a character from the + panel's Characters tab (Flow lists them by name only).

        The panel acts on its highlighted item, which is the first one, not on the item clicked
        (live: clicking the third attached nothing, Enter attached the first). Searching for the
        name leaves it as the only, highlighted option. The quote's request is checked by id."""
        await self._ui.activate("button", INGREDIENTS, exact=True)
        await self._ui.pause(1500)
        await self._ui.dispatch_click("tab", CHARACTERS_TAB)
        await self._ui.pause(1500)
        await self._ui.fill_first(SEARCH_ASSETS, name)  # replaces an earlier search
        await self._ui.pause(2000)
        shown = await self._ui.labels("option", re.compile("."))
        if not shown or shown[0] != name:  # the panel acts on its first option
            raise ValidationError(f"Flow's character search for {name!r} lists "
                                  f"{shown[:3] or 'nothing'} first; nothing was sent",
                                  hint="rename the character so no other name contains it: "
                                       "aistudio flow character rename <id> NAME")
        await self._ui.dispatch_click("option", name, exact=True)  # attaches and closes (live)
        await self._ui.pause(800)

    async def rename_character(self, project_id: str, character_id: str, name: str) -> None:
        args = [[project_id, character_id, None, [1, name]], [["entity_info.display_name"]]]
        status, text = await self._ui.batch_rpc("rzMKMb", json.dumps(args))
        if status >= 400 or character_name(decode_batch(text).get("rzMKMb")) != name:
            raise BrowserError(f"Flow did not rename character {character_id}",
                               hint="check its name in Flow's Characters; re-run to retry")

    async def set_personality(self, project_id: str, character_id: str, text: str) -> None:
        """The character page's "Character personality" (free; findings, plan F)."""
        args = [[project_id, character_id, None, [1, None, [None, None, text]]],
                [["entity_info.character_info.personality_notes"]]]
        status, reply = await self._ui.batch_rpc("rzMKMb", json.dumps(args))
        if status >= 400:
            raise BrowserError(f"Flow did not save the personality of character {character_id} "
                               f"(HTTP {status})", hint="re-run; nothing else changed")
        record = decode_batch(reply).get("rzMKMb")  # the character record (live)
        if (record_character_id(record) != character_id
                or (personality_notes(record) or "") != text):  # "" clears the notes
            raise BrowserError(f"Flow did not save the personality of character {character_id} "
                               "as sent", hint="check it on the character's page in Flow; "
                                               "re-run to retry")

    async def create_character_record(self, project_id: str, name: str) -> tuple[str, str]:
        """An empty, named character (free; what "Add from project" sends first): its id and
        the name Flow stored."""
        status, text = await self._ui.batch_rpc(
            "C4BZMd", json.dumps([[project_id, None, None, [1, name, []]]]))
        payload = decode_batch(text).get("C4BZMd") if status < 400 else None
        cid = character_id(payload)
        if cid is None:
            raise BrowserError("Flow did not confirm the new character",
                               hint='check "aistudio flow character list" for it before '
                                    're-running (re-run with the same name, never another)')
        return cid, character_name(payload) or name

    async def link_photo(self, project_id: str, character_id: str, media_id: str) -> str:
        """Make a project image the character's image; returns the copy Flow makes (free)."""
        return await self._copy_into_slot(
            project_id, character_id, media_id, PORTRAIT_SLOT,
            f"Flow created character {character_id} but did not add the photo",
            "do not re-run; add a photo to it in Flow's Characters, or rename it")

    async def _copy_into_slot(self, project_id: str, character_id: str, media_id: str,
                              slot: int, failure: str, hint: str) -> str:
        """``Sc7aEb``: copy a project image into a character slot (0 portrait, 1 body)."""
        args = [media_id, None, None, project_id, None, None, None,
                [None, None, [character_id, [slot]]], None,
                str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()]  # client ids, as the page
        status, text = await self._ui.batch_rpc("Sc7aEb", json.dumps(args))
        image = linked_image(decode_batch(text).get("Sc7aEb")) if status < 400 else None
        if image is None:
            raise BrowserError(failure + (f" (HTTP {status})" if status >= 400 else ""),
                               hint=hint)
        return image

    async def stitch(self, clips: list[list[Any]], *, timeout_s: float) -> bytes:
        """Join clips ``[media_id, None, [start], [end]]`` into one MP4 ("Download scene")."""
        status, text = await self._ui.batch_rpc("GjQLTd", json.dumps([clips]))
        job = stitch_job(decode_batch(text).get("GjQLTd")) if status < 400 else None
        if job is None:
            raise BrowserError("Flow did not start stitching the clips",
                               hint="re-run; if it persists, the Flow UI changed")
        deadline, failures = self._now() + timeout_s, 0
        while self._now() < deadline:
            await self._ui.pause(STITCH_POLL_MS)
            try:
                status, text = await self._ui.batch_rpc("IxdSwd", json.dumps([[[job]]]))
            except WindowClosedError:
                raise
            except BrowserError:  # one failed poll counts like an unreadable reply
                status, text = 0, ""
            state, data = (stitch_state(decode_batch(text).get("IxdSwd")) if status < 400
                           else (None, None))
            if state is None:
                failures += 1
                if failures >= STITCH_FAILURES:
                    last = (f"HTTP {status}" if status >= 400 else "no reply" if not status
                            else f"HTTP {status}, unreadable")
                    raise BrowserError(f"Flow stopped answering about the stitch (last reply "
                                       f"{last})",
                                       hint="re-run; if it persists, sign in again with "
                                            '"aistudio login"; nothing was spent')
                continue
            failures = 0
            if state == _STITCH_RUNNING:
                continue
            if state == _STITCH_DONE and data:
                return base64.b64decode(data)
            raise ServerError(f"Flow could not stitch the clips (state {state})",
                              hint="check the clips in Flow; nothing was spent")
        raise WaitTimeoutError("Flow was still stitching when --timeout passed",
                               hint="re-run with a larger --timeout; nothing was spent")

    async def open_character(self, project_id: str) -> str:
        """Open the character page and return the image model it will use (its picker)."""
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/character")
        await self._ui.wait_for(EDITOR_ANY, timeout_s=PAGE_READY_S)
        return _label(await self._ui.inner_text("button", CHARACTER_MODEL, exact=True))

    async def edit_label(self, project_id: str, workflow_id: str) -> str:
        """Open the clip's editor by its workflow id and read the edit box's model."""
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/edit/{workflow_id}")
        try:
            await self._ui.wait_for(EDITOR_ANY, timeout_s=PAGE_READY_S)
        except WindowClosedError:
            raise
        except BrowserError as exc:
            raise BrowserError("Flow's editor showed no edit box for this clip; nothing was spent",
                               hint="open the clip in Flow: it may be in Trash, alone or with its "
                                    "scene") from exc
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/edit/{workflow_id}"):
            raise BrowserError("Flow opened a different clip; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        match = _EDIT_MODEL.search(" ".join((await self._ui.text_of("body")).split()))
        if match is None:
            raise BrowserError("Flow showed no edit box for this clip; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        return _label(match.group(1))

    async def edit(self, prompt: str, *, timeout_s: float, known: set[str]) -> FlowOutcome:
        """Call after edit_label. Flow edits without a quote (a direct spend, priced first) and
        makes a new clip. Only an edit's media created after Start, and not in ``known`` (the
        source and the project's media before Start), are followed."""
        await self._ui.type_text(EDITOR_LAST, prompt)
        await self._wait_for_prompt(EDITOR_LAST, prompt)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            since = self._clock()
            self.started = True
            await self._ui.click("button", START, exact=True, nth=-1)
            return await self._follow(log, 1, timeout_s, "video", since, exclude=known,
                                      model_key=EDIT_MODEL_KEYS)

    async def _open_character_page(self, project_id: str, character_id: str) -> None:
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/character/{character_id}")
        await self._ui.wait_for(EDITOR_ANY, timeout_s=PAGE_READY_S)
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/character/{character_id}"):
            raise BrowserError("Flow opened another page than the character; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")

    async def open_body(self, project_id: str, character_id: str) -> str:
        """Open the character's page in body mode; return the image model it will use."""
        await self._open_character_page(project_id, character_id)
        await self._body_slot()
        return _label(await self._ui.inner_text("button", CHARACTER_MODEL, exact=True))

    async def _body_slot(self) -> None:
        """Make the body slot the active one (clicking "Create body" again when the page has
        not loaded yet or fell back to the portrait); raise when it never takes."""
        for _ in range(BODY_TRIES):
            if await self._ui.count(BODY_CHIP):
                return
            await self._ui.dispatch_click("button", CREATE_BODY)
            await self._ui.pause(BODY_PAUSE_MS)
        if not await self._ui.count(BODY_CHIP):  # Start would add to the portrait instead
            raise BrowserError("Flow did not switch to body mode; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")

    async def set_voice(self, project_id: str, character_id: str, ref: str | None) -> None:
        """Give the character a voice: a preset's lower-case name or a custom voice's media id;
        None removes it (free; what picking a voice or "Remove" sends, live)."""
        info: list[Any] = [None, [[None, ref]]] if ref else []
        args = [[project_id, character_id, None, [1, None, info]], [[VOICE_FIELD]]]
        status, reply = await self._ui.batch_rpc("rzMKMb", json.dumps(args))
        record = decode_batch(reply).get("rzMKMb") if status < 400 else None
        if record_character_id(record) != character_id or character_voice(record) != ref:
            raise BrowserError(f"Flow did not save the voice of character {character_id}"
                               + (f" (HTTP {status})" if status >= 400 else ""),
                               hint="check it on the character's page in Flow; re-run to retry")

    async def save_voice(self, project_id: str, character_id: str, base: str, style: str,
                         name: str, *, description: str) -> tuple[str, str | None]:
        """Save a custom voice (``base`` spoken in ``style``) from the character's "Select a
        voice" dialog, as "Save new voice" does: Flow renders a sample (with a reCAPTCHA token
        only the page can make) and keeps it as an audio media. Returns its media id and its
        workflow id. ``description`` is the preset's dialog text, e.g. "Female, upbeat, …"."""
        await self._open_character_page(project_id, character_id)
        await self._ui.click_selector(VOICE_BUTTON)
        await self._ui.pause(1500)
        await self._ui.fill_first(SEARCH_ASSETS, base)
        await self._ui.pause(1500)
        shown = [" ".join(label.replace("voice_selection", " ").split())
                 for label in await self._ui.labels("option", re.compile("."))]
        if not shown or shown[0] != f"{base} {description}":  # the style applies to the first
            raise ValidationError(f"Flow's voice search for {base!r} lists "
                                  f"{shown[:3] or 'nothing'} first; nothing was saved",
                                  hint="re-run; if it persists, the Flow UI changed")
        await self._ui.fill("textbox", VOICE_STYLE, style)
        await self._ui.pause(800)
        await self._ui.fill_first(VOICE_NAME, name, timeout_s=10.0)
        await self._ui.pause(500)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            self.started = True
            await self._ui.dispatch_click("button", SAVE_VOICE, exact=True)
            saved = await log.next("no0P6", timeout_s=VOICE_SAVE_TIMEOUT_S)
            payload = decode_batch(saved.text).get("no0P6") if saved else None
            media_id = saved_voice(payload)
            if media_id is None:
                raise BrowserError("Flow did not confirm the new voice",
                                   hint='check "aistudio flow character voices" for it before '
                                        "re-running")
            self.paid_media = [media_id]
            named = await log.next("mYWVGd", timeout_s=30.0)  # the page names it (live)
        workflow = opt_index(payload, 0, 0, 2)
        workflow_id = workflow if isinstance(workflow, str) and workflow else None
        if named is None and workflow_id:  # finish it as the page does after a save (live)
            await self._ui.batch_rpc("lt8g5", json.dumps(
                [[media_id, None, None, None, None, [None] * 9 + [1]],
                 [["media.media_metadata.visibility"]]]))
            await self._ui.batch_rpc("mYWVGd", json.dumps(
                [[workflow_id, None, None, [name], project_id], [["metadata.display_name"]]]))
        return media_id, workflow_id

    async def start_body(self, prompt: str, character: FlowCharacter) -> list[FlowMedia]:
        """Call after open_body. Generates the body image (a direct spend: priced first) into
        the character's body slot. The page can fall back to the portrait slot (live,
        2026-11-07: the image then became a new portrait version and no body showed), so a
        request that does not write to the body slot, or that touches the portrait's workflow,
        is held back before it leaves Chrome."""
        await self._ui.type_text(EDITOR_LAST, prompt)
        await self._wait_for_prompt(EDITOR_LAST, prompt)
        await self._body_slot()  # typing must not have moved it

        def to_body(body: str) -> bool:
            return body_request_target(body, character.id, character.body_workflow,
                                       character.portrait_workflow)

        async with self._ui.refuse_requests(BODY_GUARDED, to_body) as refused, \
                self._ui.responses(marker=FLOW_RPC) as log:
            self.started = True
            await self._ui.click("button", START, exact=True, nth=-1)
            image = await log.next("ogiZ0b", timeout_s=180.0)
            if any(is_image_request(body) for body in refused):
                self.started = False  # the image request never reached Flow
                raise BrowserError("Flow's page aimed the body at the portrait; aistudio held "
                                   "the request back, nothing was sent or spent",
                                   hint="re-run; if it persists, the Flow UI changed")
        media = media_records("ogiZ0b", decode_batch(image.text).get("ogiZ0b")) if image else []
        if not media:
            raise BrowserError("Flow sent no body image",
                               hint="check the character in Flow before re-running")
        self.paid_media = [m.media_id for m in media]
        return media

    async def link_body(self, project_id: str, character_id: str, media_id: str) -> str:
        """Make a project image the character's body, as "Add from project" in body mode does
        (``Sc7aEb`` with slot 1; free). Returns the copy Flow makes."""
        return await self._copy_into_slot(project_id, character_id, media_id, BODY_SLOT,
                                          f"Flow did not add the body to character "
                                          f"{character_id}", "re-run; nothing was spent")

    async def choose_character_model(self, label: str) -> None:
        """Pick the image model in the character page's "Select model family" (findings)."""
        await self._ui.dispatch_click("button", CHARACTER_MODEL, exact=True)
        await self._ui.pause(1200)
        await self._ui.dispatch_click("menuitem", re.compile(re.escape(label) + "$"))
        await self._ui.pause(1200)
        shown = _label(await self._ui.inner_text("button", CHARACTER_MODEL, exact=True))
        if shown != label:
            raise BrowserError(f"Flow's character page kept {shown}, not {label}; nothing was "
                               "spent", hint="re-run; if it persists, the Flow UI changed")

    async def start_character(self, description: str) -> CharacterOutcome:
        """Call after open_character (same page load). Creating a character may spend."""
        if not self._ui.current_url().split("?", 1)[0].endswith("/character"):
            raise BrowserError("Flow's character page is not open; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        await self._ui.type_text(EDITOR_ANY, description)
        await self._wait_for_prompt(EDITOR_ANY, description)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            self.started = True
            await self._ui.click("button", START, exact=True)
            created = await log.next("C4BZMd", timeout_s=60.0)
            cid = character_id(decode_batch(created.text).get("C4BZMd")) if created else None
            self.paid_media = [cid] if cid else []
            image = await log.next("ogiZ0b", timeout_s=180.0)
        media = media_records("ogiZ0b", decode_batch(image.text).get("ogiZ0b")) if image else []
        if not media:
            raise BrowserError(f"Flow created character {cid or '(id not seen)'} but sent no image",
                               hint="check the project's Characters in Flow")
        return CharacterOutcome(cid, media)

    async def extend_label(self, project_id: str, workflow_id: str) -> str | None:
        """Open the clip's editor by its workflow id and read the model "Extend (…)" will use
        (None: Omni Extend, which names no model in its menu; see ``_extend_menu_label``)."""
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/edit/{workflow_id}")
        try:
            await self._ui.wait_for(EDITOR_ANY, timeout_s=PAGE_READY_S)
        except WindowClosedError:
            raise
        except BrowserError as exc:  # live: an extension's own editor page is empty
            raise BrowserError("Flow has no editor for this clip; if it is an extension, extend "
                               "the last clip of its scene instead; nothing was spent",
                               hint='see "aistudio flow scene list"; a clip extended moments ago '
                                    "may not be listed yet: wait, then re-run") from exc
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/edit/{workflow_id}"):
            raise BrowserError("Flow opened a different clip; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        return await self._extend_menu_label()

    async def extend_label_in_scene(self, project_id: str, scene_id: str,
                                    last_prompt: str | None, *, clips: int) -> str | None:
        """Open a scene with its LAST clip selected, then read Extend's model (live: an extension
        has no editor of its own; its scene opens with the first clip selected, and Extend
        continues the selected clip). Every check runs before anything is sent."""
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/scene/{scene_id}")
        try:
            await self._ui.wait_for(EDITOR_ANY, timeout_s=PAGE_READY_S)
        except WindowClosedError:
            raise
        except BrowserError as exc:
            raise BrowserError("Flow did not open the scene; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed") from exc
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/scene/{scene_id}"):
            raise BrowserError("Flow opened a different scene; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        shown = await self._ui.count(CLIPS)
        if shown != clips:  # a clip not in the project read yet would be the "last" one here
            raise BrowserError(f"Flow's scene shows {shown} clips, not the {clips} aistudio "
                               "read; nothing was spent",
                               hint='wait until "aistudio flow scene list" shows them all, then '
                                    "re-run")
        await self._ui.click_selector(LAST_CLIP)
        await self._ui.pause(1200)
        try:
            await self._ui.wait_for(LAST_CLIP_SELECTED, timeout_s=5.0)
        except WindowClosedError:
            raise
        except BrowserError as exc:
            raise BrowserError("Flow did not select the scene's last clip; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed") from exc
        snippet = " ".join((last_prompt or "").split())[:PANEL_PROMPT_CHARS].rstrip()
        if snippet and snippet not in " ".join((await self._ui.text_of("body")).split()):
            raise BrowserError("Flow's panel does not show the last clip; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        return await self._extend_menu_label()

    async def _extend_menu_label(self) -> str | None:
        """Open the selected clip's "Add clip" menu and read how "Extend" is offered: the model
        in "Extend (Veo 3.1 - Lite)" (the old Veo Extend, priced from aistudio's table), or None
        for a bare "Extend" (Omni Extend: the model and the cost show in its own box)."""
        await self._ui.dispatch_click("button", ADD_CLIP)
        await self._ui.pause(1200)
        text = " ".join((await self._ui.inner_text("menuitem", EXTEND)).split())
        match = re.search(r"Extend \((.+)\)", text)
        if match is not None:
            return match.group(1).strip()
        if EXTEND_ITEM.search(text):
            return None
        raise BrowserError("Flow offered no Extend for this clip",
                           hint="re-run with --visible to see the clip's Add clip menu; the "
                                "Flow UI may have changed")

    async def extend_quote(self, seconds: int | None) -> ExtendQuote:
        """Call after extend_label returned None (the Add clip menu is open). Opens Omni Extend's
        box, sets its length to ``seconds`` (None keeps Flow's own) and reads what Flow says
        it will use. Free: nothing is sent."""
        await self._ui.dispatch_click("menuitem", EXTEND)
        await self._ui.pause(1500)
        if EXTEND_PANEL not in await self._ui.text_of("body"):
            raise BrowserError("Flow's Extend box did not open; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        return await self._read_extend_settings(seconds)

    async def _read_extend_settings(self, seconds: int | None) -> ExtendQuote:
        """Open the length pop-up, optionally set the slider, read the length and the cost Flow
        shows, close it. The slider takes keys: Home is the shortest, each Right one second."""
        await self._ui.dispatch_click("button", EXTEND_SETTINGS)
        await self._ui.pause(900)
        if seconds is not None:
            await self._ui.press("slider", EXTEND_SLIDER, "Home")
            for _ in range(seconds - EXTEND_MIN_S):
                await self._ui.press("slider", EXTEND_SLIDER, "ArrowRight")
            await self._ui.pause(600)
        shown = await self._ui.text_of(EXTEND_POPUP)
        match = _EXTEND_POPUP.search(shown)
        if match is None:
            raise BrowserError("Flow's Extend length box showed no cost; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        length, credits = int(match.group(1)), int(match.group(2).replace(",", ""))
        if seconds is not None and length != seconds:
            raise BrowserError(f"Flow's Extend length reads {length} s, not {seconds} s; "
                               "nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        for _ in range(EXTEND_CLOSE_TRIES):  # Escape closes it; the chip toggles it otherwise
            await self._ui.key("Escape")
            await self._ui.pause(500)
            if not await self._ui.count(EXTEND_POPUP):
                break
            await self._ui.dispatch_click("button", EXTEND_SETTINGS)
            await self._ui.pause(500)
        else:
            raise BrowserError("Flow's Extend length box would not close; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        chip = _EXTEND_CHIP.search(" ".join((await self._ui.text_of("body")).split()))
        return ExtendQuote(length, credits, _label(chip.group(2)) if chip else None)

    async def extend(self, prompt: str, *, timeout_s: float) -> FlowOutcome:
        """Call after extend_label (the Add clip menu is open). Spends credits."""
        await self._ui.dispatch_click("menuitem", EXTEND)
        await self._ui.pause(1500)
        if EXTEND_PANEL not in await self._ui.text_of("body"):
            raise BrowserError("Flow's Extend panel did not open; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        await self._ui.type_text(EDITOR_LAST, prompt)
        await self._wait_for_prompt(EDITOR_LAST, prompt)
        async with self._ui.responses(marker=FLOW_RPC) as log:
            since = self._clock()
            self.started = True
            await self._ui.click("button", START, exact=True, nth=-1)
            started = await log.next("fZytfe", timeout_s=60.0)
            credits, media = (extend_started(decode_batch(started.text).get("fZytfe"))
                              if started is not None and started.status < 400 else (None, []))
            if not media:
                raise BrowserError("Flow did not start the extension",
                                   hint="it may still be charged: check the project in Flow "
                                        "before re-running")
            self.paid_media = [m.media_id for m in media]
            outcome = await self._follow(log, 1, timeout_s, "video", since,
                                         only=set(self.paid_media))
        return FlowOutcome(outcome.media, credits if outcome.credits_left is None
                           else outcome.credits_left, outcome.timed_out)

    async def extend_omni(self, prompt: str, quote: ExtendQuote, *, timeout_s: float,
                          known: set[str]) -> FlowOutcome:
        """Call after extend_quote (its box is open). Types the prompt, reads the length and the
        cost again (they must still be the quote that was approved), presses Start and follows
        the new clip. Spends credits. Flow's own start reply (fZytfe) names the clip when it is
        still sent; otherwise the media created after Start and not in ``known`` (the source
        and the project's media before Start) are followed, as for an edit."""
        await self._ui.type_text(EDITOR_LAST, prompt)
        await self._wait_for_prompt(EDITOR_LAST, prompt)
        if not await self._ui.visible("button", EXTEND_EXIT, exact=True):  # not the edit box
            raise BrowserError("Flow's Extend box is not the one open; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        again = await self._read_extend_settings(None)
        if (again.seconds, again.credits) != (quote.seconds, quote.credits):
            raise BrowserError(f"Flow's Extend now reads {again.seconds} s for {again.credits} "
                               f"credits, not the {quote.seconds} s for {quote.credits} aistudio "
                               "checked; nothing was spent",
                               hint="re-run; if it persists, the Flow UI changed")
        async with self._ui.responses(marker=FLOW_RPC) as log:
            since = self._clock()
            self.started = True
            await self._ui.click("button", START, exact=True, nth=-1)
            await self._ui.pause(1000)
            await self._refuse_rights()
            started = await log.next("fZytfe", timeout_s=FOLLOW_STARTED_S)
            if started is None:
                await self._refuse_rights()
            only: set[str] | None = None
            credits = None
            if started is not None:
                if started.status >= 400:
                    raise BrowserError("Flow did not start the extension",
                                       hint="it may still be charged: check the project in Flow "
                                            "before re-running")
                credits, media = extend_started(decode_batch(started.text).get("fZytfe"))
                if media:
                    only = {m.media_id for m in media}
                    self.paid_media = [m.media_id for m in media]
            outcome = await self._follow(log, 1, timeout_s, "video", since, only=only,
                                         exclude=known)
        return FlowOutcome(outcome.media, credits if outcome.credits_left is None
                           else outcome.credits_left, outcome.timed_out, outcome.failed)

    async def _refuse_rights(self) -> None:
        """Flow's rights question is the person's to answer: never click it from here."""
        if await self._ui.visible("button", AGREE, exact=True):
            raise BrowserError("Flow asked its rights question and aistudio does not answer it",
                               hint="check the clip's page in Flow before re-running; "
                                    "nothing was confirmed")

    async def open_frames(self, project_id: str, where: str, *, clips: int) -> None:
        """Open a player with Save frame: ``edit/<workflow>`` (a clip's editor) or
        ``scene/<scene>``. Its timeline must show the ``clips`` clips aistudio read."""
        await self._ui.goto(f"{PROJECT_URL.format(id=project_id)}/{where}")
        try:
            await self._ui.wait_for(CANVAS, timeout_s=PAGE_READY_S)
        except WindowClosedError:
            raise
        except BrowserError as exc:
            raise BrowserError("Flow did not show the clip's player; nothing was saved",
                               hint="re-run; if it persists, the Flow UI changed") from exc
        if not self._ui.current_url().split("?", 1)[0].endswith(f"/{where}"):
            raise BrowserError("Flow opened another page than the clip's; nothing was saved",
                               hint="re-run; if it persists, the Flow UI changed")
        await self._ui.pause(2000)  # the timeline lays out after the player
        shown = await self._ui.count(CLIPS)
        if shown != clips:  # a clip not in the project read yet would shift every position
            raise BrowserError(f"Flow's timeline shows {shown} clips, not the {clips} aistudio "
                               "read; nothing was saved",
                               hint='wait until "aistudio flow scene list" shows them all, then '
                                    "re-run")

    async def seek_frame(self, clip: int, at: float | None, *,
                         trim_start: int = 0) -> tuple[int, str]:
        """Call after open_frames. Put the playhead on a frame of the timeline's ``clip``-th clip:
        its last frame, or the one nearest ``at`` seconds into the clip (a scene shows a clip
        from its trim start). Returns the clip's own frame number and the timecode shown, which
        must read that frame."""
        for _ in range(ZOOM_OUTS + 1):
            ruler, area = await self._ui.boxes(RULER), await self._ui.boxes(TIMELINE)
            boxes, total = await self._ui.boxes(CLIPS), timecode_frame(
                await self._ui.text_of(DURATION))
            if not ruler or not area or len(boxes) <= clip or not total:
                raise BrowserError("Flow's player did not show its timeline; nothing was saved",
                                   hint="re-run; if it persists, the Flow UI changed")
            first = boxes[0][0]
            per_frame = (boxes[-1][0] + boxes[-1][2] - first) / total
            start = round((boxes[clip][0] - first) / per_frame)
            end = round((boxes[clip][0] + boxes[clip][2] - first) / per_frame)
            if end <= start:
                raise BrowserError("Flow's timeline shows the clip without length; nothing was "
                                   "saved", hint="re-run; if it persists, the Flow UI changed")
            target = end - 1 if at is None else start + round((at - trim_start) * FPS)
            if at is not None and not start <= target < end:
                raise ValidationError(f"--at {at:g} is outside the clip ({trim_start}-"
                                      f"{trim_start + (end - start) / FPS:.2f} s); nothing was "
                                      "saved")
            x = first + (target + 0.5) * per_frame  # the middle of the frame
            if x <= area[0][0] + area[0][2]:
                break
            await self._ui.dispatch_click("button", ZOOM_OUT, exact=True)
            await self._ui.pause(SEEK_PAUSE_MS)
        else:
            raise BrowserError("Flow's timeline does not show that frame, even zoomed out; "
                               "nothing was saved",
                               hint="re-run with --visible to watch; the Flow UI may have changed")
        y = ruler[0][1] + RULER_ROW_Y
        shown = ""
        for _ in range(2):  # one correction: a click can land a frame off (live)
            await self._ui.click_at(x, y)
            await self._ui.pause(SEEK_PAUSE_MS)
            shown = await self._ui.text_of(TIMECODE)
            reached = timecode_frame(shown)
            if reached == target:
                return target - start + trim_start * FPS, shown
            if reached is None:
                break
            x += (target - reached) * per_frame
        raise BrowserError(f"Flow's player stopped at {shown or 'an unreadable time'}, not the "
                           "frame asked for; nothing was saved",
                           hint="re-run; if it persists, the Flow UI changed")

    async def save_frame(self) -> str:
        """Call after seek_frame. Flow captures the frame in the page and uploads it as a new
        image (live: ``maseQ``, free); returns its media id."""
        async with self._ui.responses(marker=FLOW_RPC) as log:
            self.started = True
            await self._ui.dispatch_click("button", SAVE_FRAME, exact=True)
            reply = await log.next("maseQ", timeout_s=60.0)
        media_id = (saved_frame(decode_batch(reply.text).get("maseQ"))
                    if reply is not None and reply.status < 400 else None)
        if media_id is None:
            raise BrowserError("Flow did not report the saved frame",
                               hint="check the project's images in Flow before re-running")
        return media_id

    async def credits(self) -> int | None:
        async with self._ui.responses(marker=FLOW_RPC) as log:
            await self._ui.goto(HOME_URL)
            for _ in range(ACCOUNT_POLLS):
                if await self._ui.visible("button", ACCOUNT, exact=True):
                    break
                await self._ui.pause(500)
            else:  # live 2026-12-04: only a project page has the account menu
                listed = await log.next("UpteDb", timeout_s=30.0)
                found = (decode_projects(decode_batch(listed.text).get("UpteDb"))
                         if listed is not None else [])
                if not found:
                    raise NotFoundError("Flow shows the account menu only inside a project, "
                                        "and this account has none",
                                        hint="make one: aistudio flow project create TITLE")
                await self._ui.goto(PROJECT_URL.format(id=found[0].id))
                await self._button_ready(ACCOUNT, exact=True)
        await self._ui.activate("button", ACCOUNT, exact=True)
        match = None
        for _ in range(CREDIT_POLLS):  # the menu can open before it shows the count (live)
            await self._ui.pause(800)
            match = _CREDITS.search(await self._ui.text_of("body"))
            if match:
                break
        await self._ui.key("Escape")
        return int(match.group(1).replace(",", "")) if match else None

    async def _follow(self, log: ResponseLog, count: int, timeout_s: float, kind: str,
                      since: float, only: set[str] | None = None,
                      exclude: set[str] | frozenset[str] = frozenset(),
                      model_key: re.Pattern[str] | None = None,
                      error_tiles: int | None = None) -> FlowOutcome:
        """Follow only media created by this job: the reused project lists older media too.

        ``error_tiles``: the chat's "Failed" cards before Approve; a new one ends the follow
        (live: a job failed with no status-4 poll aistudio could tie to it).

        The page's own polls are read first. They can stop, or never carry the clip's link (live
        2026-12-22: two finished clips were waited for until the time limit), so every
        ``FOLLOW_ASK_S`` aistudio asks Flow for the job itself (free)."""
        seen: dict[str, FlowMedia] = {}
        credits = None

        def take(media: FlowMedia) -> None:
            if media.media_id in exclude:
                return  # existed before Start (e.g. the clip being edited)
            if model_key and media.model_key and not model_key.search(media.model_key):
                return  # another kind of job, not this one
            if only is not None:
                if media.media_id not in only:
                    return  # Flow named this job's media: nothing else counts
            elif media.media_id not in seen and (
                    media.created is None or media.created < since - CREATED_SLACK_S):
                return  # older media in the project, not this job
            old = seen.get(media.media_id)
            seen[media.media_id] = _merge(old, media) if old else media
            if media.media_id not in self.paid_media:
                self.paid_media.append(media.media_id)
            # Statuses other than done mean "not finished" here: Flow also reports
            # queued (6) before running (2), so only the deadline ends the wait.

        deadline = self._now() + timeout_s
        ask_at = self._now() + FOLLOW_ASK_S
        while self._now() < deadline:
            for method in MEDIA_METHODS:
                response = await log.next(method, timeout_s=self._poll_s)
                if response is None or response.status >= 400:
                    continue
                payload = decode_batch(response.text).get(method)
                if method == "jwpduf" and credits_left(payload) is not None:
                    credits = credits_left(payload)
                for media in media_records(method, payload):
                    take(media)
            if self._now() >= ask_at:
                await self._ask_for_job(seen, count, kind, only, take)
                ask_at = self._now() + FOLLOW_ASK_S
            ready = [m for m in seen.values()
                     if m.status == _DONE and (m.video_url if kind == "video" else m.image_url)]
            failed = [m for m in seen.values() if m.status == _FAILED]
            if len(ready) >= count or (failed and len(ready) + len(failed) >= len(seen)
                                       and len(ready) + len(failed) >= count):
                return FlowOutcome(ready, credits, False, failed)
            if (error_tiles is not None and len(ready) < count
                    and await self._ui.count(ERROR_TILE) > error_tiles):
                shown = [dataclasses.replace(m, status=_FAILED, error=m.error or SHOWED_FAILED)
                         for m in seen.values() if m.status != _DONE]
                return FlowOutcome(ready, credits, False, shown or [_unnamed_failure(
                    self.paid_media[0] if self.paid_media else "this run's job")])
        return FlowOutcome(list(seen.values()), credits, True)

    async def _ask_for_job(self, seen: dict[str, FlowMedia], count: int, kind: str,
                           only: set[str] | None, take: Callable[[FlowMedia], None]) -> None:
        """Read this job's media from Flow without the page's help. The project lists new media
        without links; each one's own record has them. A failed read only skips that read for one
        round: the job is already paid."""
        project = PROJECT_ID.search(self._ui.current_url())
        videos = sum(1 for m in seen.values() if m.seconds or m.video_url)
        if kind == "video" and only is None and videos < count and project:
            contents = await self._read_or_none(self.read_contents(project.group(1)))
            for media in contents.media if contents else []:
                # images have no length and uploads no model (live): neither is this job's clip
                if media.seconds and media.model_key and not media.audio:
                    take(media)
        for media_id in sorted(set(seen) | (only or set())):
            old = seen.get(media_id)
            if old and (old.status == _FAILED or (old.status == _DONE and (
                    old.video_url if kind == "video" else old.image_url))):
                continue
            record = await self._read_or_none(self.media_details(media_id))
            if record is not None:
                take(record)

    @staticmethod
    async def _read_or_none(read: Awaitable[_T]) -> _T | None:
        try:
            return await read
        except WindowClosedError:
            raise
        except BrowserError as exc:
            log_debug("could not ask Flow for the running job: %s", exc.message)
            return None

    async def _checked_one(self, kind, values, name, *, aspect: bool):
        for value in values:
            nth = _group(kind, value if aspect else None)
            # The older tune panel can lack the ratios added to the image aspect menu.
            if (aspect and kind == "image" and value not in ("16:9", "4:3", "1:1", "3:4", "9:16")
                    and not await self._ui.visible(TUNE_ROLE, name(value))):
                continue
            if await self._ui.checked(TUNE_ROLE, name(value), nth=nth):
                return value
        return None

    async def _close_tune(self) -> None:
        await self._ui.goto(self._ui.current_url())  # Escape does not close it; a reload does
        await self._ui.wait_for(PROMPT_EDITOR, timeout_s=PAGE_READY_S)


def _upscaled_bytes(payload: Any) -> bytes | None:
    """``SPrCad`` reply: ``[<record>, "<base64 PNG>"]`` (the last element is the image)."""
    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[-1], str):
        return None
    try:
        return base64.b64decode(payload[-1], validate=True) or None
    except ValueError:
        return None


def _unnamed_failure(media_id: str) -> FlowMedia:
    return FlowMedia(media_id=media_id, project_id=None, prompt=None, model_key=None,
                     status=_FAILED, created=None, seconds=None, size=None, video_url=None,
                     image_url=None, error=SHOWED_FAILED)


def _merge(old: FlowMedia, new: FlowMedia) -> FlowMedia:
    """Later responses fill in what earlier ones lacked (links arrive with as29s); "done" never
    goes back, since a late "running" or "queued" poll can follow the "done" record."""
    merged = {field: getattr(new, field) if getattr(new, field) is not None
              else getattr(old, field) for field in old.__dataclass_fields__}
    if _DONE in (old.status, new.status):  # done is final; codes are not ordered (6 = queued)
        merged["status"] = _DONE
    elif _FAILED in (old.status, new.status):  # so is failed
        merged["status"] = _FAILED
    return FlowMedia(**merged)
