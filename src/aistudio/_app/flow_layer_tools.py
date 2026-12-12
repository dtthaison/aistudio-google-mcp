"""Use the Nano Banana 3 Flow templates for layers, stickers and editable SVGs."""

from __future__ import annotations

import asyncio
import math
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
from aistudio._app.flow_tools import _act_control, _credit_report, _saved_to_flow, _wait
from aistudio._browser.ui import open_browser
from aistudio._flow.download import download_signed
from aistudio._flow.layer_tools import (
    IMAGE_SUFFIX,
    LAYER_STATE,
    SERIALIZE_SVG,
    SVG_STATE,
    decode_image_url,
    image_size,
    largest_svg,
)
from aistudio._flow.page import PROJECT_URL, TOOL_URL, FlowPage
from aistudio._flow.tool_use import Control, Step, ToolSession, free_path, resolve, safe_name
from aistudio._media.save import check_folder, write_file
from aistudio.exceptions import BrowserError, ValidationError
from aistudio.paths import Profile

_IMAGE_EXTRACT = ("619edd60-ed09-4302-a567-2acbd7a59006", "Image Extract")
_SVG_EDITOR = ("73537abf-077c-4a0f-a2bc-780034e741db", "SVG Editor")
_STICKER_MAKER = ("cd387165-4ec4-463b-a1e9-4ba87a1fc7f9", "Sticker Maker")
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


@dataclass
class _TemplateRun:
    page: Any
    session: Any
    project: str
    tool_id: str
    name: str
    owned_ids: set[str]
    before: int | None = None
    after: int | None = None
    started: bool = False
    remix_created: bool | None = None

    async def open(self, timeout_s: float) -> None:
        self.before = await _credits_before(self.page)
        self.started = True
        url = TOOL_URL.format(project=self.project, tool=self.tool_id)
        landed = await self.session.open(url, timeout_s=min(timeout_s, 60.0))
        actual_id = urlsplit(landed).path.rstrip("/").partition("/tool/")[2]
        if self.tool_id in self.owned_ids:
            self.remix_created = False
        elif actual_id and actual_id != self.tool_id:
            self.tool_id = actual_id
            self.remix_created = actual_id not in self.owned_ids

    def credits(self) -> dict[str, Any]:
        result: dict[str, Any] = _credit_report(self.before, self.after)
        spent = result["credits_spent"]
        if spent is not None and spent > 0:
            result["warning"] = (f"Flow credits fell by {spent} during {self.name}; "
                                 "this tool was measured at 0 credits")
        return result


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
        owned = [tool for tool in await page.tools() if tool.kind == "mine"]
        names = {name.casefold(), f"remix of {name}".casefold()}
        matches = [tool for tool in owned if tool.name.casefold() in names]
        if len(matches) != 1 and not allow_remix:
            if matches:
                raise ValidationError(f"several of your tools match {name!r}",
                                      hint="pass --allow-remix to let Flow open the template's "
                                           "remix, or use flow tool use with a specific id")
            raise ValidationError(f"opening {name!r} would add \"Remix of {name}\" to your tools",
                                  hint="pass --allow-remix to accept that copy")
        tool_id = matches[0].id if len(matches) == 1 else template_id
        run = _TemplateRun(page, session_factory(ui), project_id, tool_id, name,
                           {tool.id for tool in owned})
        try:
            yield run
        finally:
            if run.started:
                run.after = await _credits_before(page)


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


async def _wait_for_result(probe: Callable[[], Awaitable[T | None]], what: str, timeout_s: float,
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
    async with _template_run(profile, _IMAGE_EXTRACT, project=project, allow_remix=allow_remix,
                             visible=visible, browser=browser, page_factory=page_factory,
                             session_factory=session_factory) as run:
        if media_id is None:
            layers = await _split(run, source, timeout_s, pause)
        else:
            with TemporaryDirectory(prefix="aistudio-layers-") as temp:
                image_path = await _download_input(run, media_id, Path(temp), downloader)
                layers = await _split(run, image_path, timeout_s, pause)
    result = {"tool_id": run.tool_id, "project": run.project, "source": media_id or str(source),
              "layers": _write_layers(layers, out, force), **run.credits()}
    if run.remix_created is not None:
        result["remix_created"] = run.remix_created
    return result


async def _press(session: Any, label: str, timeout_s: float) -> None:
    control = resolve(await session.controls(), label)
    await _act_control(session, control, None, min(_SETTLE_S, timeout_s))


async def _save_gallery(run: _TemplateRun, button: str, out: Path, timeout_s: float,
                        downloader: Callable[[str], Any], pause: Callable[[float], Awaitable[Any]],
                        *, expected: int = 1) -> list[dict[str, Any]]:
    await _wait(run.session, Step(button, None, wait="control"), timeout_s, pause,
                timeout_option="--timeout")
    known = {media.media_id for media in (await run.page.read_contents(run.project)).media}
    await _press(run.session, button, timeout_s)
    return await _saved_to_flow(run.page, run.project, known, out, downloader, pause,
                                expected=expected, keep_tool_open=True)


def _sticker_prompt(controls: list[Control]) -> Control:
    texts = [control for control in controls if control.kind == "text" and not control.disabled]
    if len(texts) == 1:
        return texts[0]
    return resolve(texts, "prompt")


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
        await _act_control(session, _sticker_prompt(controls), subject, min(_SETTLE_S, timeout_s))
        await _press(session, STICKER_STYLES[style], timeout_s)
        await _press(session, "Generate", timeout_s)
        with TemporaryDirectory(prefix="aistudio-sticker-") as temp:
            saved = await _save_gallery(run, "Export", Path(temp), timeout_s, downloader, pause)
            if len(saved) != 1:
                raise BrowserError(f"Sticker Maker export added {len(saved)} files (expected one)",
                                   hint="check the project's gallery in Flow")
            data = Path(saved[0]["path"]).read_bytes()
        try:
            width, height = image_size(data, "image/png")
        except ValueError as exc:
            raise BrowserError("Sticker Maker did not export a PNG",
                               hint=f"check Flow media {saved[0]['media_id']}") from exc
    path = write_file(out, data, overwrite=force)
    return {"path": str(path), "media_id": saved[0]["media_id"], "width": width, "height": height,
            **run.credits()}


async def _create_svg(run: _TemplateRun, prompt: str, timeout_s: float,
                      pause: Callable[[float], Awaitable[Any]]) -> dict[str, Any]:
    await run.open(timeout_s)
    session = run.session
    controls = await session.controls()
    start = next((c for c in controls if c.label == "Create from prompt"), None)
    if start is None:
        raise BrowserError("SVG Editor has no Create from prompt control",
                           hint="check the tool in Flow")
    settle_s = min(_SETTLE_S, timeout_s)
    await _act_control(session, start, None, settle_s)
    text_controls = [c for c in await session.controls() if c.kind == "text"]
    await _act_control(session, resolve(text_controls, "Create a new image"), prompt, settle_s)
    await session.evaluate(SVG_STATE, True)
    await session.act(resolve(await session.controls(), "Create"), None)

    async def canvas() -> dict[str, Any] | None:
        state = await session.evaluate(SVG_STATE, False)
        index = largest_svg(state["sizes"])
        if index is None or not state["changed"][index]:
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
        scene = await _create_svg(run, prompt, timeout_s, pause)
        xml = scene["xml"].encode("utf-8")
        out.mkdir(parents=True, exist_ok=True)
        path = write_file(out / "scene.svg", xml, overwrite=force)
        saved = await _save_gallery(run, "Save to gallery", out, timeout_s, downloader, pause,
                                    expected=scene["images"] + 1)
        if not saved:
            raise BrowserError("SVG Editor added no gallery images",
                               hint=f"the SVG is at {path}; check the project's gallery in Flow")
    return {"svg": {"path": str(path), "bytes": len(xml), "images": scene["images"],
                    "texts": scene["texts"]},
            "saved": [{"media_id": item["media_id"], "path": item["path"]} for item in saved],
            **run.credits()}
