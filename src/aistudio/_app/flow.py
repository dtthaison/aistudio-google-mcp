"""Google Flow use cases: credits and agent-driven video/image generation (spec §3–§7)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import re
import shlex
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aistudio._browser.ui import open_browser
from aistudio._flow.download import download_signed
from aistudio._flow.models import (
    CHARACTER_MODELS,
    EDIT_MEASURED_SECONDS,
    EDIT_MEASURED_SOURCES,
    MODEL_KEYS,
    Decision,
    Expect,
    check_direct_spend,
    check_options,
    check_upscale,
    decide,
    find_model,
    instruction,
    label_to_id,
    model_by_label,
    resolution_problem,
)
from aistudio._flow.page import (
    EXTEND_MAX_S,
    EXTEND_MIN_S,
    PROJECT_URL,
    Defaults,
    FlowPage,
)
from aistudio._flow.rows import (
    FlowCharacter,
    FlowScene,
    FlowVoice,
    Generated,
    ProjectContents,
    parse_plan,
)
from aistudio._flow.voices import PRESET_VOICES, PresetVoice, preset_voice
from aistudio._fs import read_json, write_private_json
from aistudio._media.save import check_folder, free_name, write_file
from aistudio.exceptions import (
    AgentReplyError,
    AIStudioError,
    BrowserError,
    GenerationFailedError,
    NotFoundError,
    OverBudgetError,
    PlanMismatchError,
    RateLimitError,
    SchemaDriftError,
    ServerError,
    ValidationError,
    WaitTimeoutError,
)
from aistudio.paths import Profile

STATE_FILE = "flow.json"
# Flow's agent answers this, in place of a plan, after many requests in a row (live 2026-11-05).
UNUSUAL_ACTIVITY = "noticed some unusual activity"
# ...and this right after a generation finished, while Flow still counted it as running (live).
TOO_MANY_RUNNING = "too many generations are running"
DEFAULT_PROJECT_TITLE = "aistudio"
_PROJECT = re.compile(r"(?:project/)?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                      r"[0-9a-f]{12})/?$")
QUOTE_TIMEOUT_S = 90.0  # a paid run: Flow's agent replies with its quote
# Said when the quote was read from Flow's permission card, not from its structured request
# (findings, "Flow's chat moved to a WebChannel"): the same checks ran on it.
CHAT_QUOTE_NOTE = ("Flow asked in its chat text, with no Approve card; the price in that question "
                   "was checked like a quote, and aistudio answers it by typing yes or no")
PAGE_QUOTE_NOTE = ("no structured reply from Flow was read (its chat is a WebChannel whose reply "
                   "never ends), so the price was read from its permission card on the page; its "
                   "count, kind, cost and attachments were checked the same way")
# A free image run: the reply carrying the generation ends only once the image is made; with a
# character attached it ended past 90 s (live, 2026-11-02; about 75 s to the image)
FREE_REPLY_TIMEOUT_S = 240.0
# A free image run whose reply never arrived: reads of the project that look for the image
# (each reload takes seconds), and the clock skew allowed against Flow's creation times
FOUND_READS = 3
FOUND_SLACK_S = 120


async def flow_credits(profile: Profile, *, visible: bool = False,
                       browser: Callable[..., Any] = open_browser,
                       page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        credits = await page_factory(ui).credits()
    if credits is None:
        err = SchemaDriftError("Flow account menu", (), "a credits count")
        err.hint = "re-run; if it persists, the Flow UI changed"
        raise err
    return {"credits": credits}


async def flow_generate(
    profile: Profile,
    kind: str,
    prompt: str,
    *,
    model: str | None = None,
    aspect: str | None = None,
    count: int | None = None,
    duration: int | None = None,
    resolution: str | None = None,
    thinking: str | None = None,
    upscale: str | None = None,
    max_credits: int | None = None,
    project: str | None = None,
    out: Path | None = None,
    overwrite: bool = False,
    timeout_s: float = 600.0,
    visible: bool = False,
    browser: Callable[..., Any] = open_browser,
    downloader: Callable[[str], Any] = download_signed,
    now: Callable[[], datetime] = datetime.now,
    page_factory: Callable[[Any], Any] = FlowPage,
    start_frame: str | None = None,
    end_frame: str | None = None,
    ingredients: list[str] | None = None,
    i_have_rights: bool = False,
    characters: list[str] | None = None,
    on_start: Callable[[], None] | None = None,
    stem: str | None = None,
) -> dict[str, Any]:
    """``stem`` (batch runs): ``out`` is a folder and every file is ``<stem>-<n><ext>``."""
    prompt = prompt.strip()
    if not prompt:
        raise ValidationError(f"nothing to generate: the {kind} prompt is empty")
    attachments = _attachments(start_frame, end_frame, ingredients or [], i_have_rights)
    if max_credits is not None and max_credits < 0:
        raise ValidationError("--max-credits must be 0 or more")
    project_id = _project_id(project) if project else None
    flow_model = find_model(model, kind) if model else None
    check_options(kind, flow_model, aspect, count, duration, resolution=resolution,
                  thinking=thinking)
    check_upscale(kind, upscale, max_credits)
    _check_output(out, count or 1, overwrite, into_folder=stem is not None)
    warnings: list[str] = []
    if on_start:
        on_start()
    free: tuple[list[Any], list[str]] | None = None
    outcome: Any = None  # a paid run's follow result
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        before = await _credits_before(page)  # free models generate without asking (plan F)
        if before is None:
            warnings.append("could not read Flow credits before the run")
        project_id = await _open(page, profile, project_id)
        paid_possible = max_credits is not None
        contents = (await page.contents(project_id)  # images: what existed before the run
                    if attachments or characters or paid_possible or kind == "image" else None)
        existing = (set(contents.titles) | {m.media_id for m in contents.media}
                    if contents is not None else set())
        titles, known_ids = _attachment_titles(contents, attachments)
        chosen = _characters(contents, characters or []) if contents is not None else []
        previous = await page.read_defaults(kind)
        if not previous.asks:
            raise ValidationError(
                "Flow's agent is set to generate without asking first",
                hint="in Flow's settings set 'Confirm before generating' to Always; with Never, "
                     "any prompt can spend credits. Nothing was sent")
        if flow_model is None:
            default = model_by_label(previous.model)
            if default is None and (resolution is not None or thinking is not None):
                raise ValidationError(f"cannot check {kind} options for Flow's default model "
                                      f"{previous.model!r}", hint="choose a model with --model")
            check_options(kind, default, None, None, duration, resolution=resolution,
                          thinking=thinking)
        label = flow_model.label if flow_model else previous.model
        same_model = label == previous.model
        wanted = Defaults(label, aspect or previous.aspect, count or previous.count,
                          # a video's resolution is only asked for in the message
                          resolution=(resolution if kind == "image" else None)
                          or (previous.resolution if same_model else None),
                          thinking=thinking or (previous.thinking if same_model else None))
        # the count may come from Flow's defaults
        _check_output(out, wanted.count, overwrite, into_folder=stem is not None)
        uploads: list[dict[str, str]] = []
        attached_ids: list[str] = []  # in attach order: frames are named "in order"
        quoted: dict[str, Any] | None = None  # built here, returned after the restore
        source: dict[str, str] = {}  # "quote_source": "page" when the quote came from the page
        failure: AIStudioError | None = None
        try:
            if wanted != previous:
                await page.apply_defaults(kind, wanted)
            if any(isinstance(value, Path) for _, value in attachments):
                await page.new_session()  # expands a compact prompt box, which hides "+" (live)
            try:
                for _, value in attachments:
                    if isinstance(value, Path):  # --i-have-rights was checked before Chrome opened
                        media_id = await page.upload(value, known_ids=known_ids)
                        known_ids.add(media_id)  # its late as29s record is not the next upload
                        uploads.append({"file": value.name, "media_id": media_id})
                        attached_ids.append(media_id)
                        await page.open_project(project_id)  # the + panel stays open (live)
                    else:
                        attached_ids.append(value)
                if uploads:  # a reload can list the project without the newest upload (live)
                    await page.show_tiles(project_id, [u["file"] for u in uploads])
            except AIStudioError as exc:
                if uploads:  # already in Flow: name each file's media id for the re-run
                    exc.hint = _with_note(exc.hint, "uploaded: " + ", ".join(
                        f"{u['file']}={u['media_id']}" for u in uploads))
                raise
            await page.new_session()
            for title in titles:
                await page.attach(title)
            for chosen_character in chosen:
                await page.attach_character(chosen_character.name)
            if attachments:
                roles = ", ".join(role for role, _ in attachments)
                prompt = f"Use the attached images, in order, as: {roles}. {prompt}"
            if chosen:
                names = ", ".join(c.name for c in chosen)
                prompt = f"Feature the attached characters: {names}. {prompt}"
            sent_at = now().timestamp()
            turn = await page.submit_for_quote(instruction(
                kind, prompt, count=wanted.count,
                model_label=flow_model.label if flow_model else None, seconds=duration,
                aspect=aspect, resolution=resolution, thinking=thinking),
                expect_generation=kind == "image",
                timeout_s=FREE_REPLY_TIMEOUT_S if kind == "image" else QUOTE_TIMEOUT_S,
                attached=attached_ids, characters=[c.id for c in chosen])
            if turn.chat_ask is not None and turn.quote is None and kind == "image":
                turn = await _say_yes_to_free(page, turn, wanted)
                warnings.append(f"Flow asked before generating ({wanted.count} {kind}(s) for 0 "
                                "credits); it matched the request, so aistudio said yes")
            if (turn.quote is None and not turn.generated and turn.generating
                    and kind == "image"):
                found = await _made_in_project(page, project_id, existing | set(attached_ids),
                                               sent_at)
                if found:  # sent with what was attached; the reply could not show it
                    turn = dataclasses.replace(turn, generated=tuple(found), generating=False,
                                               media=tuple(attached_ids),
                                               characters=tuple(c.id for c in chosen))
                    warnings.append("Flow's reply never reached aistudio, so its model, aspect "
                                    "and attachments were not checked; aistudio found it in the "
                                    "project: " + ", ".join(g.media_id for g in found))
            if turn.quote is None and not turn.generated and turn.generating:
                waiting = await _reject_noting(page, expect=False)
                still = ("Flow's agent had not finished replying" if not turn.answered
                         else "Flow was still generating without asking")
                if not turn.answered:  # a quote may still arrive after the browser closes
                    # a note is given, so the result is never None
                    waiting = _with_note(waiting, "if Flow asks to approve something from this "
                                                  "run, press Reject, never Approve") or ""
                raise WaitTimeoutError(f"{still} when aistudio stopped waiting: "
                                       f"{turn.text[-300:]}",
                                       hint=_with_note("Flow may still finish it; check the "
                                                       "project in Flow before re-running",
                                                       waiting))
            if turn.quote is None and not turn.generated:
                # A request the page shows but aistudio could not read must not stay waiting
                waiting = await _reject_noting(page, expect=False)
                if turn.lost:
                    raise AgentReplyError(
                        "Flow's reply never reached aistudio (the browser dropped it), so there "
                        f"was no quote to check: {turn.text[-300:]}",
                        hint=_with_note("nothing was spent and any request it showed was "
                                        "rejected; re-run", waiting))
                if UNUSUAL_ACTIVITY in turn.text.lower():
                    raise RateLimitError(
                        "Flow refused the request: it noticed unusual activity",
                        hint=_with_note("nothing was spent; this is Flow's limit on many requests "
                                        "in a row, not the prompt: wait several minutes before "
                                        "one more try, and never retry in a loop", waiting))
                if TOO_MANY_RUNNING in turn.text.lower():
                    raise RateLimitError(
                        "Flow refused the request: too many generations are running",
                        hint=_with_note("nothing was spent; this is not the prompt: wait a minute "
                                        "or two for running generations (also in other tabs) to "
                                        "finish, then try once more", waiting))
                raise AgentReplyError(f"Flow's agent replied without a quote: {turn.text[-500:]}",
                                      hint=_with_note("rephrase the prompt or add options; "
                                                      "nothing was spent", waiting))
            if turn.quote is None:  # a free model: Flow generated without asking (live)
                free = await _free_run(page, turn, kind, wanted.count, flow_model, aspect,
                                       attached_ids, [c.id for c in chosen],
                                       needs_link=upscale is None)
                if any("aistudio said yes" in w for w in warnings):  # it did ask, for 0 credits
                    free[1][:] = [n for n in free[1] if not n.startswith("Flow generated without")]
                waiting = await _reject_noting(page, expect=False)  # a later ask for the rest
                if waiting:
                    free[1].append(waiting)
            else:
                if list(dict.fromkeys(turn.media)) != list(dict.fromkeys(attached_ids)):
                    waiting = await _reject_noting(page)
                    raise PlanMismatchError(
                        f"Flow's request carries media {list(turn.media) or 'none'}, "
                        f"not {attached_ids or 'none'} (in that order)",
                        hint=_with_note("nothing was spent; check the prompt box's attachments in "
                                        "Flow, then re-run", waiting))
                wanted_ids = {c.id for c in chosen}
                if set(turn.characters) != wanted_ids:
                    waiting = await _reject_noting(page)
                    raise PlanMismatchError(
                        f"Flow's request carries characters {sorted(turn.characters) or 'none'}, "
                        f"not {sorted(wanted_ids) or 'none'}",
                        hint=_with_note("nothing was spent; check the prompt box's attachments in "
                                        "Flow, then re-run", waiting))
                expect = Expect(kind, wanted.count, flow_model.label if flow_model else None,
                                duration)
                if turn.quote_source == "page":  # same checks below; only the source differs
                    source = {"quote_source": "page"}
                    warnings.append(PAGE_QUOTE_NOTE)
                elif turn.quote_source == "chat":  # Flow asked in chat text, with no card
                    source = {"quote_source": "chat"}
                    warnings.append(CHAT_QUOTE_NOTE)
                plan = parse_plan(turn.text)
                decision, wrong = decide(turn.quote, plan, expect, max_credits)
                if kind == "video" and resolution is not None and (
                        problem := resolution_problem(turn.text, resolution, turn.quote,
                                                      duration or plan.seconds)):
                    wrong.append(problem)
                    if decision is not Decision.QUOTE_ONLY:  # a bigger budget would not help
                        decision = Decision.REJECT_MISMATCH
                if kind == "image" and turn.chat_ask is not None:
                    if problem := _chat_ask_problem(turn.chat_ask, wanted):
                        wrong.append(problem)
                        if decision is Decision.APPROVE:
                            decision = Decision.REJECT_MISMATCH
                if decision is Decision.QUOTE_ONLY:
                    # Declined in Flow too: a waiting request could later be approved there with
                    # other settings than the quoted ones. The note claims nothing about the
                    # restore, which runs later and may fail (it adds its own warning).
                    note = await _reject_noting(page)
                    declined = not note
                    if note:
                        wrong = [*wrong, note]
                    wrong = wrong + [f"Flow also made {g.media_id} without asking (free)"
                                     for g in turn.generated]
                    warnings += wrong
                    quoted = {"status": "quoted", "declined": declined,
                              "credits": turn.quote.credits, "count": turn.quote.count,
                              "plan": turn.text, "project": project_id, **source,
                              **({"uploads": uploads} if uploads else {})}
                elif decision is Decision.REJECT_MISMATCH:
                    waiting = await _reject_noting(page)
                    raise PlanMismatchError("; ".join(wrong), hint=_with_note(
                        "nothing was spent; adjust the flags or the prompt", waiting))
                elif decision is Decision.REJECT_OVER_BUDGET:
                    waiting = await _reject_noting(page)
                    raise OverBudgetError(f"Flow quotes {turn.quote.credits} credits, over "
                                          f"--max-credits {max_credits}",
                                          hint=_with_note(f"nothing was spent; re-run with "
                                                          f"--max-credits {turn.quote.credits} "
                                                          f"to accept", waiting))
                else:
                    if upscale not in (None, "2k") and turn.quote.credits == max_credits:
                        waiting = await _reject_noting(page)
                        raise OverBudgetError(
                            f"Flow's {turn.quote.credits}-credit quote leaves no budget for "
                            "--upscale", hint=_with_note("nothing was spent", waiting))
                    try:
                        answer = (page.say_yes_and_follow if turn.quote_source == "chat"
                                  else page.approve_and_follow)  # chat: no card, a typed yes
                        outcome = await answer(
                            count=wanted.count, credits=turn.quote.credits, timeout_s=timeout_s,
                            kind=kind, known=existing | set(attached_ids))  # not our uploads
                    except Exception as exc:
                        if not page.started:  # refused before Approve: decline the request
                            waiting = await _reject_noting(page)
                            if waiting and isinstance(exc, AIStudioError):
                                exc.hint = _with_note(exc.hint, waiting)
                            raise
                        # Approve may have spent: name the media, never invite a re-run
                        raise _spent(exc, page.paid_media, project_id) from exc
        except AIStudioError as exc:
            failure = exc  # the restore below must be able to add its note
            raise
        finally:
            if wanted != previous:
                note = await _restore_defaults(page, project_id, kind, previous)
                if note:
                    warnings.append(note)
                    if failure is not None:
                        failure.hint = _with_note(failure.hint, note)
        if free is not None:  # after the restore: reading credits leaves the project page
            after, free_notes = await _credits_after(page, None)
        elif outcome is not None and (outcome.timed_out or outcome.failed):  # measured
            after, free_notes = await _credits_after(page, outcome.credits_left)
        if quoted is not None:
            return {**quoted, **({"warnings": warnings} if warnings else {})}
        project_url = PROJECT_URL.format(id=project_id)
        if free is not None:
            media, notes = free
            spent, charge_notes = _free_charge(before, after)
            warnings = free_notes + notes + charge_notes + warnings
            named = next((g.model for g in turn.generated if g.model), None)
            model_id = label_to_id(named or wanted.model)
        else:
            media = outcome.media
            spent = turn.quote.credits
            if (before is not None and outcome.credits_left is not None
                    and before - outcome.credits_left != spent):
                warnings.append(f"credits fell by {before - outcome.credits_left} during this "
                                f"run; the quote was {spent}")
            if outcome.failed:
                if not media:
                    raise _failed(outcome.failed, before, after)
                warnings.append(str(_failed(outcome.failed, before, after)))
            if outcome.timed_out:
                warnings += free_notes
                if before is not None and after is not None:
                    spent = before - after
                    if spent == 0:
                        warnings.append(f"Flow has not charged for it (credits unchanged at "
                                        f"{after}): the job failed or is still queued and may "
                                        f"charge {turn.quote.credits} when it finishes; check "
                                        "the project in Flow before re-running")
                return {"status": "timeout", "media_ids": [m.media_id for m in media],
                        "project_url": project_url, "credits_spent": spent, "credits_left": after,
                        **source, **({"warnings": warnings} if warnings else {})}
            after = outcome.credits_left
            model_id = flow_model.id if flow_model else label_to_id(wanted.model)
            made = {MODEL_KEYS[m.model_key] for m in media if m.model_key in MODEL_KEYS}
            warnings += [f"Flow made the {kind} with {got}, not {model_id}"
                         for got in sorted(made) if got != model_id]
            if duration is not None:
                lengths = {m.seconds for m in media if m.seconds is not None}
                warnings += [f"Flow made a {n}-second video, not the {duration} seconds asked for"
                             for n in sorted(lengths) if n != duration]
        if upscale is not None:
            remaining = (max_credits - max(0, spent or 0)
                         if max_credits is not None else None)
            files, saved_notes, upscale_spent, after = await _save_upscaled(
                page, project_id, media, upscale, remaining, out=out, overwrite=overwrite,
                stamp=now(), stem=stem)
            spent = (spent + upscale_spent
                     if spent is not None and upscale_spent is not None else None)
    if upscale is None:
        try:
            files, saved_notes = await _save_all(kind, media, out=out, overwrite=overwrite,
                                                 downloader=downloader, stamp=now(),
                                                 project_url=project_url, stem=stem)
        except AIStudioError as exc:
            if free is not None:  # the run's notes must not be lost with the download
                exc.hint = _with_note(exc.hint, "; ".join(warnings))
            raise
    warnings += saved_notes
    return {"status": "done", "files": files, "credits_spent": spent, "credits_left": after,
            "model": model_id, "project": project_id, **source,
            **({"warnings": warnings} if warnings else {})}


def _listed_done(media: Any) -> bool:
    """A finished image in the project list: status 3, or (live 2026-11-23, a ShardX profile) a
    record with no status at all but a size. A running image's record carries 1 or 2."""
    return media.status == 3 or (media.status is None and bool(media.size))


async def _made_in_project(page: Any, project_id: str, known: set[str],
                           since: float) -> list[Generated]:
    """Images that appeared in the project during a free run, all finished: what it made when
    its reply never reached aistudio (live, 2026-11-02: Flow said "I've generated the image" and
    the image was there; Chrome can drop a reply's body). Empty while any is still running."""
    for _ in range(FOUND_READS):
        contents = await page.contents(project_id)
        new = [m for m in contents.media
               if m.media_id not in known and _media_kind(m) == "image"
               and m.created is not None and m.created >= since - FOUND_SLACK_S]
        if new and all(_listed_done(m) for m in new):
            return [Generated(m.media_id, "success", "image", None, None) for m in new]
    return []


FREE_YES = "yes"  # the reply Flow's plain-text question waits for (live 2026-12-04)


def _chat_ask_problem(asked: Any, wanted: Defaults) -> str | None:
    """Why a chat question for an image request must not be answered yes."""
    if asked.kind != "image":
        return f"it plans {asked.kind} generation for an image request"
    if asked.count != wanted.count:
        return f"it plans {asked.count} images, not {wanted.count}"
    if asked.model is not None and asked.model.removeprefix("🍌").strip() != wanted.model:
        return f"it plans {asked.model}, not {wanted.model}"
    if asked.aspect is not None and asked.aspect != wanted.aspect:
        return f"it plans {asked.aspect}, not {wanted.aspect}"
    return None


async def _say_yes_to_free(page: Any, turn: Any, wanted: Defaults) -> Any:
    """Answer Flow's plain-text "will cost 0 credits (Free). Do you want to proceed?" with yes,
    only when it plans what was asked for, and follow the generation that the yes starts. The
    yes carries no attachments, so the asked turn's are kept for the checks after."""
    problem = _chat_ask_problem(turn.chat_ask, wanted)
    if problem is not None:
        waiting = await _reject_noting(page, expect=False)  # answers "no" in the chat
        raise AgentReplyError(f"Flow asked before a free generation, but {problem}: "
                              f"{turn.text[-400:]}",
                              hint=_with_note("aistudio answered no, so nothing was generated or "
                                              "spent; rephrase the prompt or set --count/--aspect, "
                                              "then re-run", waiting))
    answered = await page.submit_for_quote(FREE_YES, expect_generation=True,
                                           timeout_s=FREE_REPLY_TIMEOUT_S)
    if answered.chat_ask is not None or answered.quote is not None:
        waiting = await _reject_noting(page, expect=answered.quote is not None)
        raise AgentReplyError(f"Flow asked again after aistudio said yes: {answered.text[-400:]}",
                              hint=_with_note("nothing more was answered; check the chat in Flow",
                                              waiting))
    return dataclasses.replace(answered, media=turn.media, characters=turn.characters)


async def _free_run(page: Any, turn: Any, kind: str, count: int, flow_model: Any,
                    aspect: str | None, attached_ids: list[str], character_ids: list[str], *,
                    needs_link: bool = True,
                    ) -> tuple[list[Any], list[str]]:
    """What Flow made without asking: the media with links, and notes. Credits are read later,
    after the settings are restored (reading them leaves the project page)."""
    notes = ["Flow generated without asking (free model), so there was no quote to check"]
    made = [g for g in turn.generated if g.status == "success" and g.kind == kind]
    if not made:
        reported = ", ".join(f"{g.media_id} ({g.kind}, {g.status or 'unknown'})"
                             for g in turn.generated)
        raise AgentReplyError(f"Flow made no {kind}; it reported {reported}",
                              hint="check the project in Flow before re-running")
    notes += [f"Flow also made {g.media_id}, a {g.kind}, which was not downloaded"
              for g in turn.generated if g.status == "success" and g.kind != kind]
    notes += [f"Flow reported {g.media_id} as {g.status or 'unknown'}, not made"
              for g in turn.generated if g.status != "success"]
    if len(made) != count:
        notes.append(f"Flow made {len(made)} {kind}(s), not {count}")
    if any(g.model is None for g in made):
        notes.append("Flow did not name the model it used; it was not checked")
    if flow_model is not None:
        notes += [f"Flow used {g.model}, not {flow_model.label}"
                  for g in made if g.model and g.model != flow_model.label]
    if aspect is not None:
        notes += [f"Flow made {g.aspect}, not {aspect}"
                  for g in made if g.aspect and g.aspect != aspect]
    if list(dict.fromkeys(turn.media)) != list(dict.fromkeys(attached_ids)):
        notes.append(f"Flow's request carried media {list(turn.media) or 'none'}, not "
                     f"{attached_ids or 'none'}")
    if set(turn.characters) != set(character_ids):
        notes.append(f"Flow's request carried characters {sorted(turn.characters) or 'none'}, "
                     f"not {sorted(character_ids) or 'none'}")
    if not needs_link:
        return made, notes
    media = []
    for generated in made:
        try:
            found = await page.media_details(generated.media_id)
        except Exception:  # noqa: BLE001 - it exists in Flow; name it, never fail the run
            found = None
        if found is None or not (found.video_url if kind == "video" else found.image_url):
            notes.append(f"no link yet for {generated.media_id}; download it with: "
                         f"aistudio flow download {generated.media_id}")
        else:
            media.append(found)
    return media, notes


def _free_charge(before: int | None, after: int | None) -> tuple[int | None, list[str]]:
    if before is None:  # already noted when the run started
        return None, ["the charge was not verified"]
    if after is None:
        return None, ["could not read Flow credits after the run; the charge was not verified"]
    spent = before - after
    return spent, ([f"credits fell by {spent} during this run, which Flow did not quote"]
                   if spent else [])


_MEDIA_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def _attachments(start_frame: str | None, end_frame: str | None, ingredients: list[str],
                 i_have_rights: bool) -> list[tuple[str, Path | str]]:
    """(role, local path or media id) in attach order; local files need --i-have-rights."""
    wanted = [("start frame", start_frame), ("end frame", end_frame)]
    wanted += [("ingredient", value) for value in ingredients]
    out: list[tuple[str, Path | str]] = []
    for role, value in wanted:
        if value is None:
            continue
        path = Path(value).expanduser()
        if path.is_file():
            if path.suffix.lower() not in _IMAGE_SUFFIXES:
                raise ValidationError(f"{path} is not an image (.jpg, .png or .webp)")
            if not i_have_rights:
                raise ValidationError(
                    f"uploading {path.name} needs your confirmation that you have the rights to it",
                    hint="pass --i-have-rights if you have the necessary rights to this file; "
                         "nothing was uploaded")
            out.append((role, path))
        elif _MEDIA_ID.match(value.strip()):
            out.append((role, value.strip()))
        else:
            raise ValidationError(f"{value!r} is neither an image file nor a Flow media id",
                                  hint='see "aistudio flow media" for media ids')
    return out


def _attachment_titles(contents: ProjectContents | None,
                       attachments: list[tuple[str, Path | str]]) -> tuple[list[str], set[str]]:
    """The grid titles to attach by, checked before anything is uploaded or sent: attach works
    by title, so each title must name exactly one media in the project."""
    if not attachments or contents is None:
        return [], set()
    hidden = {c.media_id for c in contents.characters}  # characters' images: copies, no tile
    by_title: dict[str, list[str]] = {}
    for media_id, title in contents.titles.items():
        if media_id not in hidden:
            by_title.setdefault(title, []).append(media_id)
    titles = []
    for _, value in attachments:
        if isinstance(value, Path):
            existing = by_title.get(value.name)
            if existing:
                raise ValidationError(f"{value.name} is already in this Flow project",
                                      hint=f"pass its media id instead: {', '.join(existing)}; "
                                           "nothing was uploaded")
            titles.append(value.name)
            continue
        owner = next((c for c in contents.characters if c.media_id == value), None)
        if owner is not None:
            raise ValidationError(f"{value} is the image of character {owner.name or owner.id!r}",
                                  hint=f'use --character "{owner.name or owner.id}" instead; '
                                       f'nothing was sent')
        grid_title = contents.titles.get(value)
        if grid_title is None:
            raise NotFoundError(f"no media {value} in this Flow project",
                                hint='see "aistudio flow media"; nothing was sent')
        if len(by_title.get(grid_title, [])) > 1:
            raise ValidationError(f"several media share the same title {grid_title!r}",
                                  hint="rename one in Flow so aistudio can attach the right one; "
                                       "nothing was sent")
        titles.append(grid_title)
    return titles, set(contents.titles) | {m.media_id for m in contents.media}


async def _restore_defaults(page: Any, project_id: str, kind: str, previous: Defaults) -> str:
    """Put the person's Flow settings back; a note when that fails. After a long wait the page
    can refuse to save (live), so a freshly loaded project is tried once more."""
    reasons: list[str] = []
    for attempt in range(2):
        try:
            if attempt:
                await page.open_project(project_id)
            await page.apply_defaults(kind, previous)
            # the first failure's cause is still unexplained (findings): keep it visible
            return (f"Flow's {kind} settings were restored on a second try (first attempt: "
                    f"{reasons[0]})") if reasons else ""
        except Exception as exc:  # noqa: BLE001 - restoring must never hide the run's outcome
            reason = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            if reason not in reasons:
                reasons.append(reason)
    return (f"could not restore Flow's {kind} defaults ({previous.model}, {previous.aspect}, "
            f"x{previous.count}): {'; '.join(reasons)}; set them in Flow's settings")


_STILL_WAITING = "Flow's request may still be waiting: press Reject on it in Flow, never Approve"


async def _reject_noting(page: Any, *, expect: bool = True) -> str:
    """Reject Flow's waiting request(s). The note is empty only when one was pressed, or none
    was expected; otherwise the person must check Flow's chat."""
    try:
        pressed = await page.reject(expect=expect)
    except BrowserError:
        return _STILL_WAITING
    return _STILL_WAITING if expect and not pressed else ""


def _with_note(hint: str | None, note: str) -> str | None:
    """A hint with a note appended ("a; b"), never starting with the separator."""
    return "; ".join(part for part in (hint, note) if part) or None


_NAME_MAX = 100
_HINT_TEXT_MAX = 200  # longer texts are not repeated inside a suggested command
UNTITLED = "Untitled character"  # Flow's name for a character made from a description
_FINISHED = 3
_CLIP = re.compile(r"^(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
                   r"(?:@(?P<start>\d+)-(?P<end>\d+))?$")


def _name(value: str) -> str:
    name = " ".join(value.split())
    if not name or len(name) > _NAME_MAX:
        raise ValidationError(f"a character name needs 1 to {_NAME_MAX} characters")
    return name


def _key(name: str) -> str:
    """How names are compared: spaces collapsed (as Flow's panel matches them), any case."""
    return " ".join(name.split()).casefold()


def _free_name(contents: ProjectContents, name: str, *, keep: str | None = None) -> None:
    """Names are unique per project (case-insensitively): Flow attaches characters by name."""
    taken = [c for c in contents.characters if _key(c.name) == _key(name) and c.id != keep]
    if taken:
        raise ValidationError(f"character {taken[0].id} is already named {taken[0].name!r}",
                              hint="choose another name; --character picks characters by name")


def _characters(contents: ProjectContents, wanted: list[str]) -> list[FlowCharacter]:
    """Characters by id or name, checked before anything is sent: each must have an image and
    a name no other character shares (the + panel lists them by name only)."""
    out = []
    for value in wanted:
        value = " ".join(value.split())
        found = ([c for c in contents.characters if c.id == value]
                 or [c for c in contents.characters if _key(c.name) == _key(value)])
        if not found:
            raise NotFoundError(f"no character {value!r} in this Flow project",
                                hint='see "aistudio flow character list"; nothing was sent')
        same = [c for c in contents.characters if _key(c.name) == _key(found[0].name)]
        if len(same) > 1:
            raise ValidationError(
                f"{len(same)} characters are named {found[0].name!r}",
                hint=f'Flow attaches characters by name: rename one with "aistudio flow '
                     f'character rename {same[0].id} NEW-NAME"; nothing was sent')
        if not found[0].name.strip():  # Flow's panel picks characters by name
            raise ValidationError(f"character {found[0].id} has no name",
                                  hint=f'name it first: aistudio flow character rename '
                                       f'{found[0].id} NAME; nothing was sent')
        if found[0].media_id is None:
            raise ValidationError(f"character {found[0].name!r} has no image yet",
                                  hint="finish it in Flow first; nothing was sent")
        if found[0] not in out:
            out.append(found[0])
    return out


def _spent(exc: Exception, media_ids: list[str], project_id: str, *, about: str | None = None,
           paid: bool = True) -> AIStudioError:
    """An error after Approve or Start: credits may be spent, so name the media (and what they
    were for) and forbid a re-run."""
    made = ", ".join(media_ids) or "(not seen yet)"
    lead = "credits may have been spent: Flow made" if paid else "Flow may have made"
    note = (f"{lead} media {made}{f' ({about})' if about else ''} in "
            f"{PROJECT_URL.format(id=project_id)}; do not re-run, check the project in Flow")
    if isinstance(exc, AIStudioError):
        exc.hint = note
        return exc
    return ServerError(f"Flow job interrupted: {type(exc).__name__}: {exc}", hint=note)


def _iso(epoch: int | None) -> str | None:
    return (datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if epoch else None)


def _media_kind(media: Any) -> str:
    """Flow's project list carries no links (live), so judge by length and model too."""
    if getattr(media, "audio", False):  # a voice sample (live: it was listed as an image)
        return "audio"
    veo = bool(media.model_key) and "veo" in media.model_key
    return "video" if media.video_url or media.seconds or veo else "image"


async def flow_projects(profile: Profile, *, visible: bool = False,
                        browser: Callable[..., Any] = open_browser,
                        page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        projects = await page_factory(ui).projects()
    return {"projects": [{"id": p.id, "title": p.title, "created": _iso(p.created)}
                         for p in projects], "count": len(projects)}


TITLE_CHECKS = 3  # reads of the project list before a new project's title counts as lost


async def flow_create_project(profile: Profile, title: str, *, visible: bool = False,
                              browser: Callable[..., Any] = open_browser,
                              page_factory: Callable[[Any], Any] = FlowPage,
                              settle_s: float = 2.0) -> dict[str, Any]:
    """Make a new Flow project called TITLE (always a new one; free). The title is read back
    from Flow's project list before the tab closes: closing right after Enter could drop the
    rename, most likely over a remote browser's slower link."""
    title = " ".join(title.split())  # Flow's title box is one line
    if not title:
        raise ValidationError("a project title cannot be empty",
                              hint="pass a title, e.g. aistudio flow project create 'My film'")
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await page.create_project(title)
        url = PROJECT_URL.format(id=project_id)
        for _ in range(TITLE_CHECKS):
            await asyncio.sleep(settle_s)
            shown = {p.id: p.title for p in await page.projects()}
            if shown.get(project_id) == title:
                break
        else:
            raise BrowserError(
                f"Flow made project {project_id} but did not keep the title {title!r}",
                hint=f"rename it in Flow ({url}); running the command again makes another "
                     "project")
    return {"id": project_id, "title": title, "url": url}


async def flow_media(profile: Profile, *, project: str | None = None, kind: str | None = None,
                     visible: bool = False, browser: Callable[..., Any] = open_browser,
                     page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    project_id = _project_id(project) if project else None
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
    items = [{"media_id": m.media_id, "title": contents.titles.get(m.media_id),
              "prompt": m.prompt,
              "kind": _media_kind(m),
              "status": {None: "ready", 1: "running", 2: "running", 3: "done"}.get(
                  m.status, f"status:{m.status}"),
              "model": m.model_key, "seconds": m.seconds, "created": _iso(m.created)}
             for m in contents.media]
    if kind:
        items = [item for item in items if item["kind"] == kind]
    return {"media": items, "count": len(items), "project": project_id}


async def _listed_media(page: Any, project_id: str, media_id: str) -> Any:
    contents = await page.contents(project_id)
    listed = next((m for m in contents.media if m.media_id == media_id), None)
    if listed is None:
        raise NotFoundError(f"no media {media_id} in this Flow project",
                            hint='see "aistudio flow media"')
    return listed


async def _original_media(page: Any, listed: Any, kind: str) -> Any:
    found = await page.media_details(listed.media_id) or listed  # the list has no links
    if not (found.video_url if kind == "video" else found.image_url):
        raise ValidationError(f"media {listed.media_id} has no download yet (still running or "
                              "failed)", hint="check it in Flow, then retry")
    return found


async def flow_download(profile: Profile, media_id: str, *, project: str | None = None,
                        out: Path | None = None, overwrite: bool = False, visible: bool = False,
                        upscale: str | None = None, max_credits: int | None = None,
                        browser: Callable[..., Any] = open_browser,
                        downloader: Callable[[str], Any] = download_signed,
                        now: Callable[[], datetime] = datetime.now,
                        page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    check_upscale("image", upscale, max_credits)
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        listed = await _listed_media(page, project_id, media_id)
        kind = _media_kind(listed)
        if kind == "audio":
            raise ValidationError(f"media {media_id} is a voice sample (audio); aistudio "
                                  "downloads images and videos",
                                  hint="play it on a character's page in Flow")
        if upscale is not None:
            check_upscale(kind, upscale, max_credits)
            if listed.status is not None and listed.status != 3:
                raise ValidationError(f"image {media_id} has no download yet (running or failed)",
                                      hint="check it in Flow, then retry")
            files, warnings, spent, left = await _save_upscaled(
                page, project_id, [listed], upscale, max_credits, out=out, overwrite=overwrite,
                stamp=now())
            return {"status": "done", "files": files, "project": project_id,
                    "credits_spent": spent, "credits_left": left,
                    **({"warnings": warnings} if warnings else {})}
        found = await _original_media(page, listed, kind)
    files, warnings = await _save_all(kind, [found], out=out, overwrite=overwrite,
                                      downloader=downloader, stamp=now(),
                                      project_url=PROJECT_URL.format(id=project_id))
    return {"files": files, "project": project_id, **({"warnings": warnings} if warnings else {})}


def _cost_warning(before: int | None, after: int | None, price: int,
                  source: str | None = None) -> tuple[int, list[str]]:
    """The charge and a note when it cannot be checked or is not the price. ``source`` names
    where the price came from (default: aistudio's table)."""
    where = source or "aistudio's table"
    if before is None or after is None:
        return price, [f"could not read Flow credits around the run; the charge ({where} "
                       f"{price}) was not verified"]
    spent = before - after
    note = ([f"credits fell by {spent} during this run; {where} says {price}"]
            if spent != price else [])
    return spent, note


async def _credits_before(page: Any) -> int | None:
    """Credits before a run, or None: only used to report a charge, so it never fails a run."""
    try:
        return await page.credits()
    except Exception:  # noqa: BLE001 - e.g. a changed account menu
        return None


_FLOW_REASONS = {  # Flow's failure codes, in words (live)
    "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED":
        "Flow's filter for real or famous people blocked it: a face looked like a real person's",
    "FLOW_SHOWED_FAILED":
        "Flow showed \"Failed – Something went wrong\" with no reason aistudio could read (its "
        "chat may blame high demand; on 2026-11-02 the same clip's earlier failures were the "
        "filter for real or famous people)",
}


def _failed(failed: list[Any], before: int | None, after: int | None) -> GenerationFailedError:
    """Flow failed the job it started (status 4): say why, and what was charged."""
    codes = list(dict.fromkeys(m.error or "no reason given" for m in failed))
    reasons = "; ".join(_FLOW_REASONS.get(c, c) for c in codes)
    if before is not None and after is not None:
        charged = ("nothing was charged" if before == after
                   else f"credits went from {before} to {after}")
    else:
        charged = "credits were not verified: check them with aistudio flow credits"
    hint = f"{charged}; change the prompt or the images before trying again"
    if "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED" in codes:
        hint += (" (a close, front-facing realistic face trips it more often: try a wider shot "
                 "or another reference image)")
    ids = ", ".join(m.media_id for m in failed)
    return GenerationFailedError(f"Flow failed {ids}: {reasons}", hint=hint)


async def _credits_after(page: Any, fallback: int | None) -> tuple[int | None, list[str]]:
    """Credits after a spend; never raises, so a paid result is never turned into "re-run"."""
    try:
        return await page.credits(), []
    except Exception:  # noqa: BLE001 - the run already spent; report, don't fail
        source = f"Flow's own reply ({fallback})" if fallback is not None else "nothing"
        return fallback, [f"could not read Flow credits after the run; the charge was not "
                          f"verified (using {source})"]


async def flow_extend(profile: Profile, media_id: str, prompt: str, *,
                      max_credits: int | None = None, project: str | None = None,
                      duration: int | None = None,
                      out: Path | None = None, overwrite: bool = False, timeout_s: float = 600.0,
                      visible: bool = False, browser: Callable[..., Any] = open_browser,
                      downloader: Callable[[str], Any] = download_signed,
                      now: Callable[[], datetime] = datetime.now,
                      page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Extend a clip by one clip. Flow's current Extend (Omni, from the clip's "+") shows its own
    cost before Start: that quote is read from the page and checked against ``max_credits``; a
    run without a budget only quotes. The old Veo Extend ("Extend (Veo 3.1 - Lite)" in the menu)
    is still handled as a direct spend, priced from aistudio's table."""
    prompt = " ".join(prompt.split())
    if not prompt:
        raise ValidationError("nothing to extend with: the prompt is empty")
    if duration is not None and not EXTEND_MIN_S <= duration <= EXTEND_MAX_S:
        raise ValidationError(f"--duration {duration} is outside Flow's Extend range "
                              f"({EXTEND_MIN_S} to {EXTEND_MAX_S} seconds)")
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        before = await _credits_before(page)  # reporting only: a failed read never blocks
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        source = next((m for m in contents.media if m.media_id == media_id), None)
        if source is None:
            raise NotFoundError(f"no media {media_id} in this Flow project",
                                hint='see "aistudio flow media"')
        if _media_kind(source) != "video" or source.status != 3:
            raise ValidationError(f"media {media_id} is not a finished video")
        holder = _scene_ending_with(contents, media_id)
        if media_id not in contents.workflows and holder is not None:
            # an extension: it has no editor of its own, so extend its scene's last clip (live)
            label = await page.extend_label_in_scene(project_id, holder.id, source.prompt,
                                                     clips=len(holder.clips))
        else:
            workflow_id = await _workflow_of(page, contents, media_id)
            label = await page.extend_label(project_id, workflow_id)  # opens that exact clip
        quote = None
        if label is None:  # Omni Extend: Flow shows the length and the cost before Start
            quote = await page.extend_quote(duration)
            label = quote.model
            price = quote.credits
            if max_credits is None:
                return {"status": "quoted", "credits": quote.credits, "seconds": quote.seconds,
                        "model": label_to_id(label) if label else None,
                        "quote_source": "page", "source": media_id, "project": project_id}
            if price > max_credits:
                raise OverBudgetError(f"Flow quotes {price} credits for a {quote.seconds}-second "
                                      f"extension, over --max-credits {max_credits}",
                                      hint="nothing was spent; raise --max-credits or pass a "
                                           "shorter --duration")
        else:
            if duration is not None:
                raise ValidationError(f"this clip offers the old Extend ({label}), which has no "
                                      "length to choose; nothing was sent",
                                      hint="drop --duration")
            price = check_direct_spend("extend", label, max_credits)  # refuses before any spend
        known = {m.media_id for m in contents.media} | set(contents.titles) | {media_id}
        try:
            if quote is not None:
                outcome = await page.extend_omni(prompt, quote, timeout_s=timeout_s, known=known)
            else:
                outcome = await page.extend(prompt, timeout_s=timeout_s)
        except Exception as exc:
            if not page.started:  # a check before Start: its own "nothing was spent" stands
                raise
            raise _spent(exc, page.paid_media, project_id) from exc  # Start may have spent
        after, read_notes = await _credits_after(page, outcome.credits_left)
        new_ids = page.paid_media or [m.media_id for m in outcome.media]
        scene_id = await _scene_holding(page, project_id, new_ids)
    if outcome.failed and not outcome.media:
        raise _failed(outcome.failed, before, after)
    spent, warnings = _cost_warning(before, after, price, "Flow's quote" if quote else None)
    warnings = read_notes + warnings
    if scene_id is None:
        warnings.append('Flow had not listed the extension\'s scene yet; find it with '
                        '"aistudio flow scene list"')
    project_url = PROJECT_URL.format(id=project_id)
    if outcome.timed_out:
        return {"status": "timeout",
                "media_ids": page.paid_media or [m.media_id for m in outcome.media],
                "project_url": project_url, "credits_spent": spent,
                **({"warnings": warnings} if warnings else {})}
    files, saved_notes = await _save_all("video", outcome.media, out=out, overwrite=overwrite,
                                         downloader=downloader, stamp=now(),
                                         project_url=project_url)
    warnings += saved_notes
    return {"status": "done", "files": files, "credits_spent": spent, "credits_left": after,
            "model": label_to_id(label) if label else None, "scene_id": scene_id,
            "source": media_id, "project": project_id,
            **({"seconds": quote.seconds, "quote_credits": quote.credits,
                "quote_source": "page"} if quote else {}),
            **({"warnings": warnings} if warnings else {})}


async def flow_edit(profile: Profile, media_id: str, text: str, *,
                    max_credits: int | None = None, project: str | None = None,
                    out: Path | None = None, overwrite: bool = False, timeout_s: float = 600.0,
                    visible: bool = False, browser: Callable[..., Any] = open_browser,
                    downloader: Callable[[str], Any] = download_signed,
                    now: Callable[[], datetime] = datetime.now,
                    page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Edit a clip with the editor's box (Omni; a direct spend priced from the table)."""
    text = " ".join(text.split())
    if not text:
        raise ValidationError("nothing to do: the edit instruction is empty")
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        before = await _credits_before(page)  # reporting only: a failed read never blocks
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        source = next((m for m in contents.media if m.media_id == media_id), None)
        if source is None:
            raise NotFoundError(f"no media {media_id} in this Flow project",
                                hint='see "aistudio flow media"')
        if _media_kind(source) != "video" or source.status != 3:
            raise ValidationError(f"media {media_id} is not a finished video")
        if source.seconds != EDIT_MEASURED_SECONDS:
            length = (f"a {source.seconds}-second clip" if source.seconds
                      else "a clip of unknown length")
            raise ValidationError(f"aistudio has no measured price for editing {length}",
                                  hint=f"only {EDIT_MEASURED_SECONDS}-second clips are measured; "
                                       "nothing was spent")
        if source.model_key not in EDIT_MEASURED_SOURCES:
            raise ValidationError(f"aistudio has no measured price for editing "
                                  f"{f'a {source.model_key}' if source.model_key else 'an unknown'}"
                                  f" clip",
                                  hint="only Veo 3.1 Lite clips are measured (24 credits); "
                                       "nothing was spent")
        workflow_id = await _workflow_of(page, contents, media_id)
        label = await page.edit_label(project_id, workflow_id)  # opens that exact clip
        price = check_direct_spend("edit", label, max_credits)  # refuses before any spend
        known = {m.media_id for m in contents.media} | set(contents.titles) | {media_id}
        try:
            outcome = await page.edit(text, timeout_s=timeout_s, known=known)
        except Exception as exc:
            if not page.started:  # a check before Start: its own "nothing was spent" stands
                raise
            raise _spent(exc, page.paid_media, project_id,  # Start may have spent
                         about=f"editing {media_id}") from exc
        after, read_notes = await _credits_after(page, outcome.credits_left)
    if outcome.failed and not outcome.media:
        raise _failed(outcome.failed, before, after)
    spent, warnings = _cost_warning(before, after, price)
    warnings = read_notes + warnings
    project_url = PROJECT_URL.format(id=project_id)
    if outcome.timed_out:
        return {"status": "timeout",
                "media_ids": page.paid_media or [m.media_id for m in outcome.media],
                "project_url": project_url, "credits_spent": spent,
                **({"warnings": warnings} if warnings else {})}
    files, saved_notes = await _save_all("video", outcome.media, out=out, overwrite=overwrite,
                                         downloader=downloader, stamp=now(),
                                         project_url=project_url)
    warnings += saved_notes
    return {"status": "done", "files": files, "credits_spent": spent, "credits_left": after,
            "model": label_to_id(label), "source": media_id, "project": project_id,
            **({"warnings": warnings} if warnings else {})}


async def flow_frame(profile: Profile, media_id: str, *, at: float | None = None,
                     project: str | None = None, out: Path | None = None,
                     overwrite: bool = False, visible: bool = False,
                     browser: Callable[..., Any] = open_browser,
                     downloader: Callable[[str], Any] = download_signed,
                     now: Callable[[], datetime] = datetime.now,
                     page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Save one frame of a clip as a new image in its project (Flow's Save frame; free): the
    last frame, or the one nearest ``at`` seconds into the clip."""
    if at is not None and at < 0:
        raise ValidationError(f"--at {at:g} is before the clip's start; nothing was saved")
    project_id = _project_id(project) if project else None
    if out is not None:
        _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        before = await _credits_before(page)  # reporting only: a failed read never blocks
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        source = next((m for m in contents.media if m.media_id == media_id), None)
        if source is None:
            raise NotFoundError(f"no media {media_id} in this Flow project",
                                hint='see "aistudio flow media"')
        if _media_kind(source) != "video" or source.status != 3:
            raise ValidationError(f"media {media_id} is not a finished video")
        holder = next((s for s in contents.scenes
                       if any(c.media_id == media_id for c in s.clips)), None)
        if media_id not in contents.workflows and holder is not None:
            # an extension: its own editor is empty (live), its scene has the player
            index = next(i for i, c in enumerate(holder.clips) if c.media_id == media_id)
            shown = holder.clips[index]
            _check_at(at, shown.start, shown.end)
            await page.open_frames(project_id, f"scene/{holder.id}", clips=len(holder.clips))
            frame, timecode = await page.seek_frame(index, at, trim_start=shown.start)
        else:
            _check_at(at, 0, source.seconds)
            workflow_id = await _workflow_of(page, contents, media_id)
            await page.open_frames(project_id, f"edit/{workflow_id}", clips=1)
            frame, timecode = await page.seek_frame(0, at)
        frame_id = await page.save_frame()
        after = await _credits_before(page)  # never raises: the frame is already saved
        saved = await page.media_details(frame_id) if out is not None else None
    warnings: list[str] = []
    if before is None or after is None:
        spent = None
        warnings.append("could not read Flow credits around the save; Save frame was free when "
                        "measured")
    else:
        spent = before - after
        if spent:
            warnings.append(f"credits fell by {spent} during this run; Save frame was free when "
                            "measured")
    project_url = PROJECT_URL.format(id=project_id)
    files: list[dict[str, Any]] = []
    if out is not None:
        if saved is None:
            raise BrowserError(f"Flow did not return the saved frame {frame_id}",
                               hint=f"it is in {project_url}; download it with "
                                    f'"aistudio flow download {frame_id}"')
        files, saved_notes = await _save_all("image", [saved], out=out, overwrite=overwrite,
                                             downloader=downloader, stamp=now(),
                                             project_url=project_url)
        warnings += saved_notes
    return {"status": "done", "media_id": frame_id, "source": media_id,
            "at": round(frame / 24, 3), "timecode": timecode, "project": project_id,
            **({"files": files} if files else {}), "credits_spent": spent,
            "credits_left": after, **({"warnings": warnings} if warnings else {})}


def _check_at(at: float | None, start: int, end: int | None) -> None:
    """A time the clip shows (a scene shows a clip from its trim start); the player checks the
    exact frames again."""
    if at is not None and end is not None and not start <= at < end:
        raise ValidationError(f"--at {at:g} is outside the clip ({start}-{end} s); nothing was "
                              "saved")


async def flow_character(profile: Profile, name: str, description: str | None = None, *,
                         photo: str | None = None, i_have_rights: bool = False,
                         personality: str | None = None, model: str | None = None,
                         max_credits: int | None = None, project: str | None = None,
                         out: Path | None = None, overwrite: bool = False, visible: bool = False,
                         browser: Callable[..., Any] = open_browser,
                         downloader: Callable[[str], Any] = download_signed,
                         now: Callable[[], datetime] = datetime.now,
                         page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Create a named character from a description (direct spend, priced from aistudio's table)
    or from a photo (free: Flow links the photo, nothing is generated)."""
    name = _name(name)
    description = " ".join((description or "").split()) or None
    if (description is None) == (photo is None):
        raise ValidationError("give the character a DESCRIPTION or a --photo (exactly one)")
    chosen_model = CHARACTER_MODELS.get(model.strip().lower()) if model else None
    if model and chosen_model is None:
        raise ValidationError(f"{model!r} is not a character model",
                              hint=f"choose one of: {', '.join(CHARACTER_MODELS)}")
    if chosen_model is not None and photo is not None:
        raise ValidationError("-m applies to a character made from a DESCRIPTION; a --photo "
                              "makes no image")
    source = (_attachments(None, None, [photo], i_have_rights)[0][1]
              if photo is not None else None)
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        before = await _credits_before(page)  # reporting only: a failed read never blocks
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        _free_name(contents, name)
        model, notes = None, []
        if source is not None:
            price = 0  # measured: linking a photo generates nothing
            media_id = await _photo_id(page, contents, source)
            cid, stored = await page.create_character_record(project_id, name)
            if stored != name:
                notes.append(f"Flow stored the name {stored!r}, not {name!r}")
                name = stored
            try:
                image_id = await page.link_photo(project_id, cid, media_id)
            except Exception as exc:  # the named character exists now
                raise _character_made(exc, cid, name) from exc
            try:
                image = await page.media_details(image_id)
            except Exception:  # noqa: BLE001 - the character is complete; only the link is missing
                image = None
            media = [image] if image is not None else []
            if image is None:
                notes.append(f"Flow gave no link for the character's image {image_id}; "
                             f"download it with: aistudio flow download {image_id}")
        else:
            model = await page.open_character(project_id)
            if chosen_model is not None and model != chosen_model:
                await page.choose_character_model(chosen_model)
                model = chosen_model
            price = check_direct_spend("character", model, max_credits)  # before any spend
            try:
                outcome = await page.start_character(description or "")
            except Exception as exc:
                if not page.started:  # a check before Start: nothing was made
                    raise
                made = page.paid_media[0] if page.paid_media else None  # Start may have made it
                raise _character_made(exc, made, name) from exc
            cid, media = outcome.character_id, outcome.media
            image_id = media[0].media_id if media else None
            if cid is None:
                notes.append(f'Flow did not report the new character\'s id, so it is still '
                             f'"Untitled character"; find it with "aistudio flow character list" '
                             f'and rename it to "{name}"')
                name = UNTITLED
            else:
                try:
                    await page.rename_character(project_id, cid, name)
                except Exception:  # noqa: BLE001 - the character exists; never invite a re-run
                    notes.append(f"Flow kept the name \"Untitled character\"; rename it with: "
                                 f"aistudio flow character rename {cid} {shlex.quote(name)}")
                    name = UNTITLED
        personality = personality.strip() if personality is not None else None
        if personality and cid is None:  # nothing to attach it to: say so, never claim it
            notes.append("the personality was not saved (no character id); set it with: "
                         "aistudio flow character personality <id> -- TEXT")
            personality = None
        if personality and cid is not None:
            try:
                await page.set_personality(project_id, cid, personality)
            except Exception:  # noqa: BLE001 - the character exists; never invite a re-run
                again = (shlex.quote(personality) if len(personality) <= _HINT_TEXT_MAX
                         else "TEXT")
                notes.append(f"Flow did not save the personality; set it with: aistudio flow "
                             f"character personality {cid} -- {again}")
                personality = None
        after, read_notes = await _credits_after(page, None)
    spent, warnings = _cost_warning(before, after, price)
    warnings = read_notes + warnings + notes
    try:
        files, saved_notes = await _save_all("image", media, out=out, overwrite=overwrite,
                                             downloader=downloader, stamp=now(),
                                             project_url=PROJECT_URL.format(id=project_id))
    except Exception as exc:
        raise _character_made(exc, cid, name) from exc
    warnings += saved_notes
    return {"status": "done", "character_id": cid, "name": name, "media_id": image_id,
            **({"personality": personality} if personality else {}), "files": files,
            "credits_spent": spent, "credits_left": after,
            **({"model": label_to_id(model)} if model else {}), "project": project_id,
            **({"warnings": warnings} if warnings else {})}


async def _photo_id(page: Any, contents: ProjectContents, source: Path | str) -> str:
    """The project image to link: an existing media id, or a local file uploaded now."""
    if isinstance(source, Path):  # --i-have-rights was checked before Chrome opened
        _attachment_titles(contents, [("photo", source)])  # refuses a file already uploaded
        known = set(contents.titles) | {m.media_id for m in contents.media}
        return await page.upload(source, known_ids=known)
    found = next((m for m in contents.media if m.media_id == source), None)
    if found is None:
        raise NotFoundError(f"no media {source} in this Flow project",
                            hint='see "aistudio flow media --type image"; nothing was made')
    if _media_kind(found) != "image":
        raise ValidationError(f"media {source} is not an image", hint="nothing was made")
    if found.status not in (None, _FINISHED):  # uploads carry no status; generated images 3
        raise ValidationError(f"image {source} is not finished (still running or failed)",
                              hint="nothing was made; check it in Flow")
    return source


def _character_made(exc: Exception, cid: str | None, name: str) -> AIStudioError:
    """An error once Flow holds the new character: name it, and forbid a re-run under another
    name (that would make a duplicate)."""
    note = (f"Flow created character {cid or '(id not seen)'} ({name!r}); do not re-run, see "
            f'"aistudio flow character list"')
    if not isinstance(exc, AIStudioError):
        return BrowserError(f"{type(exc).__name__}: {exc}", hint=note)
    exc.hint = f"{note} ({exc.hint})" if exc.hint else note
    return exc


async def _project_contents(profile: Profile, project: str | None, visible: bool,
                            browser: Callable[..., Any], page_factory: Callable[[Any], Any]
                            ) -> tuple[str, ProjectContents]:
    project_id = _project_id(project) if project else None
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        return project_id, await page.contents(project_id)


async def flow_characters(profile: Profile, *, project: str | None = None, visible: bool = False,
                          browser: Callable[..., Any] = open_browser,
                          page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    project_id, contents = await _project_contents(profile, project, visible, browser,
                                                   page_factory)
    items = [{"id": c.id, "name": c.name, "media_id": c.media_id, "created": _iso(c.created),
              "voice": _voice_item(contents, c.voice)}
             for c in contents.characters]
    return {"characters": items, "count": len(items), "project": project_id}


async def flow_rename_character(profile: Profile, character_id: str, name: str, *,
                                project: str | None = None, visible: bool = False,
                                browser: Callable[..., Any] = open_browser,
                                page_factory: Callable[[Any], Any] = FlowPage
                                ) -> dict[str, Any]:
    name = _name(name)
    project_id = _project_id(project) if project else None
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        if not any(c.id == character_id for c in contents.characters):
            raise NotFoundError(f"no character {character_id} in this Flow project",
                                hint='see "aistudio flow character list"')
        _free_name(contents, name, keep=character_id)
        await page.rename_character(project_id, character_id, name)
    return {"character_id": character_id, "name": name, "project": project_id}


async def flow_character_body(profile: Profile, character_id: str, prompt: str | None = None,
                              *, media_id: str | None = None, max_credits: int | None = None,
                              project: str | None = None, out: Path | None = None,
                              overwrite: bool = False, visible: bool = False,
                              browser: Callable[..., Any] = open_browser,
                              downloader: Callable[[str], Any] = download_signed,
                              now: Callable[[], datetime] = datetime.now,
                              page_factory: Callable[[Any], Any] = FlowPage,
                              sleep: Callable[[float], Any] = asyncio.sleep) -> dict[str, Any]:
    """A full-body image for a character ("Create body"): generated from ``prompt`` (a direct
    spend priced from the table), or, with ``media_id``, a project image added as the body
    ("Add from project"; free). Done only once Flow lists the image in the character's body
    slot."""
    prompt = " ".join((prompt or "").split())
    if bool(prompt) == bool(media_id):
        raise ValidationError("give either a body prompt or --media, not both" if prompt
                              else "nothing to make: the body prompt is empty",
                              hint="--media adds an image already in the project as the body")
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        if media_id:
            contents = await page.contents(project_id)
            character = _character(contents, character_id)
            if not any(m.media_id == media_id for m in contents.media):
                raise NotFoundError(f"no media {media_id} in this Flow project",
                                    hint='see "aistudio flow media --type image"')
            copy = await page.link_body(project_id, character_id, media_id)
            body = await _body_slot(page, project_id, character_id, None, sleep)
            return {"status": "done", "character_id": character_id, "media_id": copy,
                    "source_media_id": media_id, "body_workflow": body, "credits_spent": 0,
                    "project": project_id}
        before = await _credits_before(page)  # reporting only: a failed read never blocks
        contents = await page.contents(project_id)
        character = _character(contents, character_id)
        label = await page.open_body(project_id, character_id)
        price = check_direct_spend("body", label, max_credits)  # before any spend
        try:
            media = await page.start_body(prompt, character)
        except Exception as exc:
            if not page.started:  # a check before Start, or a request held back: nothing made
                raise
            raise _spent(exc, page.paid_media, project_id, paid=price > 0,
                         about=f"the body of character {character_id}") from exc
        after, read_notes = await _credits_after(page, None)
        body = await _body_slot(page, project_id, character_id, media[0], sleep)
    spent, warnings = _cost_warning(before, after, price)
    warnings = read_notes + warnings
    files, saved_notes = await _save_all("image", media, out=out, overwrite=overwrite,
                                         downloader=downloader, stamp=now(),
                                         project_url=PROJECT_URL.format(id=project_id))
    warnings += saved_notes
    return {"status": "done", "character_id": character_id, "files": files,
            "body_workflow": body, "credits_spent": spent, "credits_left": after,
            "model": label_to_id(label), "project": project_id,
            **({"warnings": warnings} if warnings else {})}


BODY_READS = 3  # Flow can list a new slot a moment after the image (reads 3 s apart)
BODY_READ_PAUSE_S = 3.0


def _character(contents: ProjectContents, character_id: str) -> FlowCharacter:
    found = next((c for c in contents.characters if c.id == character_id), None)
    if found is None:
        raise NotFoundError(f"no character {character_id} in this Flow project",
                            hint='see "aistudio flow character list"')
    return found


async def _body_slot(page: Any, project_id: str, character_id: str, made: Any,
                     sleep: Callable[[float], Any]) -> str:
    """Re-read the character until its body slot lists the new image's workflow (or, for a
    copy, any workflow); return that workflow. Raise when it never does: the run is not done
    while Flow's character page shows no body."""
    wanted = getattr(made, "workflow_id", None)
    body = None
    for attempt in range(BODY_READS):
        if attempt:
            await sleep(BODY_READ_PAUSE_S)
        character = _character(await page.contents(project_id), character_id)
        body = character.body_workflow
        if body and body != character.portrait_workflow and wanted in (None, body):
            return body
    what = f"image {made.media_id}" if made is not None else "the image"
    raise ServerError(f"Flow made {what} but did not put it in the body of character "
                      f"{character_id}" + (f" (its body slot is {body})" if body else ""),
                      hint=f"check the character's page in {PROJECT_URL.format(id=project_id)}"
                           + (f'; add it with "aistudio flow character body {character_id} '
                              f'--media {made.media_id}"' if made is not None else ""))


async def flow_set_personality(profile: Profile, character_id: str, text: str, *,
                               project: str | None = None, visible: bool = False,
                               browser: Callable[..., Any] = open_browser,
                               page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Set a character's personality notes (free). An empty text clears them."""
    text = text.strip()
    project_id = _project_id(project) if project else None
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        if not any(c.id == character_id for c in contents.characters):
            raise NotFoundError(f"no character {character_id} in this Flow project",
                                hint='see "aistudio flow character list"')
        await page.set_personality(project_id, character_id, text)
    return {"character_id": character_id, "personality": text, "project": project_id}


def _preset_item(voice: PresetVoice) -> dict[str, Any]:
    return {"name": voice.name, "kind": "preset", "gender": voice.gender, "style": voice.style,
            "pitch": voice.pitch}


def _custom_item(voice: FlowVoice) -> dict[str, Any]:
    return {"name": voice.name, "kind": "custom", "media_id": voice.media_id,
            "base": voice.base, "style": voice.style, "created": _iso(voice.created)}


def _voice_item(contents: ProjectContents, ref: str | None) -> dict[str, Any] | None:
    """A character's voice for output: a preset, a custom voice of the project, or unknown."""
    if ref is None:
        return None
    preset = preset_voice(ref)
    if preset is not None:
        return _preset_item(preset)
    custom = next((v for v in contents.voices if v.media_id == ref), None)
    return _custom_item(custom) if custom else {"name": None, "kind": "unknown", "ref": ref}


def _custom_voice(contents: ProjectContents, value: str) -> FlowVoice | None:
    """A custom voice of the project by media id, or by a name no other custom voice has."""
    by_id = [v for v in contents.voices if v.media_id == value]
    found = by_id or [v for v in contents.voices if _key(v.name) == _key(value)]
    if len(found) > 1:
        raise ValidationError(f"{len(found)} custom voices are named {found[0].name!r}",
                              hint="pass the media id of one instead (see "
                                   '"aistudio flow character voices"); nothing was changed')
    return found[0] if found else None


def _character_of(contents: ProjectContents, character_id: str) -> FlowCharacter:
    found = next((c for c in contents.characters if c.id == character_id), None)
    if found is None:
        raise NotFoundError(f"no character {character_id} in this Flow project",
                            hint='see "aistudio flow character list"')
    return found


async def flow_voices(profile: Profile, *, search: str | None = None,
                      project: str | None = None, visible: bool = False,
                      browser: Callable[..., Any] = open_browser,
                      page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Voices a character can have: Flow's presets and the project's custom voices (free)."""
    project_id, contents = await _project_contents(profile, project, visible, browser,
                                                   page_factory)
    needle = _key(search) if search else ""
    items = ([_custom_item(v) for v in contents.voices]
             + [_preset_item(v) for v in PRESET_VOICES])
    if needle:
        items = [i for i in items if needle in _key(" ".join(
            str(i.get(k) or "") for k in ("name", "gender", "style", "pitch", "base")))]
    return {"voices": items, "count": len(items), "project": project_id}


async def flow_character_voice(profile: Profile, character_id: str, voice: str | None, *,
                               style: str | None = None, voice_name: str | None = None,
                               clear: bool = False, project: str | None = None,
                               visible: bool = False,
                               browser: Callable[..., Any] = open_browser,
                               page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Give a character a voice (free): a preset, a custom voice of the project, or, with
    ``style``, a new custom voice made from a preset ("Save new voice"). ``clear`` removes it."""
    if clear == bool(voice):
        raise ValidationError("give a VOICE or --clear (exactly one)")
    style = " ".join(style.split()) if style is not None else None
    if style == "":
        raise ValidationError("--style is empty")
    if voice_name is not None and style is None:
        raise ValidationError("--voice-name names a new custom voice: it needs --style")
    preset = preset_voice(voice) if voice else None
    if style is not None and preset is None:
        raise ValidationError(f"{voice!r} is not one of Flow's preset voices; --style makes a "
                              "new voice from a preset",
                              hint='see "aistudio flow character voices"; nothing was changed')
    project_id = _project_id(project) if project else None
    created: dict[str, Any] | None = None
    warnings: list[str] = []
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        character = _character_of(contents, character_id)
        if clear:
            ref, item = None, None
        elif style is not None:
            assert preset is not None  # noqa: S101 (narrowing: --style needs a preset)
            name = _name(voice_name or f"{character.name or 'Character'} voice")
            taken = [v for v in contents.voices if _key(v.name) == _key(name)]
            if taken:
                raise ValidationError(f"custom voice {taken[0].media_id} is already named "
                                      f"{name!r}",
                                      hint="pass another --voice-name, or use that voice: "
                                           f"aistudio flow character voice {character_id} "
                                           f"{taken[0].media_id}")
            before = await _credits_before(page)
            try:
                ref, _ = await page.save_voice(
                    project_id, character_id, preset.name, style, name,
                    description=f"{preset.gender}, {preset.style}, {preset.pitch}")
            except Exception as exc:
                if not page.started:
                    raise
                raise _voice_made(exc, page.paid_media, name) from exc
            after, warnings = await _credits_after(page, None)
            spent = before - after if before is not None and after is not None else None
            if spent:  # measured free (2026-11-02); say so if Flow ever charges for it
                warnings.append(f"credits fell by {spent} while the voice was saved")
            created = {"media_id": ref, "name": name, "credits_spent": spent}
            item = {"name": name, "kind": "custom", "media_id": ref, "base": preset.name,
                    "style": style}
        elif preset is not None:
            ref, item = preset.ref, _preset_item(preset)
        else:
            assert voice is not None  # noqa: S101 (narrowing: not clear and no preset)
            custom = _custom_voice(contents, voice)
            if custom is None:
                raise NotFoundError(f"no voice {voice!r}: not a Flow preset or a custom voice "
                                    "of this project",
                                    hint='see "aistudio flow character voices"; nothing was '
                                         "changed")
            ref, item = custom.media_id, _custom_item(custom)
        try:
            await page.set_voice(project_id, character_id, ref)
        except Exception as exc:
            if created is None:
                raise
            raise _voice_made(exc, [ref] if ref else [], created["name"],
                              set_on=character_id) from exc
    return {"character_id": character_id, "voice": item, "project": project_id,
            **({"created_voice": created} if created else {}),
            **({"warnings": warnings} if warnings else {})}


def _voice_made(exc: Exception, media: list[str], name: str, *,
                set_on: str | None = None) -> AIStudioError:
    """An error once Flow may hold the new custom voice: never invite a re-run with --style,
    which would save a second one."""
    where = f"saved as media {media[0]}" if media else "may have been saved"
    note = (f"the custom voice {name!r} {where}; do not re-run with --style: see "
            f'"aistudio flow character voices"')
    if set_on and media:
        note += f", then: aistudio flow character voice {set_on} {media[0]}"
    if not isinstance(exc, AIStudioError):
        return BrowserError(f"{type(exc).__name__}: {exc}", hint=note)
    exc.hint = f"{note} ({exc.hint})" if exc.hint else note
    return exc


async def flow_scenes(profile: Profile, *, project: str | None = None, visible: bool = False,
                      browser: Callable[..., Any] = open_browser,
                      page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    project_id, contents = await _project_contents(profile, project, visible, browser,
                                                   page_factory)
    items = [{"id": scene.id, "title": scene.title, "created": _iso(scene.created),
              "clips": [{"media_id": c.media_id, "title": c.title, "seconds": c.end - c.start}
                        for c in scene.clips]}
             for scene in contents.scenes]
    return {"scenes": items, "count": len(items), "project": project_id}


def _parse_clips(values: list[str]) -> list[tuple[str, int | None, int | None]]:
    if len(values) < 2:
        raise ValidationError("stitching needs at least two clips")
    out = []
    for value in values:
        match = _CLIP.match(value.strip())
        if match is None:
            raise ValidationError(f"{value!r} is not MEDIA-ID or MEDIA-ID@START-END",
                                  hint="START and END are whole seconds, e.g. <id>@2-5")
        out.append((match["id"], int(match["start"]) if match["start"] else None,
                    int(match["end"]) if match["end"] else None))
    return out


def _clip_args(contents: ProjectContents, wanted: list[tuple[str, int | None, int | None]]
               ) -> list[list[Any]]:
    """``[media_id, None, [start], [end]]`` per clip (``[]`` is 0), checked against the project."""
    by_id = {m.media_id: m for m in contents.media}
    out = []
    for media_id, start, end in wanted:
        media = by_id.get(media_id)
        if media is None:
            raise NotFoundError(f"no media {media_id} in this Flow project",
                                hint='see "aistudio flow media --type video"; nothing was sent')
        if _media_kind(media) != "video" or media.status != 3 or not media.seconds:
            raise ValidationError(f"media {media_id} is not a finished video",
                                  hint="nothing was sent")
        start, end = start or 0, media.seconds if end is None else end
        if not 0 <= start < end <= media.seconds:
            raise ValidationError(f"{media_id}@{start}-{end}: a trim must be within "
                                  f"0-{media.seconds} seconds, with START before END",
                                  hint="nothing was sent")
        out.append([media_id, None, [start] if start else [], [end]])
    return out


async def flow_stitch(profile: Profile, clips: list[str], *, project: str | None = None,
                      out: Path | None = None, overwrite: bool = False, timeout_s: float = 300.0,
                      visible: bool = False, browser: Callable[..., Any] = open_browser,
                      now: Callable[[], datetime] = datetime.now,
                      page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """Join finished clips, trimmed or whole, into one MP4 (Flow's "Download scene"; free)."""
    wanted = _parse_clips(clips)
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        args = _clip_args(await page.contents(project_id), wanted)
        data = await page.stitch(args, timeout_s=timeout_s)
    return _stitched(data, args, out=out, overwrite=overwrite, stamp=now(), project_id=project_id)


async def flow_scene_download(profile: Profile, scene_id: str, *, project: str | None = None,
                              out: Path | None = None, overwrite: bool = False,
                              timeout_s: float = 300.0, visible: bool = False,
                              browser: Callable[..., Any] = open_browser,
                              now: Callable[[], datetime] = datetime.now,
                              page_factory: Callable[[Any], Any] = FlowPage) -> dict[str, Any]:
    """A scene's clips, in order and with its own trims, as one MP4 (free)."""
    project_id = _project_id(project) if project else None
    _check_output(out, 1, overwrite)
    async with browser(profile, window="visible" if visible else "minimized") as ui:
        page = page_factory(ui)
        project_id = await _open(page, profile, project_id)
        contents = await page.contents(project_id)
        scene = next((s for s in contents.scenes if s.id == scene_id), None)
        if scene is None:
            raise NotFoundError(f"no scene {scene_id} in this Flow project",
                                hint='see "aistudio flow scene list"')
        if not scene.clips:
            raise ValidationError(f"scene {scene_id} has no clips")
        args = _clip_args(contents, [(c.media_id, c.start, c.end or None) for c in scene.clips])
        data = await page.stitch(args, timeout_s=timeout_s)
    return {**_stitched(data, args, out=out, overwrite=overwrite, stamp=now(),
                        project_id=project_id), "scene_id": scene_id}


def _stitched(data: bytes, args: list[list[Any]], *, out: Path | None, overwrite: bool,
              stamp: datetime, project_id: str) -> dict[str, Any]:
    mime, ext = _type_of("video", data)
    path = out if out is not None else free_name(Path(f"flow-scene-{stamp:%Y%m%d-%H%M%S}{ext}"))
    warnings = ([f"{out} holds {mime} data; its extension says otherwise"]
                if out is not None and _normal_suffix(out.suffix) != ext else [])
    if not mime.startswith("video/"):
        warnings.append(f"Flow's reply was not a video ({mime}); check the scene in Flow")
    saved = write_file(path, data, overwrite=overwrite and path == out)
    return {"status": "done",
            "files": [{"path": str(saved), "mime_type": mime, "bytes": len(data)}],
            "clips": [{"media_id": a[0], "start": (a[2] or [0])[0], "end": a[3][0]}
                      for a in args],
            "project": project_id, **({"warnings": warnings} if warnings else {})}


def _scene_ending_with(contents: ProjectContents, media_id: str) -> FlowScene | None:
    """The scene whose last clip is this media, if any."""
    return next((s for s in contents.scenes if s.clips and s.clips[-1].media_id == media_id),
                None)


async def _scene_holding(page: Any, project_id: str, media_ids: list[str]) -> str | None:
    """The scene an extension landed in, from the project itself (never raises: paid run)."""
    try:
        contents = await page.contents(project_id)
    except Exception:  # noqa: BLE001 - only a reported field; the result stands
        return None
    return next((scene.id for scene in contents.scenes
                 if any(c.media_id in media_ids for c in scene.clips)), None)


async def _workflow_of(page: Any, contents: ProjectContents, media_id: str) -> str:
    """A clip's editor id: the project lists only its newest workflows (live), so older clips
    take it from their own record."""
    if media_id in contents.workflows:
        return contents.workflows[media_id]
    details = await page.media_details(media_id)
    if details is None or not details.workflow_id:
        raise BrowserError(f"Flow did not name the editor for media {media_id}; nothing was spent",
                           hint="re-run; if it persists, open the clip in Flow once")
    return details.workflow_id


def _project_id(value: str) -> str:
    match = _PROJECT.search(value.strip().split("#", 1)[0].split("?", 1)[0])
    if match is None:
        raise ValidationError(f"{value!r} is not a Flow project id or link",
                              hint="copy the id from https://flow.google.com/project/<id>")
    return match.group(1)


def _check_output(out: Path | None, count: int, overwrite: bool, *,
                  into_folder: bool = False) -> None:
    if count > 1 or into_folder:
        if out is not None and not out.is_dir():
            what = "a batch needs" if into_folder else f"{count} outputs need"
            raise ValidationError(f"{what} -o to be an existing folder",
                                  hint="leave out -o to save them in the current folder")
        check_folder(out or Path("."))
        return
    if out is not None and out.exists() and not overwrite:
        raise ValidationError(f"{out} already exists", hint="pass --force or choose another -o")
    check_folder(out.parent if out is not None and str(out.parent) else Path("."))


async def _open(page: Any, profile: Profile, project_id: str | None) -> str:
    if project_id is not None:
        await page.open_project(project_id)
        return project_id
    state = profile.root / STATE_FILE
    stored = (read_json(state) or {}).get("project_id") if state.exists() else None
    if stored:
        try:
            await page.open_project(stored)
            return stored
        except NotFoundError:
            pass  # deleted in Flow, or did not load: make a new one
    created = await page.create_project(DEFAULT_PROJECT_TITLE)
    profile.ensure()
    write_private_json(state, {"project_id": created})
    await page.open_project(created)
    return created


async def _save_all(kind: str, media: list[Any], *, out: Path | None, overwrite: bool,
                    downloader: Callable[[str], Any] = download_signed, stamp: datetime,
                    project_url: str, stem: str | None = None,
                    load_media: Callable[[Any], Awaitable[bytes]] | None = None,
                    ) -> tuple[list[dict[str, Any]], list[str]]:
    ids = ", ".join(m.media_id for m in media)
    folder = out if out is not None and out.is_dir() else Path(".")
    files: list[dict[str, Any]] = []
    warnings: list[str] = []
    try:
        for i, item in enumerate(media):
            if load_media is not None:
                data = await load_media(item)
            else:
                url = item.video_url if kind == "video" else item.image_url
                if not url:
                    raise SchemaDriftError("as29s", (), f"a {kind} link")
                data = await downloader(url)
            mime, ext = _type_of(kind, data)
            if stem is not None:
                path = folder / f"{stem}-{i + 1}{ext}"
            elif out is not None and not out.is_dir() and len(media) == 1:
                path = out
                if _normal_suffix(out.suffix) != ext:
                    warnings.append(f"{out} holds {mime} data; its extension says otherwise")
            else:
                suffix = f"-{i + 1}" if len(media) > 1 else ""
                path = free_name(folder / f"flow-{kind}-{stamp:%Y%m%d-%H%M%S}{suffix}{ext}")
                if ext == ".bin" and kind != "video":
                    warnings.append(f"the type of {item.media_id} was not recognised; it was "
                                    f"saved as {path.name}")
            if kind == "video" and not mime.startswith("video/"):
                warnings.append(f"Flow's file for {item.media_id} is {mime}, not a video; it was "
                                f"saved as {path.name}")
            saved = write_file(path, data,
                               overwrite=overwrite and (stem is not None or path == out))
            files.append({"path": str(saved), "mime_type": mime, "bytes": len(data),
                          "media_id": item.media_id})
    except Exception as exc:  # a paid result: name it whatever went wrong
        note = f"Flow made media {ids} in {project_url}; download it there"
        if not isinstance(exc, AIStudioError):
            raise ServerError(f"saving Flow media failed: {type(exc).__name__}: {exc}",
                              hint=note) from exc
        exc.hint = f"{note} ({exc.hint})" if exc.hint else note
        raise
    return files, warnings


async def _save_upscaled(page: Any, project_id: str, media: list[Any], upscale: str,
                         budget: int | None, *, out: Path | None, overwrite: bool,
                         stamp: datetime, stem: str | None = None,
                         ) -> tuple[list[dict[str, Any]], list[str], int | None, int | None]:
    """Upscale through Flow and save with the usual filename and MIME rules."""
    before = left = await _credits_before(page)
    spent: int | None = 0

    async def load(item: Any) -> bytes:
        nonlocal spent, left
        if spent is None or (spent > 0 if not budget else spent >= budget):
            raise BrowserError(
                "stopped before the next upscale because the remaining credit "
                "budget is exhausted or could not be verified",
                hint="check your credits and download the remaining images in Flow",
            )
        data: bytes = await page.download_upscaled(project_id, item.media_id, upscale)
        left = await _credits_before(page)
        spent = (before - left
                 if before is not None and left is not None and left <= before else None)
        return data

    files, warnings = await _save_all("image", media, out=out, overwrite=overwrite, stamp=stamp,
                                      project_url=PROJECT_URL.format(id=project_id), stem=stem,
                                      load_media=load)
    if spent is None:
        warnings.append("could not verify the charge for Flow's upscale")
    elif budget is not None and spent > budget:
        warnings.append(f"credits fell by {spent} during upscale, above the remaining budget "
                        f"of {budget}. Flow did not quote the upscale price")
    elif spent > 0 and (budget is None or upscale == "2k"):
        warnings.append(f"credits fell by {spent} during {upscale} upscale "
                        "(measured at 0 credits)")
    return files, warnings, spent, left


def _type_of(kind: str, data: bytes) -> tuple[str, str]:
    """The real type from the bytes (Flow returns JPEG images even for a .png name)."""
    if data.startswith(b"\x89PNG"):
        return "image/png", ".png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg", ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if kind == "image" and data[4:8] == b"ftyp":
        size = int.from_bytes(data[:4], "big")
        brands = [data[8:12]] + [data[i:i + 4] for i in range(16, min(size, 64), 4)]
        if any(b in (b"avif", b"avis") for b in brands):  # AVIF may name mif1 first
            return "image/avif", ".avif"
        if any(b in (b"heic", b"heix", b"mif1") for b in brands):
            return "image/heic", ".heic"
    if kind == "video" and data[4:8] == b"ftyp":
        return "video/mp4", ".mp4"
    if kind == "video" and data.startswith(b"\x1a\x45\xdf\xa3"):  # EBML: WebM
        return "video/webm", ".webm"
    return "application/octet-stream", ".bin"  # unknown bytes: never call them JPEG or MP4


def _normal_suffix(suffix: str) -> str:
    lowered = suffix.lower()
    return ".jpg" if lowered == ".jpeg" else lowered


# ---- flow image --prompts-file: many prompts, one browser session, one at a time ----

_SLUG_LENGTH = 40


def prompt_slug(prompt: str) -> str:
    """A short ASCII file-name part from a prompt: ``A red apple!`` -> ``a-red-apple``."""
    plain = unicodedata.normalize("NFKD", prompt.replace("đ", "d").replace("Đ", "D"))
    words = re.sub(r"[^a-z0-9]+", "-", plain.encode("ascii", "ignore").decode().lower())
    return words.strip("-")[:_SLUG_LENGTH].strip("-") or "prompt"


def _batch_record(index: int, prompt: str, status: str, **fields: Any) -> dict[str, Any]:
    return {"index": index, "prompt": prompt, "status": status, **fields}


def _from_result(index: int, prompt: str, result: dict[str, Any]) -> dict[str, Any]:
    warnings = {"warnings": result["warnings"]} if result.get("warnings") else {}
    if result["status"] == "quoted":
        return _batch_record(index, prompt, "quoted", quote_credits=result["credits"],
                             credits_spent=0, media_ids=[], files=[],
                             declined=result.get("declined", True), **warnings)
    files = result.get("files", [])
    media_ids = result.get("media_ids") or [f["media_id"] for f in files]
    return _batch_record(index, prompt, result["status"],
                         credits_spent=result.get("credits_spent"), media_ids=media_ids,
                         files=files, **warnings)


def _error_dict(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, AIStudioError):
        return {k: v for k, v in exc.to_dict().items() if k != "error"}
    return {"code": "UNEXPECTED_ERROR", "message": f"{type(exc).__name__}: {exc}"}


def _check_batch_files(out: Path, stems: list[str]) -> None:
    names = sorted(p.name for p in out.iterdir())
    for stem in stems:
        taken = re.compile(re.escape(stem) + r"-\d+\.[A-Za-z0-9]+")
        clash = next((name for name in names if taken.fullmatch(name)), None)
        if clash:
            raise ValidationError(f"{out / clash} already exists",
                                  hint="pass --force to overwrite, or use another folder; "
                                       "nothing was generated")


async def flow_image_batch(
    profile: Profile,
    prompts: list[str],
    *,
    out: Path,
    overwrite: bool = False,
    start_at: int = 1,
    model: str | None = None,
    aspect: str | None = None,
    count: int | None = None,
    resolution: str | None = None,
    thinking: str | None = None,
    upscale: str | None = None,
    max_credits: int | None = None,
    project: str | None = None,
    timeout_s: float = 600.0,
    visible: bool = False,
    ingredients: list[str] | None = None,
    characters: list[str] | None = None,
    on_start: Callable[[], None] | None = None,
    browser: Callable[..., Any] = open_browser,
    generate: Callable[..., Any] = flow_generate,
    **extra: Any,
) -> dict[str, Any]:
    """Images for many prompts, one prompt at a time, in one browser session.

    Files are ``<index>-<slug>-<n>`` in ``out``; the index is the prompt's place in the whole
    list, so ``start_at`` (1-based) resumes with the same names. A paid model is quoted for
    every prompt first; ``max_credits`` is the budget for the whole batch and is refused up
    front when the quotes add up to more. The first error stops the batch: nothing is retried.
    """
    prompts = [p.strip() for p in prompts]
    if not prompts or not all(prompts):
        raise ValidationError("every prompt in the batch needs text" if prompts
                              else "the batch has no prompts")
    if not 1 <= start_at <= len(prompts):
        raise ValidationError(f"--start-at must be 1 to {len(prompts)}, not {start_at}")
    if max_credits is not None and max_credits < 0:
        raise ValidationError("--max-credits must be 0 or more")
    check_upscale("image", upscale, max_credits)
    if not out.is_dir():
        raise ValidationError(f"a batch needs -o to be an existing folder: {out}",
                              hint="create the folder first; nothing was generated")
    check_folder(out)
    for value in ingredients or []:
        if not _MEDIA_ID.match(value.strip()):
            raise ValidationError(
                f"a batch takes Flow media ids as ingredients, not {value!r}",
                hint="upload the file once with a single `flow image ... --i-have-rights`, then "
                     "pass its media id (see `flow media`); nothing was generated")
    check_options("image", find_model(model, "image") if model else None, aspect, count, None,
                  resolution=resolution, thinking=thinking)
    width = max(2, len(str(len(prompts))))
    stems = {i: f"{i:0{width}d}-{prompt_slug(prompts[i - 1])}"
             for i in range(start_at, len(prompts) + 1)}
    if not overwrite:
        _check_batch_files(out, list(stems.values()))
    if on_start:
        on_start()

    records = [_batch_record(i, prompts[i - 1], "not_run") for i in stems]
    error: dict[str, Any] | None = None

    async def settle(ui: Any, position: int, budget: int | None) -> bool:
        """Run one prompt; False (after recording why) when the batch must stop."""
        nonlocal error
        item = records[position]

        @contextlib.asynccontextmanager
        async def lend(_profile: Profile, *, window: str) -> AsyncIterator[Any]:
            yield ui  # the batch's own session: flow_generate must not close it

        try:
            result = await generate(
                profile, "image", item["prompt"], model=model, aspect=aspect, count=count,
                resolution=resolution, thinking=thinking, upscale=upscale,
                max_credits=budget, project=project, out=out, overwrite=overwrite,
                timeout_s=timeout_s, visible=visible, browser=lend,
                ingredients=list(ingredients or []), characters=list(characters or []),
                stem=stems[item["index"]], **extra)
        except Exception as exc:  # noqa: BLE001 (any failure stops the batch and is reported)
            error = _error_dict(exc)
            records[position] = _batch_record(item["index"], item["prompt"], "failed",
                                              credits_spent=None, media_ids=[], files=[],
                                              error=error)
            return False
        records[position] = _from_result(item["index"], item["prompt"], result)
        return result["status"] != "timeout"

    async def quote_then_generate(ui: Any) -> None:
        # Phase 1, no budget: a paid model only quotes, a free one generates at once
        for position in range(len(records)):
            if not await settle(ui, position, None):
                break
        quoted = [p for p, r in enumerate(records) if r["status"] == "quoted"]
        total = sum(records[p]["quote_credits"] for p in quoted)
        if error is None and quoted and max_credits is not None:
            if total > max_credits:
                each = ", ".join(f"#{records[p]['index']}: {records[p]['quote_credits']}"
                                 for p in quoted)
                raise OverBudgetError(
                    f"Flow quotes {total} credits for {len(quoted)} prompts, over "
                    f"--max-credits {max_credits}",
                    hint=f"nothing was spent ({each}); re-run with --max-credits {total} to "
                         f"accept, or use --start-at to do fewer")
            remaining = max_credits  # Phase 2: one budget shared by the whole batch
            for position in quoted:
                if not await settle(ui, position, min(records[position]["quote_credits"],
                                                      remaining)):
                    break
                remaining -= records[position].get("credits_spent") or 0

    async with browser(profile, window="visible" if visible else "minimized") as ui:
        if upscale not in (None, "2k") and max_credits is not None:
            remaining = max_credits
            for position in range(len(records)):
                if remaining <= 0:
                    error = _error_dict(OverBudgetError(
                        "the remaining batch budget is exhausted or could not be verified"))
                    break
                if not await settle(ui, position, remaining):
                    break
                charged = records[position].get("credits_spent")
                remaining = remaining - max(0, charged) if charged is not None else 0
        else:
            await quote_then_generate(ui)
    stopped = error is not None or any(r["status"] == "timeout" for r in records)
    resume_at = next((r["index"] for r in records if r["status"] != "done"), None)
    spent = (None if upscale is not None and any("credits_spent" in r and r["credits_spent"] is None
                                                for r in records)
             else sum(r.get("credits_spent") or 0 for r in records))
    quotes = [r["quote_credits"] for r in records if r["status"] == "quoted"]
    return {"status": "stopped" if stopped else "quoted" if quotes else "done",
            "total": len(prompts), "start_at": start_at, "results": records,
            "credits_spent": spent, **({"quote_credits": sum(quotes)} if quotes else {}),
            **({"error": error} if error else {}),
            **({"resume_at": resume_at} if stopped and resume_at else {})}
