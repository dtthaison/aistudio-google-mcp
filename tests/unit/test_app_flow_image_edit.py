import contextlib
import struct
import time
from pathlib import Path

import pytest

from aistudio._app.flow_image_edit import _version_of, flow_image_edit
from aistudio._flow.rows import FlowMedia, ProjectContents
from aistudio.exceptions import BrowserError, ServerError, ValidationError

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def png_bytes(width: int = 64, height: int = 64) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x06\x00\x00\x00crc!\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def make_media(
    media_id: str,
    *,
    status: int | None = 3,
    created: int | None = None,
    seconds: int | None = None,
    audio: bool = False,
    image_url: str | None = None,
    workflow_id: str | None = None,
) -> FlowMedia:
    stamp = int(time.time()) + 5 if created is None else created
    return FlowMedia(
        media_id=media_id,
        project_id=PID,
        prompt=None,
        model_key="GEM_PIX_2",
        status=status,
        created=stamp,
        seconds=seconds,
        size=None,
        video_url=None,
        image_url=image_url,
        workflow_id=workflow_id,
        audio=audio,
    )


class FakePage:
    def __init__(self, snapshots, *, credits=(1050, 1050), details=None):
        self.snapshots = [list(s) for s in snapshots]
        self.credits_queue = list(credits)
        self.details = dict(details or {})
        self.calls = []

    async def open_project(self, project_id):
        self.calls.append(("open_project", project_id))

    async def credits(self):
        self.calls.append(("credits",))
        if not self.credits_queue:
            return None
        return self.credits_queue.pop(0) if len(self.credits_queue) > 1 else self.credits_queue[0]

    async def read_contents(self, project_id):
        self.calls.append(("read_contents", project_id))
        items = self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]
        return ProjectContents(titles={}, media=items)

    async def media_details(self, media_id):
        self.calls.append(("media_details", media_id))
        return self.details.get(media_id)


class FakeEditor:
    def __init__(self, segments=("Cat", "Bicycle", "Potted plant"), *, cost=0):
        self.detected = list(segments)
        self.cost = cost
        self.calls = []

    async def open(self, project_id, media_id, **where):
        self.calls.append(("open", project_id, media_id, *sorted(where.items())))

    async def segments(self, *, timeout_s=45.0):
        self.calls.append(("segments",))
        return list(self.detected)

    async def reselect(self, *, timeout_s=15.0):
        self.calls.append(("reselect",))
        return list(self.detected)

    async def remove(self, index, name):
        self.calls.append(("remove", index, name))

    async def edit(self, index, name, instruction):
        self.calls.append(("edit", index, name, instruction))

    async def color(self, index, name, hex_color):
        self.calls.append(("color", index, name, hex_color))

    async def extract(self, index, name, *, background_only=False):
        self.calls.append(("extract", index, name, background_only))

    async def read_cost(self):
        self.calls.append(("read_cost",))
        return self.cost

    async def apply(self):
        self.calls.append(("apply",))


def make_harness(
    *,
    snapshots=(),
    segments=("Cat", "Bicycle", "Potted plant"),
    cost=0,
    credits=(1050, 1050),
    details=None,
    payload=None,
):
    state = {"downloads": [], "paused": []}
    data = png_bytes() if payload is None else payload

    @contextlib.asynccontextmanager
    async def browser(profile, *, window):
        state["window"] = window
        yield object()

    def page_factory(_ui):
        state["page"] = FakePage(snapshots or [[]], credits=credits, details=details)
        return state["page"]

    def editor_factory(_ui):
        state["editor"] = FakeEditor(segments=segments, cost=cost)
        return state["editor"]

    async def downloader(url):
        state["downloads"].append(url)
        return data

    async def pause(seconds):
        state["paused"].append(seconds)

    kwargs = {
        "browser": browser,
        "page_factory": page_factory,
        "editor_factory": editor_factory,
        "downloader": downloader,
        "pause": pause,
    }
    return kwargs, state


async def test_list_returns_segments_without_reading_credits(logged_in_profile):
    kw, state = make_harness(
        snapshots=[[make_media("m-src", created=int(time.time()) - 100)]],
        segments=["Cat", "Bicycle", "Wooden door", "Wooden door"],
    )
    got = await flow_image_edit(
        logged_in_profile(),
        "m-src",
        project=PID,
        list_segments=True,
        **kw,
    )
    assert got == {
        "media_id": "m-src",
        "project": PID,
        "segments": ["Cat", "Bicycle", "Wooden door", "Wooden door"],
        "count": 4,
    }
    assert state["page"].calls == [("open_project", PID), ("read_contents", PID)]
    assert state["editor"].calls == [("open", PID, "m-src"), ("segments",)]
    assert state["downloads"] == []


async def test_remove_edit_and_color_combine_into_one_apply(
    logged_in_profile, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    src = make_media("m-src", created=int(time.time()) - 100)
    stale = make_media("m-stale", created=int(time.time()) - 60)
    running = make_media("m-new", status=2)
    ready_listed = make_media("m-new", status=3, image_url=None)
    ready_full = make_media("m-new", status=3, image_url="https://example.org/m-new.png")

    kw, state = make_harness(
        snapshots=[[src], [src, stale, running], [src, stale, ready_listed]],
        segments=["Cat", "Bicycle", "Wooden door", "Wooden door"],
        details={"m-new": ready_full},
        credits=(1050, 1050),
    )
    got = await flow_image_edit(
        logged_in_profile(),
        "m-src",
        project=PID,
        removes=["wooden door"],
        edits=["bicycle=rusty vintage frame"],
        colors=["Cat=#10b981"],
        **kw,
    )

    assert state["editor"].calls == [
        ("open", PID, "m-src"),
        ("segments",),
        ("remove", 2, "Wooden door"),
        ("reselect",),
        ("edit", 1, "Bicycle", "rusty vintage frame"),
        ("reselect",),
        ("color", 0, "Cat", "#10B981"),
        ("read_cost",),
        ("apply",),
    ]
    assert got["status"] == "done"
    assert got["media_id"] == "m-new"
    assert got["source_media_id"] == "m-src"
    assert got["path"] == "m-new.png"
    assert got["credits_spent"] == 0
    assert got["credits_left"] == 1050
    assert got["project"] == PID
    assert any("appears 2 times" in w for w in got["warnings"])
    assert (tmp_path / "m-new.png").read_bytes() == png_bytes()
    assert state["downloads"] == ["https://example.org/m-new.png"]


async def test_jpeg_default_extension_and_explicit_out(logged_in_profile, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src = make_media("m-src", created=int(time.time()) - 100)
    ready = make_media("m-jpg", status=3, image_url="https://example.org/m-jpg")
    kw, _ = make_harness(snapshots=[[src], [src, ready]], payload=JPEG_BYTES)
    got = await flow_image_edit(
        logged_in_profile(), "m-src", project=PID, removes=["Cat"], **kw
    )
    assert got["path"] == "m-jpg.jpg"
    assert (tmp_path / "m-jpg.jpg").read_bytes() == JPEG_BYTES

    explicit = tmp_path / "custom.jpg"
    kw2, _ = make_harness(snapshots=[[src], [src, ready]], payload=JPEG_BYTES)
    got2 = await flow_image_edit(
        logged_in_profile(), "m-src", project=PID, removes=["Cat"], out=explicit, **kw2
    )
    assert got2["path"] == str(explicit)
    assert explicit.read_bytes() == JPEG_BYTES


@pytest.mark.parametrize("background_only", [False, True])
async def test_extract_runs_without_apply(logged_in_profile, tmp_path, background_only):
    src = make_media("m-src", created=int(time.time()) - 100)
    cutout = make_media("m-cut", status=3, image_url="https://example.org/m-cut.png")
    out = tmp_path / "cutout.png"
    kw, state = make_harness(snapshots=[[src], [src, cutout]])
    got = await flow_image_edit(
        logged_in_profile(),
        "m-src",
        project=PID,
        extract="Potted plant",
        background_only=background_only,
        out=out,
        **kw,
    )
    assert state["editor"].calls == [
        ("open", PID, "m-src"),
        ("segments",),
        ("extract", 2, "Potted plant", background_only),
    ]
    assert ("apply",) not in state["editor"].calls
    assert got["media_id"] == "m-cut"
    assert got["path"] == str(out)
    assert out.read_bytes() == png_bytes()


async def test_name_not_found_raises_before_any_segment_action(logged_in_profile):
    src = make_media("m-src", created=int(time.time()) - 100)
    kw, state = make_harness(
        snapshots=[[src]],
        segments=["Cat", "Bicycle", "White wall"],
    )
    with pytest.raises(ValidationError, match="Cat, Bicycle, White wall"):
        await flow_image_edit(
            logged_in_profile(),
            "m-src",
            project=PID,
            removes=["Cat", "Unicorn"],
            **kw,
        )
    assert state["editor"].calls == [("open", PID, "m-src"), ("segments",)]
    assert state["downloads"] == []


async def test_credit_refusal_and_approval(logged_in_profile, tmp_path):
    src = make_media("m-src", created=int(time.time()) - 100)
    ready = make_media("m-paid", status=3, image_url="https://example.org/m-paid.png")

    for cost, budget in ((10, None), (10, 5), (None, None)):
        kw, state = make_harness(snapshots=[[src], [src, ready]], cost=cost)
        with pytest.raises(ValidationError):
            await flow_image_edit(
                logged_in_profile(),
                "m-src",
                project=PID,
                removes=["Cat"],
                max_credits=budget,
                out=tmp_path / "nope.png",
                **kw,
            )
        assert ("apply",) not in state["editor"].calls
        assert not (tmp_path / "nope.png").exists()

    out = tmp_path / "paid.png"
    kw_ok, state_ok = make_harness(
        snapshots=[[src], [src, ready]],
        cost=10,
        credits=(100, 90),
    )
    got = await flow_image_edit(
        logged_in_profile(),
        "m-src",
        project=PID,
        removes=["Cat"],
        max_credits=10,
        out=out,
        **kw_ok,
    )
    assert ("apply",) in state_ok["editor"].calls
    assert got["credits_spent"] == 10
    assert got["credits_left"] == 90
    assert out.exists()


async def test_timeout_raises_browser_error_with_hint_and_tracks_credits(logged_in_profile):
    src = make_media("m-src", created=int(time.time()) - 100)
    running = make_media("m-slow", status=2)
    kw, state = make_harness(
        snapshots=[[src], [src, running]],
        credits=(100, 96),
    )
    with pytest.raises(BrowserError, match="waited 7 s") as err:
        await flow_image_edit(
            logged_in_profile(),
            "m-src",
            project=PID,
            removes=["Cat"],
            timeout_s=7.0,
            **kw,
        )
    assert err.value.hint is not None
    assert "--timeout" in err.value.hint and PID in err.value.hint
    assert err.value.credits_spent == 4
    assert sum(state["paused"]) == 7.0
    assert state["downloads"] == []


def test_version_of_places_a_media_in_its_workflow_oldest_first():
    rows = [
        make_media("new", created=300, workflow_id="wf"),
        make_media("old", created=100, workflow_id="wf"),
        make_media("mid", created=200, workflow_id="wf"),
        make_media("other", created=150, workflow_id="wf2"),
        make_media("loose", created=50),
    ]
    assert _version_of(rows, "mid") == {"workflow_id": "wf", "version": 1, "versions": 3}
    assert _version_of(rows, "new") == {"workflow_id": "wf", "version": 2, "versions": 3}
    assert _version_of(rows, "loose") == {}
    assert _version_of(rows, "missing") == {}


async def test_refuses_a_media_id_that_is_not_in_the_project(logged_in_profile):
    kw, state = make_harness(snapshots=[[make_media("other", created=int(time.time()) - 100)]])
    with pytest.raises(ValidationError, match="no media m-gone in Flow project"):
        await flow_image_edit(logged_in_profile(), "m-gone", project=PID, removes=["Cat"], **kw)
    assert ("apply",) not in state["editor"].calls


async def test_a_failed_edit_stops_at_once(logged_in_profile, tmp_path):
    src = make_media("m-src", created=int(time.time()) - 100)
    bad = make_media("m-bad", status=4)
    kw, state = make_harness(snapshots=[[src], [src, bad]])
    with pytest.raises(ServerError, match="Flow failed the edited image m-bad"):
        await flow_image_edit(logged_in_profile(), "m-src", project=PID, removes=["Cat"],
                              out=tmp_path / "x.jpg", **kw)
    assert len(state["paused"]) <= 1


async def test_out_may_be_an_existing_folder(logged_in_profile, tmp_path):
    src = make_media("m-src", created=int(time.time()) - 100)
    ready = make_media("m-new", image_url="https://flow-content.google/image/m-new")
    kw, _ = make_harness(snapshots=[[src], [src, ready]], payload=JPEG_BYTES)
    got = await flow_image_edit(logged_in_profile(), "m-src", project=PID, removes=["Cat"],
                                out=tmp_path, **kw)
    assert Path(got["path"]).parent == tmp_path
