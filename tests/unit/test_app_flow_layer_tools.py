import base64
import contextlib
import struct

import pytest

from aistudio._app.flow_layer_tools import flow_layers, flow_sticker, flow_svg
from aistudio._flow.layer_tools import LAYER_STATE
from aistudio._flow.rows import FlowTool
from aistudio._flow.tool_use import Control
from aistudio.exceptions import BrowserError, ValidationError

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"
EXTRACT_ID = "619edd60-ed09-4302-a567-2acbd7a59006"
MY_EXTRACT = FlowTool("ee11", "Remix of Image Extract", "Layers", "v1", "mine", None, None, [])


def png(width, height):
    return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)
            + b"\x08\x06\x00\x00\x00")


def data_url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


LAYERS = [{"index": "1", "name": "Cat/Face", "src": data_url(png(40, 30))},
          {"index": "0", "name": "Background", "src": data_url(png(80, 60))}]


class FakePage:
    def __init__(self, ui, tools=(MY_EXTRACT,), credits=(100, 100)):
        self.listed, self.credit_reads = list(tools), list(credits)
        self.calls = []

    async def open_project(self, project_id):
        self.calls.append(("open", project_id))

    async def tools(self):
        return self.listed

    async def credits(self):
        return self.credit_reads.pop(0)


class FakeSession:
    def __init__(self, ui, landed=None, states=()):
        self.calls = []
        self.landed = landed
        self.states = list(states)

    async def open(self, url, *, timeout_s=60.0):
        self.calls.append(("open", url))
        return self.landed or url

    async def controls(self):
        return [Control(1, "file", "Upload image", accept="image/*")]

    async def act(self, control, value):
        self.calls.append(("act", control.n, value))
        return value

    async def settle(self, *, timeout_s=30.0, quiet_s=1.2):
        self.calls.append(("settle",))

    async def evaluate(self, js, arg=None):
        assert js == LAYER_STATE
        self.calls.append(("evaluate", arg))
        return self.states.pop(0)


def harness(*, tools=(MY_EXTRACT,), credits=(100, 100), landed=None, states=()):
    made = {}

    @contextlib.asynccontextmanager
    async def browser(profile, *, window):
        made["window"] = window
        yield object()

    def page_factory(ui):
        made["page"] = FakePage(ui, tools=tools, credits=credits)
        return made["page"]

    def session_factory(ui):
        made["session"] = FakeSession(ui, landed=landed, states=states)
        return made["session"]

    async def pause(seconds):
        made.setdefault("paused", []).append(seconds)

    return {"browser": browser, "page_factory": page_factory, "session_factory": session_factory,
            "pause": pause}, made


async def test_layers_are_uploaded_waited_for_and_saved_in_order(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(80, 60))
    out = tmp_path / "layers"
    kw, made = harness(states=[{"ids": ["old"], "layers": []}, {"ids": ["old"], "layers": []},
                               {"ids": ["a", "b"], "layers": LAYERS}])
    got = await flow_layers(logged_in_profile(), image, out, project=PID, **kw)
    session = made["session"]
    assert session.calls[0] == ("open", f"https://flow.google.com/project/{PID}/tool/ee11")
    assert ("act", 1, str(image)) in session.calls
    assert session.calls[-1] == ("evaluate", ["old"])
    assert made["paused"] == [2.0]
    assert [layer["name"] for layer in got["layers"]] == ["Background", "Cat/Face"]
    assert got["layers"][0] == {"name": "Background", "index": 0, "width": 80, "height": 60,
                                "mime": "image/png", "path": str(out / "00-Background.png")}
    assert got["layers"][1]["path"] == str(out / "01-Face.png")
    assert (out / "01-Face.png").read_bytes() == png(40, 30)
    assert got["tool_id"] == "ee11" and got["source"] == str(image)
    assert got["credits_spent"] == 0 and "warning" not in got
    assert got["remix_created"] is False


async def test_layers_warn_when_credits_fall(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(80, 60))
    kw, _ = harness(credits=(100, 96), states=[{"ids": [], "layers": []},
                                               {"ids": ["a", "b"], "layers": LAYERS}])
    got = await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert got["credits_spent"] == 4
    assert "measured at 0 credits" in got["warning"]


async def test_opening_the_template_needs_allow_remix(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    kw, made = harness(tools=())
    with pytest.raises(ValidationError, match="Remix of Image Extract"):
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert "session" not in made or made["session"].calls == []


async def test_allow_remix_reports_the_new_tool(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    kw, made = harness(tools=(), landed=f"https://flow.google.com/project/{PID}/tool/new1",
                       states=[{"ids": [], "layers": []}, {"ids": ["a", "b"], "layers": LAYERS}])
    got = await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID,
                            allow_remix=True, **kw)
    assert made["session"].calls[0] == (
        "open", f"https://flow.google.com/project/{PID}/tool/{EXTRACT_ID}")
    assert got["tool_id"] == "new1" and got["remix_created"] is True


async def test_layers_time_out_with_a_hint(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    kw, _ = harness(states=[{"ids": [], "layers": []}] * 40)
    with pytest.raises(BrowserError, match="waited 30 s") as err:
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID,
                          timeout_s=30.0, **kw)
    assert "--timeout" in (err.value.hint or "")


async def test_an_invalid_layer_is_refused(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    bad = [{"index": "0", "name": "x", "src": "data:image/png;base64,AAAA"}]
    kw, _ = harness(states=[{"ids": [], "layers": []}, {"ids": ["a"], "layers": bad}])
    with pytest.raises(BrowserError, match="invalid layer"):
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert not (tmp_path / "out").exists()


async def test_layers_refuse_a_full_folder_and_a_bad_source_before_chrome(logged_in_profile,
                                                                         tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    full = tmp_path / "full"
    full.mkdir()
    (full / "old.png").write_bytes(b"x")
    kw, made = harness()
    with pytest.raises(ValidationError, match="not empty"):
        await flow_layers(logged_in_profile(), image, full, project=PID, **kw)
    with pytest.raises(ValidationError, match="not a file"):
        await flow_layers(logged_in_profile(), tmp_path / "missing.png", tmp_path / "o",
                          project=PID, **kw)
    assert made == {}


@pytest.mark.parametrize(("subject", "style", "message"), [
    ("a cat", "glitter", "unknown sticker style"),
    ("  ", "none", "subject is empty"),
])
async def test_sticker_checks_its_input_before_chrome(logged_in_profile, tmp_path, subject, style,
                                                      message):
    kw, made = harness()
    with pytest.raises(ValidationError, match=message):
        await flow_sticker(logged_in_profile(), subject, tmp_path / "s.png", style=style,
                           project=PID, **kw)
    assert made == {}


async def test_sticker_refuses_an_existing_file_without_force(logged_in_profile, tmp_path):
    out = tmp_path / "s.png"
    out.write_bytes(b"old")
    kw, made = harness()
    with pytest.raises(ValidationError, match="already exists"):
        await flow_sticker(logged_in_profile(), "a cat", out, project=PID, **kw)
    with pytest.raises(ValidationError, match="is a folder"):
        await flow_sticker(logged_in_profile(), "a cat", tmp_path, project=PID, **kw)
    assert made == {} and out.read_bytes() == b"old"


async def test_svg_checks_its_input_before_chrome(logged_in_profile, tmp_path):
    full = tmp_path / "full"
    full.mkdir()
    (full / "scene.svg").write_text("<svg/>")
    kw, made = harness()
    with pytest.raises(ValidationError, match="prompt is empty"):
        await flow_svg(logged_in_profile(), " ", tmp_path / "o", project=PID, **kw)
    with pytest.raises(ValidationError, match="not empty"):
        await flow_svg(logged_in_profile(), "a poster", full, project=PID, **kw)
    assert made == {}


class SvgSession:
    """SVG Editor after a scene: with or without the fresh start screen."""

    def __init__(self, start_screen):
        self.start_screen, self.calls = start_screen, []

    async def controls(self):
        start = [Control(1, "button", "Create from prompt")] if self.start_screen else []
        return [*start, Control(14, "text", "Create a new image with editable layers..."),
                Control(15, "button", "Create")]

    async def act(self, control, value):
        self.calls.append((control.label, value))
        return value

    async def settle(self, *, timeout_s=30.0, quiet_s=1.2):
        pass

    async def evaluate(self, js, arg=None):
        from aistudio._flow.layer_tools import SERIALIZE_SVG, SVG_STATE
        if js == SVG_STATE:
            return {"sizes": [10, 5000], "changed": [False, True]}
        assert js == SERIALIZE_SVG and arg == 1
        return {"svg": "<svg/>", "images": 3, "texts": 1}


class SvgRun:
    def __init__(self, session):
        self.session = session

    async def open(self, timeout_s):
        pass


@pytest.mark.parametrize("start_screen", [True, False])
async def test_svg_create_works_with_or_without_the_start_screen(start_screen):
    from aistudio._app.flow_layer_tools import _create_svg

    async def pause(_s):
        pass

    session = SvgSession(start_screen)
    scene = await _create_svg(SvgRun(session), "a dragon", 30.0, pause)
    assert scene["texts"] == 1
    labels = [label for label, _ in session.calls]
    assert labels == ([("Create from prompt")] if start_screen else []) + [
        "Create a new image with editable layers...", "Create"]


def test_a_hidden_slicing_preview_does_not_count_as_busy():
    # live: img.fl-slicing-img stays in the DOM, hidden, after every split
    assert "fl-slicing-img" in LAYER_STATE and "getClientRects" in LAYER_STATE
