"""Use cases for ``aistudio gemini`` driven against ``FakeUi`` and injected page factories."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from aistudio._app.gemini import gemini_chat, gemini_chats, gemini_get, gemini_models
from aistudio._app.spend import SPENDING_COMMANDS
from aistudio._browser.ui import _GEMINI_RPC_JS, PlaywrightUi
from aistudio._gemini.page import (
    ACCOUNT_LINK,
    CLICK_PICKER_ITEM_JS,
    FIRST_RUN_DIALOG,
    FIRST_RUN_WARNING,
    OPEN_PICKER_JS,
    PROMPT_BOX,
    READ_PICKER_BUTTON_JS,
    READ_PICKER_ITEMS_JS,
    READ_RESPONSES_JS,
)
from aistudio._gemini.wire import RPC_CHATS, RPC_MODELS, RPC_TURNS
from aistudio.exceptions import AuthError, ValidationError, WaitTimeoutError
from aistudio.paths import Profile
from tests.conftest import FakeUi
from tests.unit.test_gemini_wire import batch_reply, chats_payload, models_payload, turn_entry

CHAT_HEX = "cc31a325c61f6967"
CHAT_ID = f"c_{CHAT_HEX}"
CHAT_URL = f"https://gemini.google.com/app/{CHAT_HEX}"

PICKER_ITEMS = [
    {"modeId": "8c46e95b1a07cecc", "checked": False, "text": "Auto Adapts to your needs"},
    {"modeId": "205e9c61b2f311aa", "checked": True, "text": "Everyday help 4 Hydrogen"},
    {"modeId": "9f31d0a81c44bb02", "checked": False, "text": "Deeper analysis 4 Neon"},
    {
        "modeId": "upsell_MODE_CATEGORY_ULTRA",
        "checked": False,
        "text": "Code & complex work 4 Carbon",
    },
]


def fake_profile(tmp_path: Path) -> Profile:
    return Profile(name="work", root=tmp_path / "work")


def make_browser(ui: FakeUi, seen_windows: list[str] | None = None):
    @contextlib.asynccontextmanager
    async def browser(_profile: Profile, *, window: str = "minimized"):
        if seen_windows is not None:
            seen_windows.append(window)
        yield ui

    return browser


def script_chat_ui(
    *,
    initial_url: str = "https://gemini.google.com/app",
    after_send_url: str | None = CHAT_URL,
    current_model: str = "4 Hydrogen",
    picker_items: list[dict[str, Any]] | None = None,
    response_snapshots: list[dict[str, Any]] | None = None,
    turns_reply: tuple[int, str] | None = None,
    first_run: bool = False,
    signed_in: bool = True,
) -> FakeUi:
    items = list(PICKER_ITEMS if picker_items is None else picker_items)
    snapshots = list(
        response_snapshots
        if response_snapshots is not None
        else [
            {"count": 0, "text": "", "hasCopy": False},
            {"count": 1, "text": "PONG", "hasCopy": False},
            {"count": 1, "text": "PONG 42", "hasCopy": True},
            {"count": 1, "text": "PONG 42", "hasCopy": True},
        ]
    )
    state = {"model": current_model}
    default_turns = (
        200,
        batch_reply(
            RPC_TURNS,
            [
                [
                    turn_entry(
                        CHAT_ID,
                        "r_6db76744a924d5dc",
                        "rc_ab9ddadb49755323",
                        "Reply with exactly: PONG 42",
                        "**PONG 42**",
                    )
                ],
                None,
                None,
                [],
            ],
        ),
    )

    def on_evaluate(script: str, arg: Any = None) -> Any:
        if script == READ_PICKER_BUTTON_JS:
            return {
                "ariaLabel": f"Open mode picker, currently {state['model']}",
                "text": state["model"],
            }
        if script == OPEN_PICKER_JS:
            return True
        if script == READ_PICKER_ITEMS_JS:
            return items
        if script == CLICK_PICKER_ITEM_JS:
            for item in items:
                if item["modeId"] == arg:
                    if "Neon" in item["text"]:
                        state["model"] = "4 Neon"
                    elif "Auto" in item["text"]:
                        state["model"] = "Auto"
                    elif "Hydrogen" in item["text"]:
                        state["model"] = "4 Hydrogen"
                    return True
            return False
        if script == READ_RESPONSES_JS:
            if after_send_url and any(op[0] == "press" and op[2] == "Enter" for op in ui.ops):
                ui.url = after_send_url
            return snapshots.pop(0) if len(snapshots) > 1 else snapshots[0]
        raise AssertionError(f"unexpected evaluate script: {script}")

    visible = {("link", ACCOUNT_LINK.pattern): [True]} if signed_in else {}
    ui = FakeUi(
        url=initial_url,
        visible=visible,
        gemini_responses={RPC_TURNS: [turns_reply or default_turns]},
        on_evaluate=on_evaluate,
    )
    if first_run:
        ui.counts = {FIRST_RUN_DIALOG: 1}
    return ui


async def test_chat_sends_waits_for_stable_copy_and_reads_hnvqhb(tmp_path: Path):
    ui = script_chat_ui()
    windows: list[str] = []
    started: list[int] = []
    result = await gemini_chat(
        fake_profile(tmp_path),
        "Reply with exactly: PONG 42",
        browser=make_browser(ui, windows),
        on_start=lambda: started.append(1),
    )
    assert started == [1]
    assert windows == ["minimized"]
    assert result == {
        "chat_id": CHAT_ID,
        "url": CHAT_URL,
        "model": "gemini-4-hydrogen",  # the stored turn's model wins over the picker's name
        "prompt": "Reply with exactly: PONG 42",
        "text": "**PONG 42**",
        "warnings": [],
    }
    assert ("goto", "https://gemini.google.com/app") in ui.ops
    assert ("type", PROMPT_BOX, "Reply with exactly: PONG 42") in ui.ops
    assert ("press", PROMPT_BOX, "Enter") in ui.ops
    rpc_calls = [op for op in ui.ops if op[0] == "gemini_rpc"]
    assert rpc_calls == [
        ("gemini_rpc", RPC_TURNS, json.dumps([CHAT_ID, 10, None, 1, [0], [4], None, 1]))
    ]


async def test_chat_selects_requested_model_via_dom_evaluate(tmp_path: Path):
    ui = script_chat_ui()
    result = await gemini_chat(
        fake_profile(tmp_path),
        "Hello",
        model="neon",
        visible=True,
        browser=make_browser(ui),
    )
    assert result["model"] == "4 Neon"
    assert ("evaluate", OPEN_PICKER_JS, None) in ui.ops
    assert ("evaluate", CLICK_PICKER_ITEM_JS, "9f31d0a81c44bb02") in ui.ops


async def test_upsell_model_refusal_sends_nothing(tmp_path: Path):
    ui = script_chat_ui()
    with pytest.raises(ValidationError, match="4 Carbon needs a higher Gemini plan"):
        await gemini_chat(
            fake_profile(tmp_path),
            "Do not send this",
            model="carbon",
            browser=make_browser(ui),
        )
    assert not any(op[0] in ("type", "press", "gemini_rpc") for op in ui.ops)
    assert not any(
        op[0] == "evaluate" and op[1] == CLICK_PICKER_ITEM_JS for op in ui.ops
    )


async def test_first_run_dialog_adds_warning_and_never_accepts_terms(tmp_path: Path):
    ui = script_chat_ui(first_run=True)
    result = await gemini_chat(
        fake_profile(tmp_path),
        "Reply with exactly: PONG 42",
        model="neon",
        browser=make_browser(ui),
    )
    assert result["warnings"] == [FIRST_RUN_WARNING]
    # Must never press "Get started" or click the ToS dialog
    assert not any(op[0] in ("click", "click_selector", "activate") for op in ui.ops)


async def test_chat_falls_back_to_dom_text_with_warning_when_hnvqhb_fails(tmp_path: Path):
    ui = script_chat_ui(turns_reply=(500, "internal error"))
    result = await gemini_chat(
        fake_profile(tmp_path),
        "Ping",
        browser=make_browser(ui),
    )
    assert result["text"] == "PONG 42"
    assert len(result["warnings"]) == 1
    assert "hNvQHb" in result["warnings"][0]


async def test_chat_timeout_raises_wait_timeout_error_naming_chat_url(tmp_path: Path):
    ui = script_chat_ui(
        response_snapshots=[
            {"count": 0, "text": "", "hasCopy": False},
            {"count": 1, "text": "Still streaming...", "hasCopy": False},
        ]
    )
    with pytest.raises(WaitTimeoutError) as err:
        await gemini_chat(
            fake_profile(tmp_path),
            "Long question",
            timeout_s=3.0,
            browser=make_browser(ui),
        )
    assert err.value.code == "TIMEOUT"
    assert CHAT_URL in (err.value.hint or "")


async def test_continue_chat_by_id_opens_existing_conversation_url(tmp_path: Path):
    ui = script_chat_ui(
        initial_url=CHAT_URL,
        after_send_url=CHAT_URL,
        response_snapshots=[
            {"count": 0, "text": "", "hasCopy": False},  # prompt box shows before history
            {"count": 1, "text": "Old answer", "hasCopy": True},
            {"count": 1, "text": "Old answer", "hasCopy": True},  # history steady
            {"count": 1, "text": "Old answer", "hasCopy": True},  # after send, not yet answered
            {"count": 2, "text": "New answer", "hasCopy": True},
            {"count": 2, "text": "New answer", "hasCopy": True},
        ],
    )
    result = await gemini_chat(
        fake_profile(tmp_path),
        "Follow up",
        chat=CHAT_HEX,
        browser=make_browser(ui),
    )
    assert ("goto", CHAT_URL) in ui.ops
    assert result["chat_id"] == CHAT_ID
    assert result["url"] == CHAT_URL


async def test_signed_out_page_raises_auth_error(tmp_path: Path):
    ui = script_chat_ui(signed_in=False)
    with pytest.raises(AuthError):
        await gemini_models(fake_profile(tmp_path), browser=make_browser(ui))


async def test_models_chats_and_get_use_cases_and_page_factory(tmp_path: Path):
    models_ui = FakeUi(
        url="https://gemini.google.com/app",
        visible={("link", ACCOUNT_LINK.pattern): [True]},
        gemini_responses={RPC_MODELS: [(200, batch_reply(RPC_MODELS, models_payload()))]},
    )
    models_res = await gemini_models(fake_profile(tmp_path), browser=make_browser(models_ui))
    assert models_res["count"] == 4
    assert [m["name"] for m in models_res["models"][:3]] == ["Auto", "4 Hydrogen", "4 Neon"]

    chats_ui = FakeUi(
        url="https://gemini.google.com/app",
        visible={("link", ACCOUNT_LINK.pattern): [True]},
        gemini_responses={RPC_CHATS: [(200, batch_reply(RPC_CHATS, chats_payload()))]},
    )
    chats_res = await gemini_chats(
        fake_profile(tmp_path),
        search="ping",
        browser=make_browser(chats_ui),
    )
    assert chats_res == {
        "chats": [
            {
                "id": CHAT_ID,
                "title": "Ping Pong Test",
                "updated": 1797304017,
                "url": CHAT_URL,
            }
        ],
        "count": 1,
    }
    assert ("gemini_rpc", RPC_CHATS, json.dumps([50, None, [0, None, 1]])) in chats_ui.ops

    class FakePage:
        def __init__(self, _ui: Any) -> None:
            self.opened = False

        async def open(self, chat_id: str | None = None) -> None:
            self.opened = chat_id is None

        async def fetch_turns(self, cid: str):
            from aistudio._gemini.wire import GeminiTurn

            assert cid == CHAT_ID
            return [GeminiTurn("Q1", "A1", "gemini-4-hydrogen", 1797304017)]

    get_res = await gemini_get(
        fake_profile(tmp_path),
        CHAT_URL,
        browser=make_browser(FakeUi()),
        page_factory=FakePage,
    )
    assert get_res == {
        "id": CHAT_ID,
        "url": CHAT_URL,
        "turns": [
            {
                "prompt": "Q1",
                "text": "A1",
                "model": "gemini-4-hydrogen",
                "created": 1797304017,
            }
        ],
    }

    assert not any(cmd.startswith("gemini") for cmd in SPENDING_COMMANDS)


async def test_playwright_ui_gemini_rpc_passes_bard_batchexecute_js():
    calls: list[tuple[str, Any]] = []

    class EvalPage:
        async def evaluate(self, script: str, arg: Any = None) -> Any:
            calls.append((script, arg))
            return [200, ")]}'\n\n"]

    ui = PlaywrightUi(EvalPage())
    status, body = await ui.gemini_rpc("otAQ7b", "[]")
    assert (status, body) == (200, ")]}'\n\n")
    assert calls == [(_GEMINI_RPC_JS, ["otAQ7b", "[]"])]
    assert "/_/BardChatUi/data/batchexecute" in _GEMINI_RPC_JS
    assert "'X-Same-Domain': '1'" in _GEMINI_RPC_JS
    for key in ("SNlM0e", "cfb2h", "FdrFJe", "innerHTML", "_reqid"):
        assert key in _GEMINI_RPC_JS


def test_clean_answer_drops_tool_traces():
    from aistudio._gemini.wire import clean_answer

    raw = (
        "\n\n```python?code_reference&code_event_index=1\nprint(17 * 23)\n```\n\n"
        "```text?code_stdout&code_event_index=1\n391\n\n```\n\n391"
    )
    assert clean_answer(raw) == "391"
    assert clean_answer("```python\nprint(1)\n```\nok") == "```python\nprint(1)\n```\nok"


async def test_chat_reads_back_until_the_new_turn_is_stored(tmp_path: Path):
    from aistudio._gemini.wire import GeminiTurn

    old = GeminiTurn("What is 17 * 23?", "391", "gemini-4-neon", 1)
    new = GeminiTurn("Now add 9 to that.", "400", "gemini-4-neon", 2)

    class SlowStorePage:
        def __init__(self, _ui: Any) -> None:
            self.reads = 0
            self.paused: list[float] = []

        async def open(self, chat_id: str | None = None) -> None:
            pass

        async def has_first_run_notice(self) -> bool:
            return False

        async def current_model(self) -> str | None:
            return "Neon"

        async def send_and_wait(self, prompt: str, **_: Any) -> tuple[str, str]:
            return CHAT_ID, "400"

        async def fetch_turns(self, cid: str) -> list[GeminiTurn]:
            self.reads += 1
            return [old] if self.reads < 3 else [old, new]

        async def pause(self, seconds: float) -> None:
            self.paused.append(seconds)

    result = await gemini_chat(
        fake_profile(tmp_path),
        "Now add 9 to that.",
        chat=CHAT_ID,
        browser=make_browser(FakeUi()),
        page_factory=SlowStorePage,
    )
    assert result["text"] == "400"
    assert result["model"] == "gemini-4-neon"
    assert result["warnings"] == []


class _StorePage:
    """A page whose hNvQHb reads come from ``reads`` in order (the last one repeats)."""

    reads_by_call: list[list[Any]] = []

    def __init__(self, _ui: Any) -> None:
        self.calls = 0

    async def open(self, chat_id: str | None = None) -> None:
        pass

    async def has_first_run_notice(self) -> bool:
        return False

    async def current_model(self) -> str | None:
        return "Neon"

    async def send_and_wait(self, prompt: str, **_: Any) -> tuple[str, str]:
        return CHAT_ID, "dom text"

    async def fetch_turns(self, cid: str) -> list[Any]:
        reads = type(self).reads_by_call
        out = reads[min(self.calls, len(reads) - 1)]
        self.calls += 1
        return out

    async def pause(self, seconds: float) -> None:
        pass


async def test_repeated_prompt_does_not_read_back_the_turn_stored_before_sending(tmp_path: Path):
    from aistudio._gemini.wire import GeminiTurn

    old = GeminiTurn("continue", "part 1", "gemini-4-neon", 1)
    new = GeminiTurn("continue", "part 2", "gemini-4-neon", 2)

    class Page(_StorePage):
        reads_by_call = [[old], [old], [old, new]]  # before send, lagging, stored

    result = await gemini_chat(
        fake_profile(tmp_path), "continue", chat=CHAT_ID,
        browser=make_browser(FakeUi()), page_factory=Page,
    )
    assert result["text"] == "part 2"
    assert result["warnings"] == []


async def test_read_back_retries_while_a_new_chat_has_no_stored_turn(tmp_path: Path):
    from aistudio._gemini.wire import GeminiTurn

    class Page(_StorePage):
        reads_by_call = [[], [], [GeminiTurn("hello", "Hi!", "gemini-4-hydrogen", 1)]]

    result = await gemini_chat(
        fake_profile(tmp_path), "hello",
        browser=make_browser(FakeUi()), page_factory=Page,
    )
    assert result["text"] == "Hi!"
    assert result["model"] == "gemini-4-hydrogen"
    assert result["warnings"] == []


async def test_read_back_matches_a_crlf_prompt(tmp_path: Path):
    from aistudio._gemini.wire import GeminiTurn

    class Page(_StorePage):
        reads_by_call = [[GeminiTurn("line one\nline two", "OK", "gemini-4-neon", 1)]]

    result = await gemini_chat(
        fake_profile(tmp_path), "line one\r\nline two\r\n",
        browser=make_browser(FakeUi()), page_factory=Page,
    )
    assert result["text"] == "OK"
    assert result["warnings"] == []
