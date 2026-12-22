import contextlib
import dataclasses
import json
from datetime import datetime

import pytest

from aistudio._app.flow import STATE_FILE, flow_credits, flow_generate
from aistudio._flow.page import AgentTurn, Defaults, FlowOutcome, chat_ask
from aistudio._flow.rows import FlowMedia, ProjectContents, Quote
from aistudio.exceptions import (
    AgentReplyError,
    AIStudioError,
    BrowserError,
    NetworkError,
    NotFoundError,
    OverBudgetError,
    PlanMismatchError,
    RateLimitError,
    ValidationError,
)

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"
NOW = datetime(2026, 10, 7, 12, 0, 0)
TEXT = ("I'm going to generate an 8-second video using Veo 3.1 - Lite. Would you like me to kick "
        "off this 1 video generation, costing 10 credits?")
DONE = FlowMedia(media_id="m1", project_id=PID, prompt="an apple", model_key="veo_3_1_t2v_lite",
                 status=3, created=1791366665, seconds=8, size=3,
                 video_url="https://flow-content.google/video/m1?Signature=s",
                 image_url="https://flow-content.google/image/m1?Signature=s")


TURN = AgentTurn(TEXT, Quote(1, "video", 10))
OMNI = Defaults("Omni 1.1 Flash", "16:9", 1, asks=True)


class FakePage:
    """Scripted FlowPage: records calls; behaviour set per test."""

    def __init__(self, ui, *, turn=TURN, defaults=OMNI, outcome=None, missing=(),
                 restore_error=None, follow_error=None, reject_error=None, approve_error=None,
                 credit_values=(1050, 1040), rejected=1, restore_fails=None, project=None):
        self.calls, self.turn, self.defaults = [], turn, defaults
        self.project = list(project or [])  # contents() in order; the last one repeats
        self.credit_values, self.rejected = list(credit_values), rejected
        self.restore_fails = restore_fails  # None: always fail when restore_error is set
        self.reject_error, self.approve_error, self.started = reject_error, approve_error, False
        self.follow_error, self.paid_media = follow_error, []
        self.outcome = outcome or FlowOutcome([DONE], 1040, False)
        self.missing, self.restore_error = set(missing), restore_error

    async def open_project(self, pid):
        self.calls.append(("open", pid))
        if pid in self.missing:
            raise NotFoundError("gone")

    async def create_project(self, title):
        self.calls.append(("create", title))
        return PID

    async def read_defaults(self, kind):
        if kind == "image" and self.defaults is OMNI:  # a video model is not an image default
            return Defaults("Nano Banana 2.1", "16:9", 1, asks=True)
        return self.defaults

    async def apply_defaults(self, kind, wanted):
        if wanted == self.defaults and self.restore_error:
            if self.restore_fails is None or self.restore_fails > 0:
                if self.restore_fails is not None:
                    self.restore_fails -= 1
                raise self.restore_error
        self.calls.append(("apply", wanted))

    async def new_session(self):
        self.calls.append(("session",))

    async def submit_for_quote(self, text, *, timeout_s=90.0, expect_generation=False,
                               attached=(), characters=()):
        self.expect_generation, self.reply_timeout_s = expect_generation, timeout_s
        self.calls.append(("submit", text))
        if isinstance(self.turn, list):  # one turn per message, in order
            return self.turn.pop(0)
        return self.turn

    async def reject(self, *, expect=True):
        self.calls.append(("reject",))
        if self.reject_error:
            raise self.reject_error
        return self.rejected

    async def contents(self, pid):
        self.calls.append(("contents", pid))
        if self.project:
            return self.project.pop(0) if len(self.project) > 1 else self.project[0]
        return ProjectContents({"old1": "an older clip"}, [], {})

    async def approve_and_follow(self, *, count, credits, timeout_s, kind, known=frozenset()):
        self.known = set(known)
        if self.approve_error:  # refused before pressing Approve
            raise self.approve_error
        self.started = True
        self.calls.append(("approve", count))
        if self.follow_error:
            self.paid_media = ["m9"]
            raise self.follow_error
        return self.outcome

    async def say_yes_and_follow(self, *, count, credits, timeout_s, kind, known=frozenset()):
        self.started = True
        self.calls.append(("chat yes", credits))
        return self.outcome

    async def credits(self):
        self.calls.append(("credits",))
        value = self.credit_values.pop(0) if len(self.credit_values) > 1 else self.credit_values[0]
        if isinstance(value, Exception):
            raise value
        return value

    async def media_details(self, media_id):
        self.calls.append(("details", media_id))
        return dataclasses.replace(DONE, media_id=media_id, model_key=None, seconds=None,
                                   video_url=None,
                                   image_url=f"https://flow-content.google/image/{media_id}?S=s")


def harness(**page_kw):
    pages, opened = [], []

    @contextlib.asynccontextmanager
    async def browser(profile, *, window):
        opened.append(window)
        yield object()

    def factory(ui):
        pages.append(FakePage(ui, **page_kw))
        return pages[-1]

    async def downloader(url):
        return b"\x00\x00\x00\x18ftypmp4" if "/video/" in url else b"\x89PNG..."

    return {"browser": browser, "page_factory": factory, "downloader": downloader,
            "now": lambda: NOW}, pages, opened


def store(profile, pid):
    profile.ensure()
    (profile.root / STATE_FILE).write_text(json.dumps({"project_id": pid}))


async def test_quote_only_rejects_flows_request(logged_in_profile, tmp_path):
    # Plan C: a quote left waiting could later be approved in Flow with restored settings.
    kw, pages, opened = harness()
    result = await flow_generate(logged_in_profile(), "video", "an apple",
                                 model="veo-3.1-lite", duration=8, out=tmp_path / "a.mp4", **kw)
    assert result["status"] == "quoted" and result["credits"] == 10 and result["declined"]
    assert ("reject",) in pages[0].calls and ("approve", 1) not in pages[0].calls
    assert opened == ["minimized"]


async def test_a_quote_survives_a_failed_reject(logged_in_profile, tmp_path):
    # Final review I3: the free run still returns its quote, and says a request is waiting.
    kw, pages, _ = harness(reject_error=BrowserError("radio 'Reject' not found"))
    result = await flow_generate(logged_in_profile(), "video", "an apple",
                                 model="veo-3.1-lite", duration=8, out=tmp_path / "a.mp4", **kw)
    assert result["status"] == "quoted" and result["credits"] == 10
    assert result["declined"] is False
    assert any("still be waiting" in w and "never Approve" in w for w in result["warnings"])
    assert ("approve", 1) not in pages[0].calls


async def test_a_waiting_quote_never_claims_a_restore(logged_in_profile, tmp_path):
    # Plan I deferred minor: the note said "(the settings were restored)" before the restore
    # ran, next to a later "could not restore" warning (or when nothing needed restoring).
    kw, _, _ = harness(reject_error=BrowserError("radio 'Reject' not found"),
                       restore_error=BrowserError("tune panel did not open"))
    result = await flow_generate(logged_in_profile(), "video", "an apple",
                                 model="veo-3.1-lite", duration=8, out=tmp_path / "a.mp4", **kw)
    assert any("never Approve" in w for w in result["warnings"])
    assert any("could not restore" in w for w in result["warnings"])
    assert not any("were restored" in w for w in result["warnings"])


async def test_approved_video_is_downloaded_and_defaults_restored(logged_in_profile, tmp_path):
    kw, pages, _ = harness()
    out = tmp_path / "a.mp4"
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=out, **kw)
    assert result["status"] == "done" and result["credits_spent"] == 10
    assert result["credits_left"] == 1040 and result["model"] == "veo-3.1-lite"
    assert result["files"] == [{"path": str(out), "mime_type": "video/mp4", "bytes": 11,
                                "media_id": "m1"}]
    applied = [c[1] for c in pages[0].calls if c[0] == "apply"]
    assert applied == [Defaults("Veo 3.1 - Lite", "16:9", 1), Defaults("Omni 1.1 Flash", "16:9", 1)]
    submit = next(c[1] for c in pages[0].calls if c[0] == "submit")
    assert submit.startswith("Generate exactly 1 8-second video with Veo 3.1 - Lite")


async def test_over_budget_rejects_and_spends_nothing(logged_in_profile, tmp_path):
    kw, pages, _ = harness()
    with pytest.raises(OverBudgetError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=5, out=tmp_path / "a.mp4", **kw)
    assert "--max-credits 10" in info.value.hint and ("reject",) in pages[0].calls


async def test_plan_mismatch_rejects_and_spends_nothing(logged_in_profile, tmp_path):
    turn = AgentTurn(TEXT.replace("Lite", "Fast"), Quote(1, "video", 20))
    kw, pages, _ = harness(turn=turn)
    with pytest.raises(PlanMismatchError):
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            max_credits=50, out=tmp_path / "a.mp4", **kw)
    assert ("reject",) in pages[0].calls and not any(c[0] == "approve" for c in pages[0].calls)


async def test_an_agent_question_is_an_agent_reply(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("Which style would you like?", None))
    with pytest.raises(AgentReplyError) as info:
        await flow_generate(logged_in_profile(), "image", "an apple", max_credits=5,
                            out=tmp_path / "a.png", **kw)
    assert "Which style" in info.value.message


async def test_a_deleted_stored_project_is_replaced(logged_in_profile, tmp_path):
    profile = logged_in_profile()
    store(profile, "11111111-1111-1111-1111-111111111111")
    kw, pages, _ = harness(missing={"11111111-1111-1111-1111-111111111111"})
    await flow_generate(profile, "video", "an apple", out=tmp_path / "a.mp4", **kw)
    assert ("create", "aistudio") in pages[0].calls
    assert json.loads((profile.root / STATE_FILE).read_text()) == {"project_id": PID}


async def test_restore_failure_after_a_paid_job_keeps_files_and_warns(logged_in_profile,
                                                                      tmp_path):
    kw, _, _ = harness(restore_error=BrowserError("tune changed"))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert (tmp_path / "a.mp4").exists()
    assert "could not restore Flow's video defaults (Omni 1.1 Flash, 16:9, x1)" in (
        result["warnings"][0])


async def test_several_outputs_need_a_folder(logged_in_profile, tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"x")
    kw, pages, opened = harness()
    with pytest.raises(ValidationError):
        await flow_generate(logged_in_profile(), "video", "an apple", count=2,
                            out=tmp_path / "a.mp4", **kw)
    assert opened == []


async def test_a_failed_download_names_the_media(logged_in_profile, tmp_path):
    kw, _, _ = harness()

    async def broken(url):
        raise NetworkError("reset")

    kw["downloader"] = broken
    with pytest.raises(NetworkError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "m1" in info.value.hint and PID in info.value.hint


async def test_a_timeout_reports_the_media_and_spent_credits(logged_in_profile, tmp_path):
    late = FlowMedia(media_id="m1", project_id=PID, prompt=None, model_key=None, status=2,
                     created=None, seconds=None, size=None, video_url=None, image_url=None)
    kw, _, _ = harness(outcome=FlowOutcome([late], None, True))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert result == {"status": "timeout", "media_ids": ["m1"], "credits_spent": 10,
                      "credits_left": 1040,
                      "project_url": f"https://flow.google.com/project/{PID}"}


async def test_a_job_flow_failed_is_an_error_with_its_reason(logged_in_profile, tmp_path):
    # Live (2026-11-02): status 4, PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED; refunded
    from aistudio.exceptions import GenerationFailedError

    failed = FlowMedia(media_id="m1", project_id=PID, prompt=None, model_key=None, status=4,
                       created=None, seconds=None, size=None, video_url=None, image_url=None,
                       error="PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED")
    kw, _, _ = harness(outcome=FlowOutcome([], 1050, False, [failed]), credit_values=(1050, 1050))
    with pytest.raises(GenerationFailedError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "real or famous people" in info.value.message and "m1" in info.value.message
    assert info.value.hint.startswith("nothing was charged")


async def test_a_timeout_with_no_charge_says_so(logged_in_profile, tmp_path):
    # Live (2026-11-02): Flow marked the approved clip "Failed" (high demand) and charged
    # nothing, but the timeout reported the quote as spent
    late = FlowMedia(media_id="m1", project_id=PID, prompt=None, model_key=None, status=6,
                     created=None, seconds=None, size=None, video_url=None, image_url=None)
    kw, _, _ = harness(outcome=FlowOutcome([late], None, True), credit_values=(1050, 1050))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert result["status"] == "timeout"
    assert result["credits_spent"] == 0 and result["credits_left"] == 1050
    assert any("not charged" in w for w in result["warnings"])


async def test_image_defaults_name_files_by_their_bytes(logged_in_profile, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    kw, _, _ = harness(turn=AgentTurn("kick off this 1 image generation, costing 2 credits?",
                                      Quote(1, "image", 2)))
    result = await flow_generate(logged_in_profile(), "image", "an apple", max_credits=2, **kw)
    assert result["files"][0]["path"] == "flow-image-20261007-120000.png"


async def test_bad_inputs_fail_before_chrome(logged_in_profile, tmp_path):
    kw, _, opened = harness()
    for args in ({"prompt": "  "}, {"max_credits": -1}, {"project": "not-a-project"},
                 {"model": "nano-banana-pro"}, {"duration": 2}, {"duration": 16},
                 {"model": "veo-3.1-fast"}):
        prompt = args.pop("prompt", "an apple")
        with pytest.raises(ValidationError):
            await flow_generate(logged_in_profile(), "video", prompt, out=tmp_path / "a.mp4",
                                **args, **kw)
    assert opened == []


async def test_credits(logged_in_profile):
    kw, _, _ = harness(credit_values=(1040,))
    assert await flow_credits(logged_in_profile(), browser=kw["browser"],
                              page_factory=kw["page_factory"]) == {"credits": 1040}


async def test_a_different_length_after_the_job_is_a_warning(logged_in_profile, tmp_path):
    # Flow sends the length only after Approve (live: ask_for_permission has counts and cost).
    six = dataclasses.replace(DONE, seconds=6)
    kw, _, _ = harness(turn=AgentTurn("kick off this 1 video generation, costing 10 credits?",
                                      Quote(1, "video", 10)),
                       outcome=FlowOutcome([six], 1040, False))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert result["status"] == "done"
    assert result["warnings"] == ["Flow made a 6-second video, not the 8 seconds asked for"]


async def test_flow_set_to_spend_without_asking_is_refused_before_anything_is_sent(
        logged_in_profile, tmp_path):
    # Review C1: with "Confirm before generating: Never", even a quote-only run would spend.
    kw, pages, _ = harness(defaults=Defaults("Omni 1.1 Flash", "16:9", 1, asks=False))
    with pytest.raises(ValidationError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", out=tmp_path / "a.mp4",
                            **kw)
    assert "Confirm before generating" in info.value.hint
    assert not any(c[0] in ("submit", "apply", "approve") for c in pages[0].calls)


async def test_several_outputs_from_the_defaults_also_need_a_folder(logged_in_profile, tmp_path):
    # Review I4: the image default is x2 (live), so --count can come from Flow.
    kw, pages, _ = harness(defaults=Defaults("Nano Banana 2.1", "16:9", 2, asks=True))
    with pytest.raises(ValidationError):
        await flow_generate(logged_in_profile(), "image", "an apple", max_credits=4,
                            out=tmp_path / "a.png", **kw)
    assert not any(c[0] in ("submit", "approve") for c in pages[0].calls)


async def test_any_failure_after_approve_says_credits_were_spent(logged_in_profile, tmp_path):
    # Review I2: never invite a blind paid re-run.
    kw, _, _ = harness(follow_error=RuntimeError("Target page, context or browser has been closed"))
    with pytest.raises(AIStudioError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "credits may have been spent" in info.value.hint and "m9" in info.value.hint
    assert "do not re-run" in info.value.hint


async def test_a_non_flow_error_while_restoring_is_only_a_warning(logged_in_profile, tmp_path):
    kw, _, _ = harness(restore_error=RuntimeError("raw playwright error"))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert (tmp_path / "a.mp4").exists() and "could not restore" in result["warnings"][0]


async def test_an_unexpected_download_error_still_names_the_media(logged_in_profile, tmp_path):
    kw, _, _ = harness()

    async def odd(url):
        raise RuntimeError("decoding failed")

    kw["downloader"] = odd
    with pytest.raises(AIStudioError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "m1" in info.value.hint


async def test_credits_drift_hint_is_not_dev_capture(logged_in_profile):
    from aistudio.exceptions import SchemaDriftError

    class NoCredits(FakePage):
        async def credits(self):
            return None

    @contextlib.asynccontextmanager
    async def browser(profile, *, window):
        yield object()

    with pytest.raises(SchemaDriftError) as info:
        await flow_credits(logged_in_profile(), browser=browser, page_factory=NoCredits)
    assert "dev capture" not in (info.value.hint or "")


async def test_flow_files_warn_on_an_extension_mismatch(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("kick off this 1 image generation, costing 2 credits?",
                                      Quote(1, "image", 2)))

    async def jpeg(url):
        return b"\xff\xd8\xff\xe0 jpeg"

    kw["downloader"] = jpeg
    out = tmp_path / "x.png"
    result = await flow_generate(logged_in_profile(), "image", "an apple", max_credits=2,
                                 out=out, **kw)
    assert result["files"][0]["mime_type"] == "image/jpeg" and out.exists()
    assert f"{out} holds image/jpeg data; its extension says otherwise" in result["warnings"]


async def test_model_is_reported_as_the_cli_id(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("kick off this 1 video generation, costing 10 credits?",
                                      Quote(1, "video", 10)))
    result = await flow_generate(logged_in_profile(), "video", "an apple", max_credits=10,
                                 out=tmp_path / "a.mp4", **kw)
    assert result["model"] == "omni-1.1-flash"


async def test_project_links_with_a_query_string(logged_in_profile, tmp_path):
    kw, pages, _ = harness()
    await flow_generate(logged_in_profile(), "video", "an apple",
                        project=f"https://flow.google.com/project/{PID}?pli=1#x",
                        out=tmp_path / "a.mp4", **kw)
    assert ("open", PID) in pages[0].calls


async def test_duration_is_checked_against_the_default_model(logged_in_profile, tmp_path):
    kw, pages, _ = harness(defaults=Defaults("Veo 3.1 - Lite", "16:9", 1, asks=True))
    with pytest.raises(ValidationError):
        await flow_generate(logged_in_profile(), "video", "an apple", duration=10,
                            out=tmp_path / "a.mp4", **kw)
    assert not any(c[0] == "submit" for c in pages[0].calls)


async def test_a_different_model_after_the_job_is_a_warning(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("kick off this 1 video generation, costing 20 credits?",
                                      Quote(1, "video", 20)))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="omni-1.2-flash",
                                 max_credits=20, out=tmp_path / "a.mp4", **kw)
    assert "Flow made the video with veo-3.1-lite, not omni-1.2-flash" in result["warnings"]



async def test_a_refusal_before_approve_rejects_and_is_not_spent(logged_in_profile, tmp_path):
    # Live: "could not find exactly one Approve option; nothing was spent" came with a
    # "credits were spent" hint, and Flow's request was left waiting.
    kw, pages, _ = harness(approve_error=BrowserError(
        "could not find exactly one waiting Approve option; nothing was spent", hint="re-run"))
    with pytest.raises(BrowserError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert info.value.hint == "re-run" and ("reject",) in pages[0].calls



async def test_a_free_image_is_downloaded_without_approval(logged_in_profile, tmp_path):
    # Plan F: Flow generates free images at once; there is nothing to approve (live).
    from aistudio._flow.rows import Generated

    made = (Generated("g1", "success", "image", "Nano Banana 2.1", "16:9"),
            Generated("g2", "failed", "image", "Nano Banana 2.1", "16:9"))
    kw, pages, _ = harness(turn=AgentTurn("I've generated it.", None, generated=made),
                           credit_values=(1010, 1010))
    result = await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                                 out=tmp_path / "x.png", **kw)
    assert result["status"] == "done" and result["credits_spent"] == 0
    assert [f["media_id"] for f in result["files"]] == ["g1"] and (tmp_path / "x.png").exists()
    assert any("without asking" in w for w in result["warnings"])
    assert any("g2" in w for w in result["warnings"])
    assert not any(c[0] == "approve" for c in pages[0].calls)  # reject only clears leftovers
    # Live 2026-11-02: the generation can come in a later reply, and with a character attached
    # the reply ended past 90 s; an image run waits longer for it.
    assert pages[0].expect_generation is True and pages[0].reply_timeout_s == 240.0


async def test_a_video_run_does_not_wait_for_a_free_generation(logged_in_profile, tmp_path):
    kw, pages, _ = harness(turn=AgentTurn("Which apple?", None))
    with pytest.raises(AgentReplyError):
        await flow_generate(logged_in_profile(), "video", "an apple", out=tmp_path / "x.mp4",
                            **kw)
    assert pages[0].expect_generation is False and pages[0].reply_timeout_s == 90.0


async def test_a_reply_with_nothing_made_is_still_an_agent_reply(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("Which apple?", None))
    with pytest.raises(AgentReplyError):
        await flow_generate(logged_in_profile(), "image", "a lemon", out=tmp_path / "x.png", **kw)


async def test_credits_are_read_before_and_a_different_charge_warns(logged_in_profile, tmp_path):
    kw, _, _ = harness(credit_values=(1060, 1040))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert any("20" in w and "10" in w for w in result["warnings"])
    kw, _, _ = harness(credit_values=(1050, 1040))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "b.mp4", **kw)
    assert "warnings" not in result



async def test_flow_generate_calls_on_start_before_the_browser(logged_in_profile, tmp_path):
    # Plan E review M7: the use case itself, not only the CLI fake.
    kw, _, opened = harness()
    seen = []
    await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                        duration=8, out=tmp_path / "a.mp4",
                        on_start=lambda: seen.append(list(opened)), **kw)
    assert seen == [[]] and opened == ["minimized"]
    with pytest.raises(ValidationError):
        await flow_generate(logged_in_profile(), "video", "an apple", duration=99,
                            model="veo-3.1-lite", out=tmp_path / "b.mp4",
                            on_start=lambda: seen.append("late"), **kw)
    assert "late" not in seen



async def test_a_free_run_restores_the_settings_before_leaving_the_project(logged_in_profile,
                                                                         tmp_path):
    # Live: reading credits opens Flow's home page, and restoring the settings needs the
    # project page, so the restore failed and left the user's default changed.
    from aistudio._flow.rows import Generated

    made = (Generated("g1", "success", "image", "Nano Banana 2.1", "16:9"),)
    kw, pages, _ = harness(turn=AgentTurn("done", None, generated=made), credit_values=(5, 5))
    await flow_generate(logged_in_profile(), "image", "a lemon", count=2, out=tmp_path, **kw)
    calls = pages[0].calls
    image_defaults = Defaults("Nano Banana 2.1", "16:9", 1, asks=True)
    restore = max(i for i, c in enumerate(calls) if c == ("apply", image_defaults))
    assert restore < max(i for i, c in enumerate(calls) if c == ("credits",))


async def test_a_free_run_names_the_settings_model_when_flow_does_not(logged_in_profile,
                                                                     tmp_path):
    from aistudio._flow.rows import Generated

    made = (Generated("g1", "success", "image", None, None),)
    kw, _, _ = harness(turn=AgentTurn("done", None, generated=made),
                       defaults=Defaults("Nano Banana 2.1", "16:9", 1, asks=True),
                       credit_values=(5, 5))
    result = await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                                 out=tmp_path / "x.png", **kw)
    assert result["model"] == "nano-banana-2.1"



async def test_a_quote_flow_did_not_show_is_not_declined(logged_in_profile, tmp_path):
    # Plan F review I2: pressing nothing must not be reported as declined.
    kw, _, _ = harness(rejected=0)
    result = await flow_generate(logged_in_profile(), "video", "an apple",
                                 model="veo-3.1-lite", duration=8, out=tmp_path / "a.mp4", **kw)
    assert result["declined"] is False
    assert any("never Approve" in w for w in result["warnings"])


async def test_a_free_run_needs_something_of_the_kind_asked(logged_in_profile, tmp_path):
    # Plan F review I1: an image made for a video run is not "done".
    from aistudio._flow.rows import Generated

    made = (Generated("g1", "success", "image", "Nano Banana 2.1", "16:9"),)
    kw, pages, _ = harness(turn=AgentTurn("done", None, generated=made), credit_values=(5, 5))
    with pytest.raises(AgentReplyError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, out=tmp_path / "a.mp4", **kw)
    assert "no video" in info.value.message and "g1" in info.value.message


async def test_a_free_run_declines_anything_left_waiting(logged_in_profile, tmp_path):
    from aistudio._flow.rows import Generated

    made = (Generated("g1", "success", "image", "Nano Banana 2.1", "16:9"),)
    kw, pages, _ = harness(turn=AgentTurn("done", None, generated=made), credit_values=(5, 5),
                           defaults=Defaults("Nano Banana 2.1", "16:9", 1, asks=True))
    await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                        out=tmp_path / "x.png", **kw)
    assert ("reject",) in pages[0].calls and not any(c[0] == "approve" for c in pages[0].calls)


async def test_nano_banana_3_zero_credit_chat_ask_is_answered_yes(logged_in_profile, tmp_path):
    asked = ("I will generate 1 image using Nano Banana 3 in 16:9 aspect ratio. "
             "Generating 1 image will cost 0 credits (Free). Do you want to proceed?")
    kw, pages, _ = harness(
        turn=[AgentTurn(asked, None, chat_ask=chat_ask(asked)),
              AgentTurn("Here it is.", None, generated=made(("g1", "Nano Banana 3")))],
        credit_values=(1010, 1010),
    )
    result = await flow_generate(logged_in_profile(), "image", "a lemon", model="nano-banana-3",
                                 resolution="2k", thinking="high", out=tmp_path / "x.png", **kw)
    assert result["status"] == "done" and result["model"] == "nano-banana-3"
    assert result["credits_spent"] == 0
    assert [f["media_id"] for f in result["files"]] == ["g1"]
    assert [c for c in pages[0].calls if c[0] == "submit"][-1] == ("submit", "yes")


async def test_nano_banana_3_priced_chat_ask_without_budget_only_quotes(logged_in_profile,
                                                                        tmp_path):
    asked = ("I will generate 1 image using Nano Banana 3 in 16:9 aspect ratio. "
             "Generating 1 image will cost 4 credits. Do you want to proceed?")
    turn = AgentTurn(asked, Quote(1, "image", 4), chat_ask=chat_ask(asked), quote_source="chat")
    kw, pages, _ = harness(turn=turn)
    result = await flow_generate(logged_in_profile(), "image", "a lemon", model="nano-banana-3",
                                 out=tmp_path / "x.png", **kw)
    assert result["status"] == "quoted" and result["credits"] == 4
    assert result["quote_source"] == "chat"
    assert ("reject",) in pages[0].calls and not pages[0].started
    assert not any(c[0] in ("approve", "chat yes") for c in pages[0].calls)
    assert ("submit", "yes") not in pages[0].calls



async def test_a_paid_run_ignores_media_that_existed_before_it(logged_in_profile, tmp_path):
    kw, pages, _ = harness()
    await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                        duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "old1" in pages[0].known



def made(*items):
    from aistudio._flow.rows import Generated

    return tuple(Generated(media_id, "success", "image", model, "16:9")
                 for media_id, model in items)


async def test_an_unverified_model_is_noted(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("done", None, generated=made(("g1", None))),
                       credit_values=(5, 5))
    result = await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                                 out=tmp_path / "x.png", **kw)
    assert any("did not name the model" in w for w in result["warnings"])


async def test_a_free_stream_still_running_is_a_timeout(logged_in_profile, tmp_path):
    from aistudio.exceptions import WaitTimeoutError

    kw, _, _ = harness(turn=AgentTurn("I'm going to generate", None, generating=True))
    with pytest.raises(WaitTimeoutError) as info:
        await flow_generate(logged_in_profile(), "image", "a lemon", out=tmp_path / "x.png", **kw)
    assert "still generating" in info.value.message and "re-running" in info.value.hint
    assert "charged" not in info.value.hint  # credits were not read (plan H review M3)


async def test_a_reply_without_a_quote_rejects_what_waits(logged_in_profile, tmp_path):
    # Live (2026-11-02): a request Flow showed but aistudio could not read stayed waiting
    kw, pages, _ = harness(turn=AgentTurn("costing 10 credits?", None))
    with pytest.raises(AgentReplyError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert ("reject",) in pages[0].calls and not pages[0].started
    assert "nothing was spent" in info.value.hint


async def test_a_lost_reply_says_so(logged_in_profile, tmp_path):
    kw, pages, _ = harness(turn=AgentTurn("costing 10 credits?", None, lost=True))
    with pytest.raises(AgentReplyError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "never reached aistudio" in info.value.message
    assert ("reject",) in pages[0].calls and "re-run" in info.value.hint


async def test_unusual_activity_is_a_rate_limit_not_a_prompt_problem(logged_in_profile, tmp_path):
    # Live (2026-11-05), after several runs in a row: Flow's agent refused every request
    text = ("error We noticed some unusual activity. Note that browser extensions that modify the "
            "page may cause issues. Please visit the Help Center for more information. Try again")
    kw, pages, _ = harness(turn=AgentTurn(text, None))
    with pytest.raises(RateLimitError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "unusual activity" in info.value.message
    assert "nothing was spent" in info.value.hint and "wait" in info.value.hint
    assert "rephrase" not in info.value.hint
    assert ("reject",) in pages[0].calls and not pages[0].started


async def test_too_many_running_is_a_rate_limit(logged_in_profile, tmp_path):
    # Live (2026-11-05), seconds after a video finished
    text = "error Too many generations are running. Please wait and try again. Try again"
    kw, pages, _ = harness(turn=AgentTurn(text, None))
    with pytest.raises(RateLimitError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert "too many generations" in info.value.message
    assert "nothing was spent" in info.value.hint and "rephrase" not in info.value.hint
    assert ("reject",) in pages[0].calls and not pages[0].started


def image(media_id, *, created, status=3):
    return dataclasses.replace(DONE, media_id=media_id, model_key=None, seconds=None,
                               video_url=None, status=status, created=created)


SENT = int(NOW.timestamp())
OLD = image("old1", created=SENT - 3600)


async def test_a_lost_free_reply_finds_the_new_image_in_the_project(logged_in_profile, tmp_path):
    # Live (2026-11-02): Flow said "I've generated the image" and the image was in the project,
    # but the reply never reached aistudio (Chrome can drop a reply body): it was a TIMEOUT
    after = ProjectContents({"old1": "x", "n1": "Mila on the bench"},
                            [OLD, image("n1", created=SENT + 90)])
    kw, pages, _ = harness(turn=AgentTurn("I've generated the image", None, generating=True),
                           credit_values=(5, 5),
                           project=[ProjectContents({"old1": "x"}, [OLD]), after])
    result = await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                                 out=tmp_path / "x.png", **kw)
    assert result["status"] == "done"
    assert [f["media_id"] for f in result["files"]] == ["n1"]
    assert any("found it in the project" in w for w in result["warnings"])
    assert ("details", "n1") in pages[0].calls


async def test_a_listed_image_with_no_status_but_a_size_counts_as_finished(logged_in_profile,
                                                                         tmp_path):
    # Live 2026-11-23 (ShardX profile): the project list gave the finished image no status
    new = dataclasses.replace(image("n1", created=SENT + 90, status=None), size=822427)
    after = ProjectContents({"old1": "x", "n1": "a lemon"}, [OLD, new])
    kw, pages, _ = harness(turn=AgentTurn("I will generate 1 image", None, generating=True),
                           credit_values=(5, 5),
                           project=[ProjectContents({"old1": "x"}, [OLD]), after])
    result = await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                                 out=tmp_path / "x.png", **kw)
    assert [f["media_id"] for f in result["files"]] == ["n1"]


async def test_a_listed_image_with_no_status_and_no_size_is_still_running(logged_in_profile,
                                                                         tmp_path):
    from aistudio.exceptions import WaitTimeoutError

    waiting = dataclasses.replace(image("n1", created=SENT + 90, status=None), size=None)
    kw, pages, _ = harness(turn=AgentTurn("Generating", None, generating=True),
                           project=[ProjectContents({"old1": "x"}, [OLD]),
                                    ProjectContents({"old1": "x", "n1": "y"}, [OLD, waiting])])
    with pytest.raises(WaitTimeoutError):
        await flow_generate(logged_in_profile(), "image", "a lemon", out=tmp_path / "x.png", **kw)


async def test_a_lost_free_reply_with_the_image_still_running_is_a_timeout(logged_in_profile,
                                                                         tmp_path):
    from aistudio.exceptions import WaitTimeoutError

    running = ProjectContents({"old1": "x", "n1": "y"},
                              [OLD, image("n1", created=SENT + 90, status=2)])
    kw, pages, _ = harness(turn=AgentTurn("Generating", None, generating=True),
                           project=[ProjectContents({"old1": "x"}, [OLD]), running])
    with pytest.raises(WaitTimeoutError) as info:
        await flow_generate(logged_in_profile(), "image", "a lemon", out=tmp_path / "x.png", **kw)
    assert "still generating" in info.value.message
    assert not any(call[0] == "details" for call in pages[0].calls)


async def test_charge_wording_is_neutral(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("done", None, generated=made(("g1", "Nano Banana 2.1"))),
                       credit_values=(10, 8))
    result = await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                                 out=tmp_path / "x.png", **kw)
    assert any(w.startswith("credits fell by 2 during this run") for w in result["warnings"])


async def test_a_failed_credit_read_does_not_block_a_quote(logged_in_profile, tmp_path):
    kw, _, _ = harness(credit_values=(BrowserError("menu did not open"), 1040))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, out=tmp_path / "a.mp4", **kw)
    assert result["status"] == "quoted"
    assert any("could not read Flow credits before" in w for w in result["warnings"])


async def test_a_hint_never_starts_with_a_separator(logged_in_profile, tmp_path):
    kw, _, _ = harness(approve_error=BrowserError("found 2 waiting Approve options; nothing was "
                                                  "spent"), rejected=0)
    with pytest.raises(BrowserError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert info.value.hint and not info.value.hint.startswith(";")


async def test_free_media_beside_a_quote_are_mentioned(logged_in_profile, tmp_path):
    turn = AgentTurn(TEXT, Quote(1, "video", 10), generated=made(("g7", "Nano Banana 2.1")))
    kw, _, _ = harness(turn=turn)
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, out=tmp_path / "a.mp4", **kw)
    assert any("g7" in w for w in result["warnings"])


async def test_saving_errors_keep_the_free_runs_warnings(logged_in_profile, tmp_path):
    kw, _, _ = harness(turn=AgentTurn("done", None, generated=made(("g1", "Nano Banana 2.1"))),
                       credit_values=(5, 5))

    async def broken(url):
        raise NetworkError("download failed")

    kw["downloader"] = broken
    with pytest.raises(NetworkError) as info:
        await flow_generate(logged_in_profile(), "image", "a lemon", count=1,
                            out=tmp_path / "x.png", **kw)
    assert "without asking" in info.value.hint



async def test_a_failed_restore_is_reported_on_a_quote_and_on_errors(logged_in_profile, tmp_path):
    # Plan H review I2: the restore warning came after the result was built.
    kw, _, _ = harness(restore_error=BrowserError("tune panel"))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, out=tmp_path / "a.mp4", **kw)
    assert any("could not restore" in w and "tune panel" in w for w in result["warnings"])
    kw, _, _ = harness(restore_error=BrowserError("tune panel"))
    with pytest.raises(OverBudgetError) as info:
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=5, out=tmp_path / "b.mp4", **kw)
    assert "could not restore" in info.value.hint



async def test_a_failed_restore_is_retried_after_a_reload(logged_in_profile, tmp_path):
    # Live: after a 10-minute wait the restore failed once; a fresh page is tried before warning.
    kw, pages, _ = harness(restore_error=BrowserError("did not save"), restore_fails=1)
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, out=tmp_path / "a.mp4", **kw)
    assert not any("could not restore" in w for w in result.get("warnings", []))
    calls = pages[0].calls
    assert calls[-1] == ("apply", OMNI) and ("open", calls[-2][1]) == calls[-2]



async def test_restore_reasons_are_both_kept(logged_in_profile, tmp_path):
    # Plan I review M6: the first failure's reason is the unexplained one; keep it.
    kw, pages, _ = harness(restore_error=BrowserError("did not save"))
    original = kw["page_factory"]

    def factory(ui):
        page = original(ui)
        opens = {"n": 0}
        real_open = page.open_project

        async def open_project(pid):
            opens["n"] += 1
            if opens["n"] > 1:  # the reload for the retry fails differently
                raise BrowserError("project did not open")
            await real_open(pid)

        page.open_project = open_project
        return page

    kw["page_factory"] = factory
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, out=tmp_path / "a.mp4", **kw)
    note = next(w for w in result["warnings"] if "could not restore" in w)
    assert "did not save" in note and "project did not open" in note


async def test_a_retried_restore_says_the_first_attempt_failed(logged_in_profile, tmp_path):
    kw, _, _ = harness(restore_error=BrowserError("did not save"), restore_fails=1)
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, out=tmp_path / "a.mp4", **kw)
    assert any("restored on a second try" in w and "did not save" in w
               for w in result["warnings"])


async def test_an_unfinished_reply_is_a_timeout_not_nothing_spent(logged_in_profile, tmp_path):
    from aistudio.exceptions import WaitTimeoutError

    kw, _, _ = harness(turn=AgentTurn("Generating…", None, generating=True, answered=False),
                       defaults=Defaults("Nano Banana 2.1", "16:9", 1, asks=True))
    with pytest.raises(WaitTimeoutError) as info:
        await flow_generate(logged_in_profile(), "image", "a lemon", out=tmp_path / "x.png", **kw)
    assert "had not finished replying" in info.value.message
    assert "check the project in Flow" in info.value.hint
    assert "never Approve" in info.value.hint  # a quote may still arrive (review M7)


ASKED = ("I will generate 2 images using Nano Banana 2.1 in 3:4 aspect ratio, using the attached "
         "image. Generating 2 images will cost 0 credits (Free). Do you want to proceed?")


async def test_a_free_question_is_answered_yes_and_followed(logged_in_profile, tmp_path):
    # Live 2026-12-04: Flow asked in chat text for 0 credits and waited; aistudio waited 240 s
    # for a generation that only a "yes" starts.
    from aistudio._flow.page import chat_ask
    from aistudio._flow.rows import Generated

    made = (Generated("g1", "success", "image", "Nano Banana 2.1", "3:4"),
            Generated("g2", "success", "image", "Nano Banana 2.1", "3:4"))
    kw, pages, _ = harness(turn=[AgentTurn(ASKED, None, chat_ask=chat_ask(ASKED)),
                                 AgentTurn("Here they are.", None, generated=made)],
                           credit_values=(1010, 1010))
    (tmp_path / "out").mkdir()
    result = await flow_generate(logged_in_profile(), "image", "a match girl", count=2,
                                 aspect="3:4", out=tmp_path / "out", **kw)
    assert result["status"] == "done" and result["credits_spent"] == 0
    assert [f["media_id"] for f in result["files"]] == ["g1", "g2"]
    assert [c for c in pages[0].calls if c[0] == "submit"][-1] == ("submit", "yes")
    assert any("aistudio said yes" in w for w in result["warnings"])
    assert not any("without asking" in w for w in result["warnings"])


async def test_a_free_question_for_something_else_is_not_answered(logged_in_profile, tmp_path):
    from aistudio._flow.page import chat_ask

    kw, pages, _ = harness(turn=[AgentTurn(ASKED, None, chat_ask=chat_ask(ASKED))])
    with pytest.raises(AgentReplyError) as info:
        await flow_generate(logged_in_profile(), "image", "a match girl", count=1,
                            out=tmp_path / "x.png", **kw)
    assert "2 images, not 1" in info.value.message
    assert ("submit", "yes") not in pages[0].calls and ("reject",) in pages[0].calls



def _priced(credits):
    text = TEXT + f" Generating 1 video will cost {credits} credits. Do you want to proceed?"
    asked = chat_ask(text)
    return AgentTurn(text, Quote(1, "video", credits), chat_ask=asked, quote_source="chat")


async def test_a_priced_chat_question_within_budget_is_answered_yes(logged_in_profile, tmp_path):
    # The user's call (2026-12-04): a paid question in Flow's chat is answered too, when it fits
    # the --max-credits they gave.
    kw, pages, _ = harness(turn=_priced(10))
    result = await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                                 duration=8, max_credits=10, out=tmp_path / "a.mp4", **kw)
    assert result["status"] == "done" and result["quote_source"] == "chat"
    assert ("chat yes", 10) in pages[0].calls
    assert not any(c[0] == "approve" for c in pages[0].calls)


async def test_a_priced_chat_question_over_budget_is_declined(logged_in_profile, tmp_path):
    kw, pages, _ = harness(turn=_priced(10))
    with pytest.raises(OverBudgetError):
        await flow_generate(logged_in_profile(), "video", "an apple", model="veo-3.1-lite",
                            duration=8, max_credits=5, out=tmp_path / "a.mp4", **kw)
    assert ("reject",) in pages[0].calls
    assert not any(c[0] == "chat yes" for c in pages[0].calls)


@pytest.mark.parametrize("named, credits, budget, approved", [
    ("at 360p resolution, ", 8, 24, True),
    ("", 8, 24, False),
    ("of grainy 360p footage, ", 24, 24, False),  # the prompt's own words, at the 720p price
    ("", 24, 8, False),  # over budget too: a bigger budget is not the answer
])
async def test_a_360p_clip_is_approved_only_when_the_plan_is_360p(
        logged_in_profile, tmp_path, named, credits, budget, approved):
    # The message is the only place the resolution is set: an ignored 360p costs three times more.
    kw, pages, _ = harness(turn=AgentTurn(
        f"a video using Omni 1.2 Flash, {named}costing {credits} credits?",
        Quote(1, "video", credits)))
    run = flow_generate(logged_in_profile(), "video", "an apple", model="omni-1.2-flash",
                        duration=8, resolution="360p", max_credits=budget, out=tmp_path / "a.mp4",
                        **kw)
    if approved:
        await run
    else:
        with pytest.raises(PlanMismatchError):
            await run
    assert any(c[0] == "approve" for c in pages[0].calls) is approved
