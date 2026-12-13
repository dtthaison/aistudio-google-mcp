import base64
import contextlib
import struct
import time
from dataclasses import replace

import pytest

from aistudio._app.flow_layer_tools import flow_layers, flow_sticker, flow_svg
from aistudio._flow.layer_tools import LAYER_STATE
from aistudio._flow.rows import FlowMedia, FlowTool, ProjectContents, ToolFile
from aistudio._flow.tool_use import Control
from aistudio.exceptions import BrowserError, ValidationError

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"
EXTRACT_ID = "619edd60-ed09-4302-a567-2acbd7a59006"
MY_EXTRACT = FlowTool("ee11", "Remix of Image Extract", "Layers", "v1", "mine", None, None, [])
EXTRACT_CODE = "Flow.upload({}); Flow.generate.imageLayers({});"


def segment(marker, body):
    return b"\xff" + bytes([marker]) + (len(body) + 2).to_bytes(2, "big") + body


# a JPEG whose EXIF block holds a thumbnail with its own end marker, then one scan
THUMB = b"\xff\xd8" + b"thumb" + b"\xff\xd9"
JPEG = (b"\xff\xd8" + segment(0xE1, b"Exif\x00\x00" + THUMB) + segment(0xDB, b"\x00" * 4)
        + segment(0xDA, b"\x01\x01\x00") + b"\x12\xff\x00\x34\xff\xd0\x56" + b"\xff\xd9")


def png(width, height):
    return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)
            + b"\x08\x06\x00\x00\x00" + b"crc!" + b"\x00\x00\x00\x00IEND\xaeB`\x82")


def data_url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


LAYERS = [{"index": "1", "name": "Cat/Face", "src": data_url(png(40, 30))},
          {"index": "0", "name": "Background", "src": data_url(png(80, 60))}]


class FakePage:
    def __init__(self, ui, tools, credits, code):
        self.listed, self.credit_reads = list(tools), list(credits)
        self.code = code
        self.calls = []

    async def open_project(self, project_id):
        self.calls.append(("open", project_id))

    async def tools(self):
        return self.listed

    async def tool_files(self, tool_id, version_id):
        self.calls.append(("files", tool_id, version_id))
        code = self.code[tool_id] if isinstance(self.code, dict) else self.code
        return [ToolFile("App.tsx", None, code)] if code else []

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

    async def text(self):
        return ""

    async def evaluate(self, js, arg=None):
        assert js == LAYER_STATE
        self.calls.append(("evaluate", arg))
        return self.states.pop(0)


def harness(*, tools=(MY_EXTRACT,), credits=(100, 100), landed=None, states=(), code=EXTRACT_CODE):
    made = {}

    @contextlib.asynccontextmanager
    async def browser(profile, *, window):
        made["window"] = window
        yield object()

    def page_factory(ui):
        made["page"] = FakePage(ui, tools, credits, code)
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
    assert ("files", "ee11", "v1") in made["page"].calls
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


@pytest.mark.parametrize(("tools", "code"), [
    ([replace(MY_EXTRACT, name="Image Extract")], "Flow.generate.video({})"),
    ([MY_EXTRACT], EXTRACT_CODE + " Flow.generate.video({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " Flow ['generate'].video({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " Flow .generate.video({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " const g = Flow.generate; g.video({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " const g = Flow.generate; g?.music?.({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " const g = Flow.generate; g['video']({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " const {video} = Flow.generate; video({});"),
    ([MY_EXTRACT], EXTRACT_CODE + " Flow.camera.capture();"),
    ([MY_EXTRACT], "Flow.upload({});"),
    ([MY_EXTRACT], ""),
    ([replace(MY_EXTRACT, version_id=None)], EXTRACT_CODE),
    ([MY_EXTRACT, replace(MY_EXTRACT, id="ee22")], EXTRACT_CODE),
])
async def test_unverified_or_ambiguous_tools_never_open(logged_in_profile, tmp_path, tools, code):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    kw, made = harness(tools=tools, code=code)
    with pytest.raises(ValidationError) as err:
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert "--allow-remix" in err.value.hint and "flow tool use" in err.value.hint
    assert "session" not in made


async def test_allow_remix_cannot_run_an_edited_redirect(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    kw, made = harness(code=EXTRACT_CODE + "Flow.generate.video({});",
                       landed=f"https://flow.google.com/project/{PID}/tool/ee11")
    with pytest.raises(ValidationError, match="unverified remix"):
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID,
                          allow_remix=True, **kw)
    assert made["session"].calls == [
        ("open", f"https://flow.google.com/project/{PID}/tool/{EXTRACT_ID}")]


@pytest.mark.parametrize("edited", [True, False])
async def test_full_source_comparison_requires_permission(logged_in_profile, tmp_path, edited):
    original = replace(MY_EXTRACT, id=EXTRACT_ID, name="Image Extract", kind="template")
    source = EXTRACT_CODE + "Flow.media.saveLayeredSvg({});"  # outside Image Extract's set
    code = {EXTRACT_ID: source, MY_EXTRACT.id: source + ("edited();" if edited else "")}
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    kw, made = harness(tools=[original, MY_EXTRACT], code=code,
                       landed=f"https://flow.google.com/project/{PID}/tool/ee11",
                       states=[{"ids": []}, {"layers": LAYERS}])
    profile = logged_in_profile()
    with pytest.raises(ValidationError, match="expected Flow calls"):
        await flow_layers(profile, image, tmp_path / "out", project=PID, **kw)
    assert ("files", EXTRACT_ID, "v1") not in made["page"].calls
    run = flow_layers(profile, image, tmp_path / "out", project=PID, allow_remix=True, **kw)
    if edited:
        with pytest.raises(ValidationError, match="unverified remix"):
            await run
    else:
        result = await run
        assert result["remix_created"] is False and result["tool_id"] == MY_EXTRACT.id
    assert ("files", EXTRACT_ID, "v1") in made["page"].calls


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
    kw, _ = harness(states=[{"ids": [], "layers": []}] * 40, credits=(100, 96))
    with pytest.raises(BrowserError, match="waited 30 s") as err:
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID,
                          timeout_s=30.0, **kw)
    assert "--timeout" in (err.value.hint or "")
    assert "credits fell by 4" in err.value.hint and err.value.credits_spent == 4


async def test_an_invalid_layer_is_refused(logged_in_profile, tmp_path):
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    bad = [{"index": "0", "name": "x", "src": "data:image/png;base64,AAAA"}]
    kw, _ = harness(states=[{"ids": [], "layers": []}, {"ids": ["a"], "layers": bad}],
                    credits=(100, 96))
    with pytest.raises(BrowserError, match="invalid layer") as err:
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert "credits fell by 4" in err.value.hint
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


@pytest.mark.parametrize("data", [b"# README", b"", b"GIF89a", b"RIFF1234WAVE",
                                  b"\x89PNGjunk", b"\xff\xd8x"])
async def test_layers_reject_non_images_before_chrome(logged_in_profile, tmp_path, data):
    image = tmp_path / "fake.png"
    image.write_bytes(data)
    kw, made = harness()
    with pytest.raises(ValidationError, match="PNG, JPEG or WebP"):
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert not made


@pytest.mark.parametrize("data", [png(8, 8), JPEG,
                                  b"RIFF\x0e\x00\x00\x00WEBPVP8 \x02\x00\x00\x00ab"])
async def test_layers_accept_image_signatures_without_extensions(logged_in_profile, tmp_path, data):
    image = tmp_path / "input"
    image.write_bytes(data)
    kw, made = harness(states=[{"ids": []}, {"layers": LAYERS}])
    await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert ("act", 1, str(image)) in made["session"].calls


@pytest.mark.parametrize("data", [png(8, 8)[:-6], JPEG[:-2],
                                  b"RIFF\x00\x00\x00\x00WEBPVP8 \x00\x10\x00\x00ab"])
async def test_layers_refuse_a_cut_off_image(logged_in_profile, tmp_path, data):
    image = tmp_path / "input.png"
    image.write_bytes(data)
    kw, made = harness()
    with pytest.raises(ValidationError, match="cut off"):
        await flow_layers(logged_in_profile(), image, tmp_path / "out", project=PID, **kw)
    assert not made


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


class SvgSession(FakeSession):
    """SVG Editor after a scene: with or without the fresh start screen."""

    def __init__(self, start_screen, *, layered=False, landed=None):
        super().__init__(None, landed=landed)
        self.start_screen, self.layered, self.restoring = start_screen, layered, 0

    async def controls(self):
        start = [Control(1, "button", "Create from prompt")] if self.start_screen else []
        return [*start, Control(14, "text", "Create a new image with editable layers..."),
                Control(15, "button", "Create"), Control(16, "button", "Save to gallery")]

    async def act(self, control, value):
        self.calls.append((control.label, value))
        return value

    async def settle(self, *, timeout_s=30.0, quiet_s=1.2):
        pass

    async def evaluate(self, js, arg=None):
        from aistudio._flow.layer_tools import SERIALIZE_SVG, SVG_SETTLED, SVG_STATE
        if js == SVG_SETTLED:
            # the editor first restores its last scene, then the scene stays put
            self.calls.append(("settled?", None))
            restoring = sum(1 for label, _ in self.calls if label == "settled?") <= self.restoring
            return {"busy": restoring, "shape": "3" if restoring else "3,120"}
        if js == SVG_STATE:
            # an icon, a larger restored scene, and the new scene
            return {"sizes": [0, 9000, 5000], "changed": [False, False, True]}
        assert js == SERIALIZE_SVG and arg == 2  # the new scene, not the larger old one
        return {"xml": "<svg/>", "images": 3, "texts": 1, "layered": self.layered}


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
    labels = [label for label, _ in session.calls if label != "settled?"]
    assert labels == ([("Create from prompt")] if start_screen else []) + [
        "Create a new image with editable layers...", "Create"]


async def test_svg_types_the_prompt_only_after_the_last_scene_is_restored():
    from aistudio._app.flow_layer_tools import _create_svg

    async def pause(_s):
        pass

    session = SvgSession(False)
    session.restoring = 3
    await _create_svg(SvgRun(session), "a dragon", 30.0, pause)
    labels = [label for label, _ in session.calls]
    # 3 busy looks, then the same scene twice in a row, before the prompt is typed
    assert labels[:6] == ["settled?"] * 6
    assert labels[6:] == ["Create a new image with editable layers...", "Create"]


def test_a_hidden_slicing_preview_does_not_count_as_busy():
    # live: img.fl-slicing-img stays in the DOM, hidden, after every split
    assert "fl-slicing-img" in LAYER_STATE and "getClientRects" in LAYER_STATE


class StickerSession(FakeSession):
    async def controls(self):
        return [Control(1, "text", "Prompt"), Control(2, "button", "No style"),
                Control(3, "button", "Die-cut vinyl"), Control(4, "button", "Generate"),
                Control(5, "button", "Export")]


def gallery_image(media_id, **changes):
    image = FlowMedia(media_id, PID, None, None, 3, int(time.time()) + 1, None, None,
                      None, f"https://example.org/{media_id}")
    return replace(image, **changes)


class GalleryPage(FakePage):
    def __init__(self, snapshots, credits):
        super().__init__(None, (), credits, "")
        self.snapshots = list(snapshots)

    async def read_contents(self, project):
        assert project == PID
        items = self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]
        return ProjectContents({}, items)

    async def media_details(self, media_id):
        return gallery_image(media_id)


def gallery_harness(snapshots, *, svg=False, layered=False, credits=(100, 100)):
    kw, made = harness()
    page = GalleryPage(snapshots, credits)
    landed = f"https://flow.google.com/project/{PID}/tool/new1"
    session = (SvgSession(False, layered=layered, landed=landed) if svg
               else StickerSession(None, landed=landed))
    made.update(page=page, session=session, downloads=[])

    async def download(url):
        made["downloads"].append(url)
        return png(1024, 1024)

    kw.update(page_factory=lambda ui: page, session_factory=lambda ui: session,
              downloader=download)
    return kw, made


async def test_sticker_ignores_old_jobs_and_non_images(logged_in_profile, tmp_path):
    old = gallery_image("known")
    unrelated = [gallery_image("late", created=int(time.time()) - 10),
                 gallery_image("no-time", created=None), gallery_image("video", seconds=8),
                 gallery_image("voice", audio=True), gallery_image("running", status=2),
                 gallery_image("failed", status=4), old]
    kw, made = gallery_harness([[old], unrelated, [*unrelated, gallery_image("sticker")]])
    out = tmp_path / "s.png"
    result = await flow_sticker(logged_in_profile(), "cat", out, project=PID, allow_remix=True,
                                **kw)
    assert result["remix_created"] is True and result["media_id"] == "sticker"
    assert made["downloads"] == ["https://example.org/sticker"]
    assert out.read_bytes() == png(1024, 1024)


@pytest.mark.parametrize("svg", [False, True])
async def test_ambiguous_gallery_lists_ids_without_downloading(logged_in_profile, tmp_path, svg):
    first, second = gallery_image("other"), gallery_image("export")
    kw, made = gallery_harness([[], [first], [first, second]], svg=svg, layered=True)
    command = flow_svg if svg else flow_sticker
    out = tmp_path / ("poster" if svg else "s.png")
    with pytest.raises(BrowserError, match="ambiguous") as err:
        await command(logged_in_profile(), "cat", out, project=PID, allow_remix=True, **kw)
    assert "other" in str(err.value) and "export" in str(err.value)
    assert not made["downloads"]
    if not svg:
        assert not out.exists()


@pytest.mark.parametrize("layered", [False, True])
async def test_svg_waits_for_the_right_gallery_count(logged_in_profile, tmp_path, layered):
    count = 1 if layered else 4
    images = [gallery_image(f"m{n}") for n in range(count)]
    # the rest of a flat save is listed as running (status 2) until it is done
    running = [gallery_image(m.media_id, status=2) for m in images[count // 2:]]
    kw, made = gallery_harness([[]] + [images[:count // 2] + running] * 8 + [images], svg=True,
                               layered=layered)
    got = await flow_svg(logged_in_profile(), "poster", tmp_path / "out", project=PID,
                         allow_remix=True, timeout_s=60, **kw)
    assert got["remix_created"] is True
    # layered: exactly one; flat: no count is known, so the set must stop growing first
    assert got["gallery_expected"] == (1 if layered else None)
    assert got["gallery_received"] == count
    assert [item["media_id"] for item in got["saved"]] == [m.media_id for m in images]
    assert sum(made["paused"]) > 15  # waited past the half-saved snapshots


async def test_an_empty_gallery_times_out_and_keeps_the_svg(logged_in_profile, tmp_path):
    kw, made = gallery_harness([[], []], svg=True, credits=(100, 96))
    out = tmp_path / "out"
    with pytest.raises(BrowserError, match="received 0") as err:
        await flow_svg(logged_in_profile(), "poster", out, project=PID, allow_remix=True,
                       timeout_s=31, **kw)
    # 4 s while the editor shows its restored scene twice, then the 31 s gallery wait
    assert sum(made["paused"]) == 35 and not made["downloads"]
    assert (out / "scene.svg").read_text() == "<svg/>"
    assert "scene.svg" in err.value.hint and "credits fell by 4" in err.value.hint


async def test_sticker_prompt_retries_when_the_box_is_replaced():
    from aistudio._app.flow_layer_tools import _set_prompt

    class Session:
        def __init__(self):
            self.tries = 0

        async def controls(self):
            return [Control(20, "text", "Describe your sticker")]

        async def act(self, control, value):
            self.tries += 1
            if self.tries == 1:
                raise ValidationError("could not set control 19: Error: control is gone")
            return value

        async def settle(self, *, timeout_s=30.0, quiet_s=1.2):
            pass

    async def pause(_s):
        pass

    session = Session()
    await _set_prompt(session, [Control(19, "text", "Describe your sticker")], "panda", 1.0, pause)
    assert session.tries == 2


async def test_sticker_prompt_retries_while_the_box_is_absent():
    from aistudio._app.flow_layer_tools import _set_prompt

    class Session:
        def __init__(self):
            self.lists, self.set = 0, None

        async def controls(self):
            self.lists += 1
            return [] if self.lists == 1 else [Control(21, "text", "Describe your sticker")]

        async def act(self, control, value):
            if control.n == 19:
                raise ValidationError("could not set control 19: Error: control is gone")
            self.set = value
            return value

        async def settle(self, *, timeout_s=30.0, quiet_s=1.2):
            pass

    async def pause(_s):
        pass

    session = Session()
    await _set_prompt(session, [Control(19, "text", "Describe your sticker")], "panda", 1.0, pause)
    assert session.set == "panda"


async def test_svg_waits_while_a_gallery_image_is_still_running(logged_in_profile, tmp_path):
    done, running = gallery_image("a"), gallery_image("b", status=2)
    finished = gallery_image("b")
    kw, made = gallery_harness([[]] + [[done, running]] * 10 + [[done, finished]], svg=True)
    got = await flow_svg(logged_in_profile(), "poster", tmp_path / "out", project=PID,
                         allow_remix=True, timeout_s=120, **kw)
    assert got["gallery_received"] == 2


def test_sticker_prompt_never_picks_the_style_box():
    from aistudio._app.flow_layer_tools import _sticker_prompt
    controls = [Control(5, "text", "Style or change"), Control(14, "text", "Prompt")]
    assert _sticker_prompt(controls).n == 14
    assert _sticker_prompt([Control(5, "text", "Style or change"),
                            Control(9, "text", "Describe it")]).n == 9


async def test_svg_failure_suggests_a_new_project(logged_in_profile, tmp_path, monkeypatch):
    import aistudio._app.flow_layer_tools as tools

    async def crashed(*_a, **_k):
        raise BrowserError("could not read the tool's screen", hint="check the tool in Flow")

    monkeypatch.setattr(tools, "_create_svg", crashed)
    kw, _made = gallery_harness([[]], svg=True)
    with pytest.raises(BrowserError) as err:
        await flow_svg(logged_in_profile(), "poster", tmp_path / "out", project=PID,
                       allow_remix=True, timeout_s=30, **kw)
    assert err.value.hint.startswith("check the tool in Flow. ")
    assert "flow project create" in err.value.hint


async def test_a_failed_run_records_zero_credits(logged_in_profile, tmp_path, monkeypatch):
    import aistudio._app.flow_layer_tools as tools

    async def crashed(run, _prompt, timeout_s, _pause):
        await run.open(timeout_s)
        raise BrowserError("could not read the tool's screen")

    monkeypatch.setattr(tools, "_create_svg", crashed)
    kw, _made = gallery_harness([[]], svg=True, credits=(100, 100))
    with pytest.raises(BrowserError) as err:
        await flow_svg(logged_in_profile(), "poster", tmp_path / "out", project=PID,
                       allow_remix=True, timeout_s=30, **kw)
    assert err.value.credits_spent == 0


async def test_ctrl_c_still_reports_fallen_credits(logged_in_profile, tmp_path, monkeypatch,
                                                   capsys):
    import aistudio._app.flow_layer_tools as tools

    async def interrupted(run, _prompt, timeout_s, _pause):
        await run.open(timeout_s)
        raise KeyboardInterrupt

    monkeypatch.setattr(tools, "_create_svg", interrupted)
    kw, _made = gallery_harness([[]], svg=True, credits=(100, 96))
    with pytest.raises(KeyboardInterrupt):
        await flow_svg(logged_in_profile(), "poster", tmp_path / "out", project=PID,
                       allow_remix=True, timeout_s=30, **kw)
    assert "credits fell by 4" in capsys.readouterr().err


def test_jpeg_end_is_found_by_walking_segments():
    from aistudio._app.flow_layer_tools import _jpeg_complete
    assert _jpeg_complete(JPEG)
    assert _jpeg_complete(JPEG + b"\x00" * 200 + b"motion photo video")  # data after the image
    cut_after_thumbnail = JPEG[:JPEG.index(THUMB) + len(THUMB) + 2]
    assert not _jpeg_complete(cut_after_thumbnail)  # the thumbnail's end marker is not enough
    assert not _jpeg_complete(JPEG[:-2])
    progressive = (JPEG[:-2] + segment(0xC4, b"\x00" * 3) + segment(0xDA, b"\x01") + b"\x07"
                   + b"\xff\xd9")
    assert _jpeg_complete(progressive)


def test_png_and_webp_are_checked_chunk_by_chunk():
    from aistudio._app.flow_layer_tools import _png_complete, _webp_complete
    assert _png_complete(png(8, 8) + b"\x00" * 50)  # padding after IEND is fine
    assert not _png_complete(png(8, 8)[:-6])
    assert _webp_complete(b"RIFF\x0e\x00\x00\x00WEBPVP8 \x02\x00\x00\x00ab")
    assert not _webp_complete(b"RIFF\x00\x00\x00\x00WEBPVP8 \x00\x10\x00\x00ab")
    assert not _webp_complete(b"RIFF\x04\x00\x00\x00WEBP")
    vp8x = b"VP8X\x0a\x00\x00\x00" + b"\x00" * 10
    assert not _webp_complete(b"RIFF\x40\x00\x00\x00WEBP" + vp8x)  # header only, cut off
    assert not _webp_complete(b"RIFF\x00\x00\x00\x00WEBP" + vp8x)  # no image chunk at all
    assert not _webp_complete(b"RIFF\x0c\x00\x00\x00WEBPVP8 \x00\x00\x00\x00")  # empty chunk
    # a header-only file whose declared size ends before trailing image bytes
    assert not _webp_complete(b"RIFF\x16\x00\x00\x00WEBP" + vp8x + b"VP8 \x02\x00\x00\x00ab")
