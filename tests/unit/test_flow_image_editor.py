import pytest

from aistudio._flow.image_editor import (
    APPLY_BUTTON,
    DESCRIBE_BOX_CENTER,
    EXTRACT_DONE_CENTER,
    EXTRACT_OPTION_CENTER,
    HISTORY_TILES,
    READ_SEGMENTS,
    SCROLL_TO_TILE,
    SEGMENT_CENTER,
    SHOWN_VERSION,
    TOOLBAR_BUTTON_CENTER,
    ImageEditor,
    SegmentAction,
    build_actions,
    check_editor_credits,
    match_segment,
    parse_color_spec,
    parse_edit_spec,
    parse_editor_credits,
    parse_name_value,
    validate_hex_color,
)
from aistudio.exceptions import BrowserError, ValidationError
from tests.conftest import FakeUi

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"


def test_match_segment_prefers_exact_then_case_insensitive():
    segments = ["cat", "Cat", "Potted plant", "White wall"]
    assert match_segment(segments, "Cat") == (1, "Cat", None)
    assert match_segment(segments, "cat") == (0, "cat", None)
    assert match_segment(segments, "potted plant") == (2, "Potted plant", None)
    assert match_segment(segments, "  WHITE WALL ") == (3, "White wall", None)


def test_match_segment_warns_and_picks_first_on_duplicate():
    segments = ["Cat", "Wooden door", "Bicycle", "Wooden door"]
    idx, name, warning = match_segment(segments, "wooden door")
    assert (idx, name) == (1, "Wooden door")
    assert warning is not None and "appears 2 times" in warning


def test_match_segment_lists_detected_names_when_not_found():
    with pytest.raises(ValidationError, match="Cat, Bicycle, Potted plant"):
        match_segment(["Cat", "Bicycle", "Potted plant"], "Dog")
    with pytest.raises(ValidationError, match="detected no segments"):
        match_segment([], "Cat")
    with pytest.raises(ValidationError, match="cannot be empty"):
        match_segment(["Cat"], "   ")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Original\nNano Banana 3\nGenerating will use 0 credits", 0),
        ("Generating will use\n12\ncredits", 12),
        ("Generating will use 1 credit", 1),
        ("Generating will use 1,250 credits", 1250),
        ("Nano Banana 3 settings panel", None),
        ("", None),
    ],
)
def test_parse_editor_credits(text, expected):
    assert parse_editor_credits(text) == expected


def test_check_editor_credits_enforces_budget_and_unreadable_cost():
    check_editor_credits(0, None)
    check_editor_credits(0, 0)
    check_editor_credits(0, 5)
    check_editor_credits(5, 5)
    check_editor_credits(5, 10)
    check_editor_credits(None, 5)

    with pytest.raises(ValidationError, match="5 credits"):
        check_editor_credits(5, None)
    with pytest.raises(ValidationError, match="over --max-credits 4"):
        check_editor_credits(5, 4)
    with pytest.raises(ValidationError, match="could not read Flow's credit cost"):
        check_editor_credits(None, None)
    with pytest.raises(ValidationError, match="could not read Flow's credit cost"):
        check_editor_credits(None, 0)
    with pytest.raises(ValidationError, match="0 or more"):
        check_editor_credits(0, -1)


def test_parse_specs_and_validate_hex():
    assert parse_name_value("Cat = fluffy tail", option="--edit", value_label="INSTRUCTION") == (
        "Cat",
        "fluffy tail",
    )
    assert parse_edit_spec("Sign = text says A=B\nnow") == ("Sign", "text says A=B now")
    assert parse_color_spec("Bicycle = #10b981") == ("Bicycle", "#10B981")
    assert validate_hex_color("#abcdef") == "#ABCDEF"

    for bad in ("Cat", "=value", "Cat=", "  =  "):
        with pytest.raises(ValidationError):
            parse_edit_spec(bad)

    for bad_hex in ("10B981", "#10B", "#10B981FF", "#GGGGGG", "red", ""):
        with pytest.raises(ValidationError):
            validate_hex_color(bad_hex)


def test_build_actions_preserves_order_per_group():
    got = build_actions(
        removes=["Cat", " White wall "],
        edits=["Bicycle=vintage rust"],
        colors=["Potted plant=#10b981"],
    )
    assert got == [
        SegmentAction("remove", "Cat"),
        SegmentAction("remove", "White wall"),
        SegmentAction("edit", "Bicycle", "vintage rust"),
        SegmentAction("color", "Potted plant", "#10B981"),
    ]


class _FakeLocator:
    def __init__(self, selector, log, *, fail_focus=False):
        self.selector = selector
        self.log = log
        self.fail_focus = fail_focus

    async def focus(self):
        if self.fail_focus:
            raise RuntimeError("detached")
        self.log.append(("focus", self.selector))


class _FakeKeyboard:
    def __init__(self, log):
        self.log = log

    async def press(self, key):
        self.log.append(("kbd_press", key))

    async def type(self, text):
        self.log.append(("kbd_type", text))


class _FakeRawPage:
    def __init__(self, eval_table, *, fail_focus=False):
        self.eval_table = eval_table
        self.log = []
        self.keyboard = _FakeKeyboard(self.log)
        self.fail_focus = fail_focus

    def locator(self, selector):
        return _FakeLocator(selector, self.log, fail_focus=self.fail_focus)

    async def evaluate(self, js, arg=None):
        handler = self.eval_table[js]
        return handler(arg) if callable(handler) else handler


async def test_image_editor_drives_segments_actions_cost_and_apply():
    raw = _FakeRawPage(
        {
            READ_SEGMENTS: lambda _: ["Cat", "Bicycle"],
            TOOLBAR_BUTTON_CENTER: lambda action: {
                "Remove": [100.0, 200.0],
                "Edit": [120.0, 200.0],
                "Color": [140.0, 200.0],
                "Extract": [160.0, 200.0],
            }[action],
            DESCRIBE_BOX_CENTER: [220.0, 260.0],
            EXTRACT_DONE_CENTER: [300.0, 340.0],
            SEGMENT_CENTER: [50.0, 60.0],
        }
    )
    url = f"https://flow.google.com/project/{PID}/edit/m1"
    ui = FakeUi(url=url, texts={"body": ["Generating will use 0 credits"]})
    ui.raw_page = lambda: raw
    editor = ImageEditor(ui)

    await editor.open(PID, "m1")
    assert await editor.segments(timeout_s=1.0) == ["Cat", "Bicycle"]
    await editor.remove(0, "Cat")
    assert await editor.reselect(timeout_s=1.0) == ["Cat", "Bicycle"]
    await editor.edit(1, "Bicycle", "rusty frame")
    await editor.color(1, "Bicycle", "#10B981")
    assert await editor.read_cost() == 0
    await editor.apply()

    assert ("goto", url) in ui.ops
    assert ("click_at", 100.0, 200.0) in ui.ops
    assert ("click", "button", "Select", 0) in ui.ops
    assert ("click_at", 120.0, 200.0) in ui.ops
    assert ("click_at", 220.0, 260.0) in ui.ops
    assert ("kbd_type", "rusty frame") in raw.log
    assert ("fill", "textbox", "Hex color", "#10B981") in ui.ops
    assert ("press", "textbox", "Hex color", "Enter") in ui.ops
    assert ("click", "button", "Settings trigger", 0) in ui.ops
    assert ("key", "Escape") in ui.ops
    assert ("click", "button", APPLY_BUTTON.pattern, 0) in ui.ops


async def test_image_editor_extract_and_fallback_click():
    ui = FakeUi(url=f"https://flow.google.com/project/{PID}/edit/m1")

    def toolbar(_action):
        return [160.0, 200.0] if ("click_at", 55.0, 65.0) in ui.ops else None

    raw = _FakeRawPage(
        {
            TOOLBAR_BUTTON_CENTER: toolbar,
            SEGMENT_CENTER: [55.0, 65.0],
            EXTRACT_DONE_CENTER: [310.0, 350.0],
            EXTRACT_OPTION_CENTER: lambda wanted: [400.0, 300.0] if wanted == "remove background"
            else [400.0, 340.0],
        },
        fail_focus=True,
    )
    clock = {"t": 0.0}

    def now():
        clock["t"] += 2.0
        return clock["t"]

    ui.raw_page = lambda: raw
    editor = ImageEditor(ui, now=now)

    await editor.extract(0, "Cat", background_only=True)
    assert ("click_at", 55.0, 65.0) in ui.ops
    assert ("click_at", 160.0, 200.0) in ui.ops
    assert ("click_at", 400.0, 300.0) in ui.ops
    assert ("click_at", 400.0, 340.0) not in ui.ops
    assert ui.ops.index(("click_at", 400.0, 300.0)) < ui.ops.index(("click_at", 310.0, 350.0))


async def test_image_editor_extract_presses_the_extract_option_before_done():
    ui = FakeUi(url=f"https://flow.google.com/project/{PID}/edit/m1")
    raw = _FakeRawPage(
        {
            TOOLBAR_BUTTON_CENTER: [160.0, 200.0],
            EXTRACT_DONE_CENTER: [310.0, 350.0],
            EXTRACT_OPTION_CENTER: lambda wanted: [400.0, 340.0] if wanted == "extract" else None,
        },
    )
    ui.raw_page = lambda: raw
    editor = ImageEditor(ui)

    await editor.extract(0, "Cat")
    assert ui.ops.index(("click_at", 400.0, 340.0)) < ui.ops.index(("click_at", 310.0, 350.0))


async def test_image_editor_refuses_wrong_redirect_url():
    ui = FakeUi(url=f"https://flow.google.com/project/{PID}")
    editor = ImageEditor(ui)
    with pytest.raises(BrowserError, match="did not open the image editor"):
        await editor.open(PID, "m1")


async def test_image_editor_opens_the_workflow_and_picks_an_older_version():
    ui = FakeUi(url=f"https://flow.google.com/project/{PID}/edit/wf1")
    tiles = [[10.0, 20.0, "a"], [10.0, 220.0, "b"], [10.0, 420.0, "c"]]
    raw = _FakeRawPage(
        {
            HISTORY_TILES: tiles,
            SCROLL_TO_TILE: 3,
            SHOWN_VERSION: lambda _arg: "b" if ("click_at", 10.0, 220.0) in ui.ops else "c",
        }
    )
    ui.raw_page = lambda: raw
    editor = ImageEditor(ui)

    await editor.open(PID, "m-mid", workflow_id="wf1", version=1, versions=3)
    assert ("click_at", 10.0, 220.0) in ui.ops


async def test_image_editor_newest_version_needs_no_history_click():
    ui = FakeUi(url=f"https://flow.google.com/project/{PID}/edit/wf1")
    ui.raw_page = lambda: _FakeRawPage({})
    editor = ImageEditor(ui)

    await editor.open(PID, "m-new", workflow_id="wf1", version=2, versions=3)
    assert not [op for op in ui.ops if op[0] == "click_at"]


async def test_image_editor_refuses_when_history_count_differs():
    ui = FakeUi(url=f"https://flow.google.com/project/{PID}/edit/wf1")
    ui.raw_page = lambda: _FakeRawPage({HISTORY_TILES: [[1.0, 2.0, "a"]], SCROLL_TO_TILE: 1})
    clock = {"t": 0.0}

    def now():
        clock["t"] += 5.0
        return clock["t"]

    editor = ImageEditor(ui, now=now)
    with pytest.raises(BrowserError, match="history shows 1 versions"):
        await editor.open(PID, "m-old", workflow_id="wf1", version=0, versions=3)
