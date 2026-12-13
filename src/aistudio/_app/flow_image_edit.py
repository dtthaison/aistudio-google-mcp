"""Use case for ``aistudio flow image-edit``: object-segment edits in Flow's image editor."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from aistudio._app.flow import (
    _check_output,
    _credits_before,
    _media_kind,
    _open,
    _project_id,
    _save_all,
    _type_of,
)
from aistudio._browser.ui import open_browser
from aistudio._flow.download import download_signed
from aistudio._flow.image_editor import (
    CONTROL_WAIT_S,
    SEGMENT_TIMEOUT_S,
    ImageEditor,
    SegmentAction,
    build_actions,
    check_editor_credits,
    match_segment,
    parse_segment_name,
)
from aistudio._flow.page import PROJECT_URL, FlowPage
from aistudio._flow.rows import FlowMedia
from aistudio.exceptions import (
    AIStudioError,
    BrowserError,
    SchemaDriftError,
    ServerError,
    ValidationError,
)
from aistudio.paths import Profile

_CLOCK_SKEW_S = 30  # Flow's clock may run behind ours; `known` drops what existed before
_POLL_S = 2.0


def _validate_request(
    media_id: str,
    *,
    list_segments: bool,
    removes: Sequence[str],
    edits: Sequence[str],
    colors: Sequence[str],
    extract: str | None,
    background_only: bool,
    max_credits: int | None,
    timeout_s: float,
) -> tuple[str, str | None, list[SegmentAction]]:
    cleaned_id = media_id.strip()
    if not cleaned_id:
        raise ValidationError("media_id cannot be empty")
    if max_credits is not None and max_credits < 0:
        raise ValidationError("--max-credits must be 0 or more")
    if timeout_s <= 0:
        raise ValidationError("--timeout must be greater than 0")

    has_changes = bool(removes or edits or colors)
    has_extract = extract is not None

    if list_segments:
        if has_changes or has_extract or background_only:
            raise ValidationError(
                "--list cannot be combined with --remove, --edit, --color or --extract"
            )
        return cleaned_id, None, []

    if background_only and not has_extract:
        raise ValidationError("--background-only requires --extract")
    if has_extract and has_changes:
        raise ValidationError("--extract cannot be combined with --remove, --edit or --color")
    if not has_extract and not has_changes:
        raise ValidationError(
            "choose --list, --extract, or at least one of --remove, --edit, --color"
        )

    if extract is not None:
        return cleaned_id, parse_segment_name(extract, option="--extract"), []
    return cleaned_id, None, build_actions(removes=removes, edits=edits, colors=colors)


def _version_of(media: Sequence[FlowMedia], media_id: str) -> dict[str, Any]:
    """Where ``media_id`` sits in its workflow: Flow's editor opens a workflow at its newest
    version and lists the versions oldest first (live 2026-12-13)."""
    listed = next((m for m in media if m.media_id == media_id), None)
    if listed is None or not listed.workflow_id:
        return {}
    members = sorted((m for m in media if m.workflow_id == listed.workflow_id
                      and (m.media_id == media_id
                           or (_media_kind(m) == "image" and m.status in (None, 3)))),
                     key=lambda m: (m.created or 0, m.media_id))
    ids = [m.media_id for m in members]
    return {"workflow_id": listed.workflow_id, "version": ids.index(media_id),
            "versions": len(ids)}


async def _locate(page: Any, project_id: str, media_id: str) -> tuple[Any, dict[str, Any]]:
    """The project's listing and where ``media_id`` sits in it; refuses an id that is not an
    image of this project (the project lists only its newest workflows, so an older image is
    looked up on its own)."""
    contents = await page.read_contents(project_id)
    listed = next((m for m in contents.media if m.media_id == media_id), None)
    if listed is None:
        listed = await page.media_details(media_id)
        if listed is None or (listed.project_id and listed.project_id != project_id):
            raise ValidationError(
                f"no media {media_id} in Flow project {project_id}",
                hint="pass --project with the image's project id (see aistudio flow media)",
            )
        where = ({"workflow_id": listed.workflow_id} if listed.workflow_id else {})
    else:
        where = _version_of(contents.media, media_id)
    kind = _media_kind(listed)
    if kind != "image":
        raise ValidationError(f"media {media_id} is a {kind}; image-edit takes an image")
    if listed.status not in (None, 3):
        raise ValidationError(
            f"image {media_id} is not ready yet (running or failed)",
            hint="check it in Flow, then retry",
        )
    return contents, where


async def _wait_for_new_image(
    page: Any,
    project_id: str,
    known: set[str],
    started: int,
    *,
    timeout_s: float,
    pause: Callable[[float], Awaitable[Any]],
) -> FlowMedia:
    seen: set[str] = set()
    remaining = timeout_s
    deadline = (time.monotonic() + timeout_s) if pause is asyncio.sleep else None

    while True:
        contents = await page.read_contents(project_id)
        recent = [
            m
            for m in contents.media
            if m.media_id not in known
            and m.created is not None
            and m.created >= started
            and _media_kind(m) == "image"
        ]
        failed = [m for m in recent if m.status not in (None, 1, 2, 3)]
        if failed:
            why = f": {failed[0].error}" if failed[0].error else ""
            raise ServerError(
                f"Flow failed the edited image {failed[0].media_id}{why}",
                hint="check the image in Flow; retry, or change the request",
            )
        candidates = {m.media_id for m in recent if m.status in (None, 1, 2, 3)}
        seen.update(candidates)
        if len(seen) > 1:
            ids = ", ".join(sorted(seen))
            raise BrowserError(
                f"ambiguous image-edit result in project {project_id}: {ids}",
                hint="keep the project idle during image-edit, or download the right image "
                'with "aistudio flow download"',
            )
        ready = [m for m in recent if m.status in (None, 3)]
        pending = any(m.status in (1, 2) for m in recent)
        if len(ready) == 1 and not pending:
            item: FlowMedia = await page.media_details(ready[0].media_id) or ready[0]
            if _media_kind(item) == "image" and item.image_url:
                return item

        if deadline is not None:
            remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        interval = min(remaining, _POLL_S)
        await pause(interval)
        if deadline is None:
            remaining -= interval

    project_url = PROJECT_URL.format(id=project_id)
    raise BrowserError(
        f"waited {timeout_s:g} s for Flow's edited image in project {project_id}",
        hint=f"Flow may still finish it in {project_url}; "
        'check "aistudio flow media --type image" or raise --timeout',
    )


async def _save_edited_image(
    found: FlowMedia,
    *,
    project_id: str,
    out: Path | None,
    overwrite: bool,
    downloader: Callable[[str], Any],
    stamp: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    project_url = PROJECT_URL.format(id=project_id)
    if out is not None and not out.is_dir():
        return await _save_all(
            "image",
            [found],
            out=out,
            overwrite=overwrite,
            downloader=downloader,
            stamp=stamp,
            project_url=project_url,
        )

    folder = out if out is not None and out.is_dir() else Path(".")
    try:
        if not found.image_url:
            raise SchemaDriftError("as29s", (), "an image link")
        data: bytes = await downloader(found.image_url)
    except Exception as exc:
        note = f"Flow made media {found.media_id} in {project_url}; download it there"
        if not isinstance(exc, AIStudioError):
            raise ServerError(
                f"saving Flow media failed: {type(exc).__name__}: {exc}", hint=note
            ) from exc
        exc.hint = f"{note} ({exc.hint})" if exc.hint else note
        raise

    _, ext = _type_of("image", data)
    target = folder / f"{found.media_id}{ext}"

    async def _loaded(_item: Any) -> bytes:
        return data

    return await _save_all(
        "image",
        [found],
        out=target,
        overwrite=overwrite,
        stamp=stamp,
        project_url=project_url,
        load_media=_loaded,
    )


async def flow_image_edit(
    profile: Profile,
    media_id: str,
    *,
    project: str | None = None,
    list_segments: bool = False,
    removes: Sequence[str] = (),
    edits: Sequence[str] = (),
    colors: Sequence[str] = (),
    extract: str | None = None,
    background_only: bool = False,
    out: Path | None = None,
    overwrite: bool = False,
    timeout_s: float = 600.0,
    max_credits: int | None = None,
    visible: bool = False,
    browser: Callable[..., Any] = open_browser,
    page_factory: Callable[[Any], Any] = FlowPage,
    editor_factory: Callable[[Any], Any] = ImageEditor,
    downloader: Callable[[str], Any] = download_signed,
    now: Callable[[], datetime] = datetime.now,
    pause: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> dict[str, Any]:
    """List or edit named object segments of an image in Flow's image editor."""
    cleaned_id, extract_name, actions = _validate_request(
        media_id,
        list_segments=list_segments,
        removes=removes,
        edits=edits,
        colors=colors,
        extract=extract,
        background_only=background_only,
        max_credits=max_credits,
        timeout_s=timeout_s,
    )
    resolved_project = _project_id(project) if project else None
    if not list_segments:
        if out is not None:
            out = out.expanduser()
        _check_output(out, 1, overwrite, into_folder=out is not None and out.is_dir())

    warnings: list[str] = []
    window = "visible" if visible else "minimized"
    async with browser(profile, window=window) as ui:
        page = page_factory(ui)
        editor = editor_factory(ui)
        if list_segments:
            project_id = await _open(page, profile, resolved_project)
            _, where = await _locate(page, project_id, cleaned_id)
            await editor.open(project_id, cleaned_id, **where)
            detected = await editor.segments(timeout_s=min(SEGMENT_TIMEOUT_S, timeout_s))
            if not detected:
                raise BrowserError(
                    f"Flow's image editor showed no objects on {cleaned_id}",
                    hint="re-run; Flow sometimes shows a blank editor or detects nothing",
                )
            return {
                "media_id": cleaned_id,
                "project": project_id,
                "segments": detected,
                "count": len(detected),
            }

        before = await _credits_before(page)
        if before is None:
            warnings.append("could not read Flow credits before the run")
        project_id = await _open(page, profile, resolved_project)
        initial, where = await _locate(page, project_id, cleaned_id)
        known = {cleaned_id} | {m.media_id for m in initial.media}

        await editor.open(project_id, cleaned_id, **where)
        segments = await editor.segments(timeout_s=min(SEGMENT_TIMEOUT_S, timeout_s))

        started = False
        quoted_cost: int | None = None
        try:
            if extract_name is not None:
                idx, canonical, warn = match_segment(segments, extract_name)
                if warn:
                    warnings.append(warn)
                started_at = int(time.time()) - _CLOCK_SKEW_S
                started = True
                await editor.extract(idx, canonical, background_only=background_only)
            else:
                resolved: list[tuple[int, str, SegmentAction]] = []
                for action in actions:
                    idx, canonical, warn = match_segment(segments, action.name)
                    if warn and warn not in warnings:
                        warnings.append(warn)
                    resolved.append((idx, canonical, action))

                for step_num, (first_idx, first_name, action) in enumerate(resolved):
                    if step_num > 0:
                        segments = await editor.reselect(
                            timeout_s=min(CONTROL_WAIT_S, timeout_s)
                        )
                        cur_idx, cur_name, _ = match_segment(segments, action.name)
                    else:
                        cur_idx, cur_name = first_idx, first_name
                    if action.kind == "remove":
                        await editor.remove(cur_idx, cur_name)
                    elif action.kind == "edit":
                        await editor.edit(cur_idx, cur_name, action.value or "")
                    else:
                        await editor.color(cur_idx, cur_name, action.value or "")

                quoted_cost = await editor.read_cost()
                check_editor_credits(quoted_cost, max_credits)
                started_at = int(time.time()) - _CLOCK_SKEW_S
                started = True
                await editor.apply()

            found = await _wait_for_new_image(
                page,
                project_id,
                known,
                started_at,
                timeout_s=timeout_s,
                pause=pause,
            )
            after = await _credits_before(page)
        except Exception as exc:
            if started and isinstance(exc, AIStudioError):
                after_err = await _credits_before(page)
                if before is not None and after_err is not None:
                    exc.credits_spent = before - after_err
            raise

    if after is None:
        warnings.append("could not read Flow credits after the run")
    spent = before - after if before is not None and after is not None else None
    if spent is not None and quoted_cost == 0 and spent > 0:
        warnings.append(f"Flow credits fell by {spent} during image-edit (measured at 0 credits)")

    files, save_warnings = await _save_edited_image(
        found,
        project_id=project_id,
        out=out,
        overwrite=overwrite,
        downloader=downloader,
        stamp=now(),
    )
    warnings.extend(save_warnings)
    saved = files[0]
    return {
        "status": "done",
        "media_id": saved["media_id"],
        "source_media_id": cleaned_id,
        "path": saved["path"],
        "files": files,
        "credits_spent": spent,
        "credits_left": after,
        "project": project_id,
        **({"warnings": warnings} if warnings else {}),
    }
