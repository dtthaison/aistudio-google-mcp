"""Use the Nano Banana 3 Flow templates for layers, stickers and editable SVGs."""

from __future__ import annotations

import asyncio
import contextlib
import re
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, TypeVar
from urllib.parse import urlsplit
from uuid import UUID

from aistudio._app.flow import (
    _check_output,
    _credits_before,
    _listed_media,
    _media_kind,
    _open,
    _original_media,
    _project_id,
    _save_all,
)
from aistudio._app.flow_tools import _act_control, _credit_report, _flow_calls, _wait
from aistudio._browser.ui import open_browser
from aistudio._flow.download import download_signed
from aistudio._flow.layer_tools import (
    IMAGE_SUFFIX,
    LAYER_STATE,
    SERIALIZE_SVG,
    SVG_SETTLED,
    SVG_STATE,
    decode_image_url,
    image_size,
    largest_svg,
)
from aistudio._flow.page import PROJECT_URL, TOOL_URL, FlowPage
from aistudio._flow.rows import FlowMedia, FlowTool
from aistudio._flow.tool_use import Control, Step, ToolSession, free_path, resolve, safe_name
from aistudio._media.save import check_folder, write_file
from aistudio.exceptions import AIStudioError, BrowserError, ServerError, ValidationError
from aistudio.paths import Profile

_IMAGE_EXTRACT = ("619edd60-ed09-4302-a567-2acbd7a59006", "Image Extract")
_SVG_EDITOR = ("73537abf-077c-4a0f-a2bc-780034e741db", "SVG Editor")
_STICKER_MAKER = ("cd387165-4ec4-463b-a1e9-4ba87a1fc7f9", "Sticker Maker")
# Flow calls in Google's templates (exported live 2026-12-13): a remix is reused only when its
# calls stay inside its template's set and include the template's own generator.
_SHARED_CALLS = {"Flow.collections", "Flow.collections.getOrCreate", "Flow.download",
                 "Flow.generate", "Flow.generate.image", "Flow.generate.imageLayers", "Flow.media",
                 "Flow.media.getBase", "Flow.media.getUrl", "Flow.media.registerDropTarget",
                 "Flow.media.select", "Flow.save", "Flow.storage", "Flow.storage.getItem",
                 "Flow.storage.keys", "Flow.storage.removeItem", "Flow.storage.setItem",
                 "Flow.upload"}
_TEMPLATE_CALLS = {
    "Image Extract": _SHARED_CALLS,
    "Sticker Maker": _SHARED_CALLS | {"Flow.media.selectMultiple"},
    "SVG Editor": _SHARED_CALLS | {"Flow.camera.stream", "Flow.generate.svgLayers",
                                   "Flow.media.onOpen", "Flow.media.saveLayeredSvg"},
}
_TEMPLATE_CORE = {
    "Image Extract": "Flow.generate.imageLayers",
    "Sticker Maker": "Flow.generate.image",
    "SVG Editor": "Flow.generate.svgLayers",
}
_CLOCK_SKEW_S = 5
_QUIET_POLLS = 5  # 10 s with no new or running image (flat saves arrive one by one)
_SVG_PROJECT_HINT = ("the SVG Editor reloads every scene saved in this project before it starts; "
                     "if the tab ran out of memory, use a new project: "
                     "`aistudio flow project create <title>`, then pass --project <id>")
_HIDDEN_CALL = re.compile(r"\bFlow\s*\[|\bFlow\s+\.|"
                          r"\b(?:video|music|audio|speech)\s*(?:\?\.)?\s*\(|"
                          r"\[\s*['\"`](?:video|music|audio|speech)['\"`]\s*\]")
# block comments, and line comments not inside a URL (`https://`)
_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\\])//[^\n]*", re.S)
_REMIX_HINT = ("pass --allow-remix to open Google's template, or use flow tool use "
               "with a specific id")
STICKER_STYLES = {
    "none": "No style",
    "die-cut": "Die-cut vinyl",
    "risograph": "Risograph",
    "woven-patch": "Woven patch",
    "polymer-clay": "Polymer clay",
    "emblem": "Emblem",
}
_POLL_S = 2.0
_SETTLE_S = 8.0
T = TypeVar("T")


async def _matches_template(page: Any, tool: FlowTool, name: str, *,
                            template_id: str | None = None) -> bool:
    # FlowTool has no remix-of id. Its version identifies saved code, not its origin.
    # Reading Google's version would itself create a remix. Without --allow-remix, only
    # accept the exact known API set and reject indirect accesses _flow_calls can't see.
    if not tool.version_id:
        return False
    files = await page.tool_files(tool.id, tool.version_id)
    calls = set(_flow_calls(files))
    if not calls or any(call.startswith("Flow.generate.video") for call in calls):
        return False
    # `Flow ['generate']`, `Flow .generate`, or a paid generator reached through an alias
    # (`g.video()`, `g['video']`, `const {video} = Flow.generate; video()`) would hide a call
    # from _flow_calls. Google's templates alias Flow.generate too, so refuse any call of a
    # paid generator's name in the code (comments removed: Sticker Maker's say "a video (...)");
    # none of these shapes is in the three templates (checked 2026-12-13).
    if (_TEMPLATE_CORE[name] in calls and calls <= _TEMPLATE_CALLS[name]
            and not any(_HIDDEN_CALL.search(_COMMENT.sub(" ", file.text)) for file in files)):
        return True
    # With permission, a redirect to an older copy may expose additional SDK calls.
    # Trust those only if every source file matches the actual first-party template.
    if template_id is None:
        return False
    original = next((t for t in await page.tools()
                     if t.id == template_id and t.kind == "template"), None)
    if not original or not original.version_id:
        return False
    source = await page.tool_files(original.id, original.version_id)
    return sorted((f.path, f.text) for f in source) == sorted((f.path, f.text) for f in files)


@dataclass
class _TemplateRun:
    page: Any
    session: Any
    project: str
    tool_id: str
    name: str
    owned: dict[str, FlowTool]
    before: int | None = None
    after: int | None = None
    started: bool = False
    remix_created: bool | None = None
    opened_at: int = 0  # epoch seconds when the tool opened: its jobs are created after this

    async def open(self, timeout_s: float) -> None:
        self.before = await _credits_before(self.page)
        self.started = True
        self.opened_at = int(time.time())
        url = TOOL_URL.format(project=self.project, tool=self.tool_id)
        landed = await self.session.open(url, timeout_s=min(timeout_s, 60.0))
        actual_id = urlsplit(landed).path.rstrip("/").partition("/tool/")[2]
        if self.tool_id in self.owned:
            if actual_id != self.tool_id:
                raise BrowserError(f"Flow opened a different tool for {self.name}",
                                   hint=_REMIX_HINT)
            self.remix_created = False
        elif actual_id and actual_id != self.tool_id:
            # Opening the official template can redirect back to an existing edited remix.
            existing = self.owned.get(actual_id)
            if existing and not await _matches_template(self.page, existing, self.name,
                                                         template_id=self.tool_id):
                raise ValidationError(f"Flow redirected to an unverified remix {actual_id}",
                                      hint="inspect its code with flow tool get or use "
                                           "flow tool use with a specific id")
            self.tool_id = actual_id
            self.remix_created = existing is None

    def report(self) -> dict[str, Any]:
        result: dict[str, Any] = _credit_report(self.before, self.after)
        if self.remix_created is not None:
            result["remix_created"] = self.remix_created
        spent = result["credits_spent"]
        if spent is not None and spent > 0:
            result["warning"] = (f"Flow credits fell by {spent} during {self.name}; "
                                 "this tool was measured at 0 credits")
        return result

    @asynccontextmanager
    async def track_credits(self) -> AsyncIterator[None]:
        try:
            yield
        except Exception as exc:
            if not self.started:
                raise
            self.after = await _credits_before(self.page)
            report = self.report()
            notes = []
            if self.remix_created:
                notes.append(f"this run added \"Remix of {self.name}\" ({self.tool_id}) "
                             "to your Flow tools")
            if "warning" in report:
                notes.append(report["warning"])
            if isinstance(exc, AIStudioError):
                exc.credits_spent = report["credits_spent"]
                if notes:
                    exc.hint = ". ".join([exc.hint, *notes] if exc.hint else notes)
                raise
            # an unexpected error too: wrap it so the spend log gets the measured credits
            error = ServerError(f"{type(exc).__name__}: {exc}",
                                hint=". ".join(notes) if notes else None)
            error.credits_spent = report["credits_spent"]
            raise error from exc
        except BaseException:
            # Ctrl-C or a cancelled task: still look at the credits once, briefly, and say
            # so if they fell, since the spend log never sees this run
            if self.started:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    self.after = await asyncio.wait_for(_credits_before(self.page), 10)
                    spent = self.report()["credits_spent"]
                    if spent:
                        print(f"aistudio: Flow credits fell by {spent} during the interrupted "
                              f"{self.name} run", file=sys.stderr)
            raise
        else:
            if self.started:
                self.after = await _credits_before(self.page)


@asynccontextmanager
async def _template_run(profile: Profile, template: tuple[str, str], *, project: str | None,
                        allow_remix: bool, visible: bool, browser: Callable[..., Any],
                        page_factory: Callable[[Any], Any],
                        session_factory: Callable[[Any], Any]) -> AsyncIterator[_TemplateRun]:
    template_id, name = template
    requested_project = _project_id(project) if project else None
    async with browser(profile, window="visible" if visible else "headless") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, requested_project)
        owned = {tool.id: tool for tool in await page.tools() if tool.kind == "mine"}
        names = {name.casefold(), f"remix of {name}".casefold()}
        matches = [tool for tool in owned.values() if tool.name.casefold() in names]
        if len(matches) == 1 and await _matches_template(page, matches[0], name):
            tool_id = matches[0].id
        elif allow_remix:
            tool_id = template_id
        elif matches:
            reason = (f"several of your tools match {name!r}" if len(matches) > 1 else
                      f"tool {matches[0].id} does not match the expected Flow calls for {name}")
            raise ValidationError(reason, hint=_REMIX_HINT)
        else:
            raise ValidationError(f"opening {name!r} would add \"Remix of {name}\" to your tools",
                                  hint="pass --allow-remix to accept that copy")
        run = _TemplateRun(page, session_factory(ui), project_id, tool_id, name, owned)
        async with run.track_credits():
            yield run


def _output_folder(out: Path, *, force: bool) -> None:
    if out.exists() or out.is_symlink():
        if not out.is_dir():
            raise ValidationError(f"{out} is not a folder")
        check_folder(out)
        if not force and any(out.iterdir()):
            raise ValidationError(f"{out} is not empty",
                                  hint="choose an empty folder or pass --force")
    else:
        check_folder(next(parent for parent in out.absolute().parents if parent.exists()))


async def _wait_for_result(probe: Callable[[], Awaitable[T | None]], what: str | Callable[[], str],
                           timeout_s: float,
                           pause: Callable[[float], Awaitable[Any]]) -> T:
    async def poll() -> T | None:
        remaining = timeout_s
        while True:
            result = await probe()
            if result is not None or remaining <= 0:
                return result
            interval = min(remaining, _POLL_S)
            await pause(interval)
            remaining -= interval

    try:
        result = await asyncio.wait_for(poll(), timeout_s)
    except asyncio.TimeoutError:
        result = None
    if result is None:
        if callable(what):
            what = what()
        raise BrowserError(f"waited {timeout_s:g} s for {what}",
                           hint="raise --timeout if the tool is still working")
    return result


def _media_id(source: Path) -> str:
    value = str(source)
    try:
        media_id = str(UUID(value))
    except ValueError:
        media_id = ""
    if media_id != value.lower() or source.exists():
        raise ValidationError(f"{source} is not a file",
                              hint="pass a local image or a Flow image media id (UUID)")
    return media_id


def _png_complete(data: bytes) -> bool:
    """True when the PNG's chunks all fit and reach IEND (bytes after it are allowed)."""
    pos = 8
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        pos += 12 + length
        if pos > len(data):
            return False
        if kind == b"IEND":
            return True
    return False


def _webp_complete(data: bytes) -> bool:
    """True when the file is as long as its RIFF size says (when set), every chunk inside that
    size fits, and one of them holds image data (VP8, VP8L, or a frame past its header)."""
    declared = int.from_bytes(data[4:8], "little")
    if declared and len(data) < 8 + declared:
        return False
    limit = 8 + declared if declared else len(data)
    pos, image = 12, False
    while pos + 8 <= limit:
        kind = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        pos += 8 + size + (size & 1)
        if pos > limit + (size & 1):  # the pad byte after an odd chunk may be missing
            return False
        image = image or (kind in (b"VP8 ", b"VP8L") and size > 0) or (
            kind == b"ANMF" and size > 16)
    return image and pos >= limit


def _jpeg_complete(data: bytes) -> bool:
    """True when the main JPEG image reaches its end marker.

    Walks the segments by their lengths, so an EXIF thumbnail's own end marker does not count
    and data appended after the image (Motion Photos) does not matter."""
    pos = 2  # after Start Of Image
    while pos + 1 < len(data):
        if data[pos] != 0xFF:
            return False
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker == 0xD9:
            return True
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:  # markers without a length
            pos += 2
            continue
        if pos + 4 > len(data):
            return False
        end = pos + 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
        if end > len(data):
            return False
        pos = end
        if marker != 0xDA:
            continue
        # entropy-coded data after Start Of Scan: skip stuffed bytes and restart markers
        while True:
            pos = data.find(b"\xff", pos)
            if pos < 0 or pos + 1 >= len(data):
                return False
            following = data[pos + 1]
            if following == 0x00 or 0xD0 <= following <= 0xD7 or following == 0xFF:
                pos += 1
                continue
            break  # a real marker: EOI, or the tables before the next progressive scan
    return False


def _check_layer_input(source: Path) -> None:
    try:
        with source.open("rb") as stream:
            header = stream.read(12)
            if header.startswith(b"\x89PNG\r\n\x1a\n"):
                check = _png_complete
            elif header.startswith(b"\xff\xd8\xff"):
                check = _jpeg_complete
            elif header[:4] == b"RIFF" and header[8:12] == b"WEBP":
                check = _webp_complete
            else:
                raise ValidationError(f"{source} is not a PNG, JPEG or WebP image")
            data = header + stream.read()  # only an image's bytes are read whole
    except OSError as exc:
        raise ValidationError(f"cannot read {source}: {exc}") from exc
    if not check(data):
        raise ValidationError(f"{source} looks cut off (the image does not end where it should)",
                              hint="save or download the image again")


async def _download_input(run: _TemplateRun, media_id: str, folder: Path,
                          downloader: Callable[[str], Any]) -> Path:
    listed = await _listed_media(run.page, run.project, media_id)
    if _media_kind(listed) != "image":
        raise ValidationError(f"Flow media {media_id} is not an image")
    found = await _original_media(run.page, listed, "image")
    files, _ = await _save_all("image", [found], out=folder, overwrite=False, downloader=downloader,
                               stamp=datetime.now(), project_url=PROJECT_URL.format(id=run.project))
    return Path(files[0]["path"])


async def _split(run: _TemplateRun, image: Path, timeout_s: float,
                 pause: Callable[[float], Awaitable[Any]]) -> list[dict[str, Any]]:
    await run.open(timeout_s)
    session = run.session
    controls = await session.controls()
    upload = next((control for control in controls if control.kind == "file"), None)
    if upload is None:
        raise BrowserError("Image Extract has no file input", hint="check the tool in Flow")
    previous = await session.evaluate(LAYER_STATE)
    await session.act(upload, str(image))

    async def layers() -> list[dict[str, Any]] | None:
        state = await session.evaluate(LAYER_STATE, previous["ids"])
        return state["layers"] or None

    return await _wait_for_result(layers, "Image Extract to split the image", timeout_s, pause)


def _write_layers(layers: list[dict[str, Any]], out: Path, force: bool) -> list[dict[str, Any]]:
    parsed = []
    indexes = set()
    for layer in layers:
        try:
            index = int(layer["index"])
            if index < 0 or index in indexes:
                raise ValueError(f"invalid layer index {index}")
            mime, data = decode_image_url(layer["src"])
            width, height = image_size(data, mime)
        except (KeyError, TypeError, ValueError) as exc:
            raise BrowserError(f"Image Extract returned an invalid layer: {exc}",
                               hint="check the layer thumbnails in Flow") from exc
        indexes.add(index)
        name = layer.get("name") or f"Layer {index}"
        filename = f"{index:02d}-{safe_name(name)}.{IMAGE_SUFFIX[mime]}"
        parsed.append(({"name": name, "index": index, "width": width, "height": height,
                        "mime": mime}, filename, data))

    out.mkdir(parents=True, exist_ok=True)
    saved = []
    for info, filename, data in sorted(parsed, key=lambda item: item[0]["index"]):
        path = write_file(free_path(out, filename, force=force), data, overwrite=force)
        saved.append({**info, "path": str(path)})
    return saved


async def flow_layers(profile: Profile, image: str | Path, out: Path, *,
                      project: str | None = None, allow_remix: bool = False, force: bool = False,
                      visible: bool = False, timeout_s: float = 300.0,
                      browser: Callable[..., Any] = open_browser,
                      page_factory: Callable[[Any], Any] = FlowPage,
                      session_factory: Callable[[Any], Any] = ToolSession,
                      downloader: Callable[[str], Any] = download_signed,
                      pause: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> dict[str, Any]:
    """Upload an image into Image Extract and save the resulting depth layers."""
    source, out = Path(image).expanduser(), out.expanduser()
    media_id = None if source.is_file() else _media_id(source)
    _output_folder(out, force=force)
    if media_id is None:
        _check_layer_input(source)
    async with _template_run(profile, _IMAGE_EXTRACT, project=project, allow_remix=allow_remix,
                             visible=visible, browser=browser, page_factory=page_factory,
                             session_factory=session_factory) as run:
        if media_id is None:
            layers = await _split(run, source, timeout_s, pause)
        else:
            with TemporaryDirectory(prefix="aistudio-layers-") as temp:
                image_path = await _download_input(run, media_id, Path(temp), downloader)
                _check_layer_input(image_path)
                layers = await _split(run, image_path, timeout_s, pause)
        saved = _write_layers(layers, out, force)
    return {"tool_id": run.tool_id, "project": run.project, "source": media_id or str(source),
            "layers": saved, **run.report()}


async def _press(session: Any, label: str, timeout_s: float) -> None:
    control = resolve(await session.controls(), label)
    await _act_control(session, control, None, min(_SETTLE_S, timeout_s))


async def _save_gallery(run: _TemplateRun, button: str, out: Path, timeout_s: float,
                        downloader: Callable[[str], Any], pause: Callable[[float], Awaitable[Any]],
                        *, expected: int | None = 1) -> list[dict[str, Any]]:
    await _wait(run.session, Step(button, None, wait="control"), timeout_s, pause,
                timeout_option="--timeout")
    known = {media.media_id for media in (await run.page.read_contents(run.project)).media}
    control = resolve(await run.session.controls(), button)
    # Flow stamps a saved image with its generation job's time (live: before the save press),
    # in whole seconds on its own clock: count from when the tool opened, less a little skew
    started = (run.opened_at or int(time.time())) - _CLOCK_SKEW_S
    await _act_control(run.session, control, None, min(_SETTLE_S, timeout_s))

    # A late project listing can include earlier jobs. Require a complete set of fresh
    # images on two polls, and never choose between competing ids, even across snapshots.
    seen: set[str] = set()
    quiet = {"polls": 0}

    def progress() -> str:
        wanted = "" if expected is None else f"expected {expected}, "
        return f"{run.name} gallery images ({wanted}received {len(seen)})"

    async def images() -> list[FlowMedia] | None:
        contents = await run.page.read_contents(run.project)
        recent = [m for m in contents.media
                  if m.media_id not in known and m.created is not None and m.created >= started
                  and _media_kind(m) == "image"]
        fresh = {m.media_id: m for m in recent if m.status in (None, 3)}
        pending = any(m.status == 2 for m in recent)
        stable = seen == fresh.keys()
        seen.update(fresh)
        if expected is not None and len(seen) > expected:
            raise BrowserError(f"ambiguous {progress()}: {', '.join(sorted(seen))}",
                               hint="check the project's gallery in Flow before retrying")
        quiet["polls"] = quiet["polls"] + 1 if stable and fresh and not pending else 0
        if expected is None:
            # how many a save makes depends on the Flow build (one layered SVG, or flat
            # PNGs per layer): take the set once it has stopped growing for a few polls
            if quiet["polls"] < _QUIET_POLLS:
                return None
        elif not stable or len(fresh) != expected:
            return None
        found = []
        for media_id, listed in fresh.items():
            item = await run.page.media_details(media_id) or listed
            if _media_kind(item) != "image" or not item.image_url:
                return None
            found.append(item)
        return found

    media = await _wait_for_result(images, progress, timeout_s, pause)
    files, _ = await _save_all("image", media, out=out, overwrite=False, downloader=downloader,
                               stamp=datetime.now(), project_url=PROJECT_URL.format(id=run.project))
    return files


def _sticker_prompt(controls: list[Control]) -> Control:
    # the subject box is labelled "Prompt"; "Style or change" is the custom-style box
    texts = [c for c in controls if c.kind == "text" and not c.disabled]
    exact = [c for c in texts if c.label.strip().casefold() == "prompt"]
    if len(exact) == 1:
        return exact[0]
    others = [c for c in texts if "style" not in c.label.casefold()]
    if len(others) == 1:
        return others[0]
    return resolve(others or texts, "prompt")


async def _set_prompt(session: Any, controls: list[Control], subject: str, settle_s: float,
                      pause: Callable[[float], Awaitable[Any]]) -> None:
    # live: right after "Write a Prompt" the tool can re-render, replacing the box that was
    # just listed ("control is gone"); read the controls again and retry
    for attempt in range(3):
        try:
            await _act_control(session, _sticker_prompt(controls), subject, settle_s)
            return
        except ValidationError as exc:
            gone = "control is gone" in str(exc) or "no control" in str(exc)
            if not gone or attempt == 2:
                raise
        await pause(1.0)
        controls = await session.controls()


async def flow_sticker(profile: Profile, subject: str, out: Path, *, style: str = "none",
                       project: str | None = None, allow_remix: bool = False, force: bool = False,
                       visible: bool = False, timeout_s: float = 240.0,
                       browser: Callable[..., Any] = open_browser,
                       page_factory: Callable[[Any], Any] = FlowPage,
                       session_factory: Callable[[Any], Any] = ToolSession,
                       downloader: Callable[[str], Any] = download_signed,
                       pause: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> dict[str, Any]:
    """Generate and export a PNG sticker through Sticker Maker."""
    if style not in STICKER_STYLES:
        raise ValidationError(f"unknown sticker style {style!r}",
                              hint="choose " + ", ".join(STICKER_STYLES))
    if not subject.strip():
        raise ValidationError("the sticker subject is empty")
    out = out.expanduser()
    if out.is_dir():
        raise ValidationError(f"{out} is a folder", hint="pass a PNG filename to -o")
    if out.is_symlink() and not force:
        raise ValidationError(f"{out} already exists", hint="pass --force or choose another -o")
    _check_output(out, 1, force)
    async with _template_run(profile, _STICKER_MAKER, project=project, allow_remix=allow_remix,
                             visible=visible, browser=browser, page_factory=page_factory,
                             session_factory=session_factory) as run:
        await run.open(timeout_s)
        session = run.session
        controls = await session.controls()
        quickstart = next((c for c in controls if c.label == "Write a Prompt"), None)
        if quickstart is not None:
            await _act_control(session, quickstart, None, min(_SETTLE_S, timeout_s))
            controls = await session.controls()
        # live: a used remix can reopen on its "Photo" source; the subject box shows only
        # after the "Prompt" source button is pressed
        if not any(c.kind == "text" and c.label.strip().casefold() == "prompt" for c in controls):
            source = next((c for c in controls
                           if c.kind == "button" and c.label.strip() == "Prompt"), None)
            if source is not None:
                await _act_control(session, source, None, min(_SETTLE_S, timeout_s))
                controls = await session.controls()
        await _set_prompt(session, controls, subject, min(_SETTLE_S, timeout_s), pause)
        await _press(session, STICKER_STYLES[style], timeout_s)
        # live: Generate stays disabled for a moment after the prompt and style are set
        await _wait(session, Step("Generate", None, wait="control"), min(60.0, timeout_s), pause,
                    timeout_option="--timeout")
        await _press(session, "Generate", timeout_s)
        with TemporaryDirectory(prefix="aistudio-sticker-") as temp:
            saved = await _save_gallery(run, "Export", Path(temp), timeout_s, downloader, pause)
            data = Path(saved[0]["path"]).read_bytes()
        try:
            width, height = image_size(data, "image/png")
        except ValueError as exc:
            raise BrowserError("Sticker Maker did not export a PNG",
                               hint=f"check Flow media {saved[0]['media_id']}") from exc
        path = write_file(out, data, overwrite=force)
    return {"path": str(path), "media_id": saved[0]["media_id"], "width": width, "height": height,
            **run.report()}


async def _create_svg(run: _TemplateRun, prompt: str, timeout_s: float,
                      pause: Callable[[float], Awaitable[Any]]) -> dict[str, Any]:
    await run.open(timeout_s)
    session = run.session
    controls = await session.controls()
    settle_s = min(_SETTLE_S, timeout_s)
    # a fresh editor shows a start screen; one that kept its last scene shows the prompt box
    start = next((c for c in controls if c.label == "Create from prompt"), None)
    if start is not None:
        await _act_control(session, start, None, settle_s)
    # live: the editor reloads its last scene after opening ("Restoring editable layers...");
    # a baseline taken before that scene is back would take the old scene for the new one
    quiet: dict[str, Any] = {"polls": 0, "shape": None}

    async def restored() -> bool | None:
        state = await session.evaluate(SVG_SETTLED)
        steady = not state.get("busy") and state.get("shape") == quiet["shape"]
        quiet.update(polls=quiet["polls"] + 1 if steady else 0, shape=state.get("shape"))
        return True if quiet["polls"] >= 2 else None

    await _wait_for_result(restored, "SVG Editor to restore its last scene", timeout_s, pause)
    text_controls = [c for c in await session.controls() if c.kind == "text"]
    await _act_control(session, resolve(text_controls, "Create a new image"), prompt, settle_s)
    await session.evaluate(SVG_STATE, True)
    await session.act(resolve(await session.controls(), "Create"), None)

    async def canvas() -> dict[str, Any] | None:
        state = await session.evaluate(SVG_STATE, False)
        # the page also holds the restored older scenes, which can be larger than the new one
        sizes = [size if changed else 0
                 for size, changed in zip(state["sizes"], state["changed"], strict=True)]
        index = largest_svg(sizes)
        if state.get("busy") or index is None:
            return None
        return await session.evaluate(SERIALIZE_SVG, index)

    return await _wait_for_result(canvas, "SVG Editor to create the editable scene", timeout_s,
                                  pause)


async def flow_svg(profile: Profile, prompt: str, out: Path, *, project: str | None = None,
                   allow_remix: bool = False, force: bool = False, visible: bool = False,
                   timeout_s: float = 300.0, browser: Callable[..., Any] = open_browser,
                   page_factory: Callable[[Any], Any] = FlowPage,
                   session_factory: Callable[[Any], Any] = ToolSession,
                   downloader: Callable[[str], Any] = download_signed,
                   pause: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> dict[str, Any]:
    """Create an editable scene and save the SVG plus its Flow gallery images."""
    if not prompt.strip():
        raise ValidationError("the SVG prompt is empty")
    out = out.expanduser()
    _output_folder(out, force=force)
    async with _template_run(profile, _SVG_EDITOR, project=project, allow_remix=allow_remix,
                             visible=visible, browser=browser, page_factory=page_factory,
                             session_factory=session_factory) as run:
        try:
            scene = await _create_svg(run, prompt, timeout_s, pause)
        except BrowserError as exc:
            # the editor reloads every scene saved in this project first (20-50 MB each);
            # live, that crashed a remote browser tab, and a new project has none to reload
            exc.hint = ((exc.hint + ". ") if exc.hint else "") + _SVG_PROJECT_HINT
            raise
        xml = scene["xml"].encode("utf-8")
        out.mkdir(parents=True, exist_ok=True)
        path = write_file(out / "scene.svg", xml, overwrite=force)
        expected = 1 if scene.get("layered") else None
        try:
            saved = await _save_gallery(run, "Save to gallery", out, timeout_s, downloader, pause,
                                        expected=expected)
        except AIStudioError as exc:
            exc.hint = f"the SVG is at {path}" + (f". {exc.hint}" if exc.hint else "")
            raise
    return {"svg": {"path": str(path), "bytes": len(xml), "images": scene["images"],
                    "texts": scene["texts"]},
            "saved": [{"media_id": item["media_id"], "path": item["path"]} for item in saved],
            "gallery_expected": expected, "gallery_received": len(saved),
            **run.report()}
