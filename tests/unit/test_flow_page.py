import dataclasses
import re

import pytest

from aistudio._browser.ui import CapturedResponse
from aistudio._flow.page import (
    AGENT_MESSAGE,
    AGENT_SETTINGS,
    ASKS_FIRST,
    NEW_SESSION,
    PERMISSION_LAST,
    PROMPT_EDITOR,
    TUNE,
    Defaults,
    FlowPage,
)
from aistudio._flow.rows import Quote
from aistudio.exceptions import NotFoundError
from tests.unit.test_flow_rows import CREATED, MEDIA, batch, permission, record, stream

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"
QUOTED = ("I'm going to generate an 8-second video using Veo 3.1 - Lite. Would you like me to "
          "kick off this 1 video generation, costing 10 credits? Approve Always approve Reject")


ASKING = "Would you like me to kick off this 1 video generation, costing 10 credits? Approve"

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


def poll(rpcid, payload):
    return CapturedResponse(rpcid, 200, batch(rpcid, payload), "")


async def test_open_project_waits_for_the_editor_and_checks_the_url(fake_ui):
    ui = fake_ui(url=f"https://flow.google.com/project/{PID}")
    await FlowPage(ui).open_project(PID)
    assert ui.ops == [("goto", f"https://flow.google.com/project/{PID}"),
                      ("wait_for", PROMPT_EDITOR)]
    with pytest.raises(NotFoundError):
        await FlowPage(fake_ui(missing={PROMPT_EDITOR})).open_project(PID)


async def test_a_project_that_lands_elsewhere_is_not_found(fake_ui):
    # e.g. a deleted project redirecting to another page that also has the editor
    ui = fake_ui(url="https://flow.google.com/project/11111111-1111-1111-1111-111111111111")
    with pytest.raises(NotFoundError):
        await FlowPage(ui).open_project(PID)


async def test_create_project_names_it_and_returns_its_id(fake_ui):
    ui = fake_ui(url=f"https://flow.google.com/project/{PID}")
    assert await FlowPage(ui).create_project("aistudio") == PID
    assert ("fill", "textbox", "Editable text", "aistudio") in ui.ops
    assert ("press", "textbox", "Editable text", "Enter") in ui.ops


async def test_create_project_survives_a_redirect_while_the_page_is_read(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(url=f"https://flow.google.com/project/{PID}")
    reads = []

    async def visible(role, name, *, exact=False):
        reads.append(name)
        if len(reads) == 1:
            raise BrowserError("the page moved on")
        return True

    ui.visible = visible
    assert await FlowPage(ui).create_project("aistudio") == PID and len(reads) >= 2


async def test_create_project_names_the_made_project_when_naming_fails(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(url=f"https://flow.google.com/project/{PID}")

    async def fail(*_args):
        raise BrowserError("textbox 'Editable text' not found")

    ui.fill = fail
    with pytest.raises(BrowserError) as err:
        await FlowPage(ui).create_project("My film")
    assert PID in str(err.value) and "makes another project" in (err.value.hint or "")


async def test_read_defaults_for_video(fake_ui):
    ui = fake_ui(inner={("button", "Video generation default model"): ["Omni 1.1 Flash "
                                                                       "arrow_drop_down"]},
                 checks={("radio", r"(^|\s)9:16$", 1): [True], ("radio", r"^x2$", 1): [True]},
                 url=f"https://flow.google.com/project/{PID}")
    defaults = await FlowPage(ui).read_defaults("video")
    assert defaults == Defaults("Omni 1.1 Flash", "9:16", 2)
    assert defaults.asks is False  # not scripted as "Always": treated as not asking
    # Live 2026-11-02: the top bar's "Settings" (View settings) comes first; the agent's
    # settings button is the prompt box's, the last one.
    assert ui.ops[0] == ("activate", "button", TUNE, -1)


async def test_apply_defaults_opens_the_agent_settings_too(fake_ui):
    from aistudio._flow.page import Defaults as D

    ui = fake_ui({"Kcr7Ub": [rpc_ok("Kcr7Ub")]},
                 inner={("button", "Image generation default model"): ["Nano Banana 2.1"]},
                 checks={("radio", r"(^|\s)9:16$", 0): [True], ("radio", r"^x1$", 0): [True]},
                 url=f"https://flow.google.com/project/{PID}")
    await FlowPage(ui).apply_defaults("image", D("Nano Banana 2.1", "9:16", 1))
    tune = [op for op in ui.ops if op[:3] == ("activate", "button", TUNE)]
    assert tune and all(op[3] == -1 for op in tune)


def rpc_ok(method):
    from aistudio._browser.ui import CapturedResponse

    return CapturedResponse(method, 200, "", "")


async def test_read_defaults_reports_whether_flow_asks_before_spending(fake_ui):
    ui = fake_ui(inner={("button", "Video generation default model"): ["Omni 1.1 Flash"]},
                 checks={("radio", r"(^|\s)16:9$", 1): [True], ("radio", r"^x1$", 1): [True],
                         ("radio", ASKS_FIRST.pattern, 0): [True]},
                 url=f"https://flow.google.com/project/{PID}")
    assert (await FlowPage(ui).read_defaults("video")).asks is True


async def test_new_session(fake_ui):
    ui = fake_ui()
    await FlowPage(ui).new_session()
    assert ui.ops == [("activate", "button", NEW_SESSION, 0)]


def chat(text):
    return CapturedResponse("StreamChat", 200, text, "")


async def test_the_quote_comes_from_flows_structured_request(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream(permission(cost=10)))]},
                 texts={PROMPT_EDITOR: ["Generate exactly 1 video."],
                        AGENT_MESSAGE: ["Would you like me to kick off this 1 video generation, "
                                        "costing 1 credit? (echoed prompt text)"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 video.")
    assert ui.ops == [("type", PROMPT_EDITOR, "Generate exactly 1 video."), ("key", "Enter")]
    assert turn.quote == Quote(1, "video", 10)  # never the text's "1 credit"


async def test_a_reply_without_a_permission_request_has_no_quote(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream([[None, [["c", None, None, ["open_chat_panel"]]]]]))]},
                 texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["Which style would you like?"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x", timeout_s=60)
    assert turn.quote is None and turn.text == "Which style would you like?"


async def test_approve_presses_only_the_single_approve_option(fake_ui):
    done = record(status=3)
    ui = fake_ui({"jwpduf": [poll("jwpduf", [None, 1040, [record(status=2, with_links=False)]])],
                  "as29s": [poll("as29s", done)]},
                 texts={PERMISSION_LAST: [ASKING]})
    outcome = await FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30).approve_and_follow(
        count=1, credits=10, timeout_s=60, kind="video")
    assert ("activate", "radio", "Approve", 0) in ui.ops
    assert [m.media_id for m in outcome.media] == [MEDIA]
    assert (outcome.credits_left, outcome.timed_out) == (1040, False)


async def test_a_late_running_poll_does_not_undo_done(fake_ui):
    ui = fake_ui({"as29s": [poll("as29s", record(status=3))],
                  "jwpduf": [poll("jwpduf", [None, 1040, [record(status=2, with_links=False)]])]},
                 texts={PERMISSION_LAST: [ASKING]})
    outcome = await FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30).approve_and_follow(
        count=1, credits=10, timeout_s=60, kind="video")
    assert not outcome.timed_out and outcome.media[0].status == 3


async def test_follow_times_out_with_what_it_saw(fake_ui):
    ui = fake_ui({"jwpduf": [poll("jwpduf", [None, 1040, [record(status=2, with_links=False)]])]},
                 texts={PERMISSION_LAST: [ASKING]})
    page = FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30)
    outcome = await page.approve_and_follow(count=1, credits=10, timeout_s=5, kind="video")
    assert outcome.timed_out and [m.media_id for m in outcome.media] == [MEDIA]
    assert page.paid_media == [MEDIA]


async def test_older_media_in_the_project_is_never_taken_for_this_job(fake_ui):
    old = "00000000-0000-0000-0000-000000000000"
    ui = fake_ui({"as29s": [poll("as29s", record(media_id=old, created=CREATED - 86_400)),
                            poll("as29s", record(status=3))],
                  "bOKtO": [poll("bOKtO", record(media_id=old, status=7,
                                                 created=CREATED - 86_400))]},
                 texts={PERMISSION_LAST: [ASKING]})
    outcome = await FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30).approve_and_follow(
        count=1, credits=10, timeout_s=60, kind="video")
    assert [m.media_id for m in outcome.media] == [MEDIA] and not outcome.timed_out


async def test_a_video_is_ready_only_with_its_video_link(fake_ui):
    poster_only = record(status=3)
    poster_only[5][11] = None  # no video link yet, only the poster image
    ui = fake_ui({"jwpduf": [poll("jwpduf", [None, 1040, [poster_only]])]},
                 texts={PERMISSION_LAST: [ASKING]})
    outcome = await FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30).approve_and_follow(
        count=1, credits=10, timeout_s=5, kind="video")
    assert outcome.timed_out


# Live 2026-11-23: the agent panel's gear is "Agent settings" and opens a list, not the tune panel.
IMAGE_ROW = ("button", r"^Image defaults\b")
VIDEO_ROW = ("button", r"^Video defaults\b")
GEAR = {("button", AGENT_SETTINGS): [True]}
ALWAYS = ("radio", ASKS_FIRST.pattern, 0)
IMAGE_SHOWN = "image Image defaults \U0001f34c Nano Banana 2.1, 16:9, 2 outputs arrow_forward"


def model_radio(label):
    return ("radio", rf"(?:^|\s){re.escape(label)}(?:\s+Leaving\b.*)?$", 0)


async def test_read_defaults_from_the_agent_settings_list(fake_ui):
    ui = fake_ui(visible=GEAR, inner={IMAGE_ROW: [IMAGE_SHOWN]}, checks={ALWAYS: [True]},
                 url=f"https://flow.google.com/project/{PID}")
    defaults = await FlowPage(ui).read_defaults("image")
    assert defaults == Defaults("Nano Banana 2.1", "16:9", 2)
    assert defaults.asks is True
    assert ui.ops[0] == ("activate", "button", AGENT_SETTINGS, 0)
    assert not [op for op in ui.ops if op[:3] == ("activate", "button", TUNE)]
    assert ui.ops[-2:] == [("goto", f"https://flow.google.com/project/{PID}"),
                           ("wait_for", PROMPT_EDITOR)]  # a reload closes the list


async def test_read_video_defaults_from_the_list_with_one_output(fake_ui):
    ui = fake_ui(visible=GEAR,
                 inner={VIDEO_ROW: ["videocam Video defaults Omni 1.2 Flash, 9:16, 1 output "
                                    "arrow_forward"]},
                 checks={ALWAYS: [False]},
                 url=f"https://flow.google.com/project/{PID}")
    defaults = await FlowPage(ui).read_defaults("video")
    assert defaults == Defaults("Omni 1.2 Flash", "9:16", 1)
    assert defaults.asks is False


async def test_a_list_row_that_reads_otherwise_is_an_error(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(visible=GEAR, inner={IMAGE_ROW: ["image Image defaults arrow_forward"]},
                 url=f"https://flow.google.com/project/{PID}")
    with pytest.raises(BrowserError) as info:
        await FlowPage(ui).read_defaults("image")
    assert "defaults" in info.value.message


def test_a_defaults_row_gives_model_aspect_and_count():
    from aistudio._flow.page import _defaults_row

    assert _defaults_row(IMAGE_SHOWN) == ("Nano Banana 2.1", "16:9", 2)
    assert _defaults_row("Video defaults Veo 3.1 - Lite, 9:16, 1 output") == (
        "Veo 3.1 - Lite", "9:16", 1)
    assert _defaults_row("Video defaults Omni 1.1 Flash Leaving Dec 5, 16:9, 4 outputs") == (
        "Omni 1.1 Flash", "16:9", 4)
    assert _defaults_row("Add new") is None


async def test_apply_defaults_in_the_list_picks_what_differs_and_saves_each_choice(fake_ui):
    ui = fake_ui({"Kcr7Ub": [SAVED, SAVED]}, visible=GEAR,
                 inner={VIDEO_ROW: ["videocam Video defaults Veo 3.1 - Lite, 9:16, 2 outputs "
                                    "arrow_forward"]},
                 checks={model_radio("Veo 3.1 - Lite"): [False],
                         ("radio", r"(^|\s)9:16$", 0): [False],
                         ("radio", r"^x2$", 0): [True], ALWAYS: [True]},
                 url=f"https://flow.google.com/project/{PID}")
    await FlowPage(ui).apply_defaults("video", Defaults("Veo 3.1 - Lite", "9:16", 2))
    ops = ui.ops
    # the model radios ignore Enter: a click event; the aspect radio takes Enter; x2 was set
    assert ("dispatch", "radio", model_radio("Veo 3.1 - Lite")[1]) in ops
    assert ("activate", "radio", r"(^|\s)9:16$", 0) in ops
    assert not [op for op in ops if op[:3] == ("activate", "radio", r"^x2$")]
    assert ops.index(("activate", "button", r"^Video defaults\b", 0)) > ops.index(
        ("activate", "button", AGENT_SETTINGS, 0))
    # no Save in this layout, and no tune panel button
    assert not [op for op in ops if op[:3] in (("activate", "button", "Save"),
                                               ("activate", "button", TUNE))]


async def test_image_aspect_is_picked_from_the_aspect_menu(fake_ui):
    # Live 2026-12-04: Image defaults has no aspect radios; "Aspect ratio: 16:9" opens a menu
    # of menuitemradio items ("1:1 Profile"). Each choice still saves at once (Kcr7Ub).
    ui = fake_ui({"Kcr7Ub": [SAVED, SAVED]},
                 visible={**GEAR, ("button", r"^Aspect ratio: "): [True],
                          ("button", r"^Aspect ratio: 1:1$"): [False, True]},
                 inner={IMAGE_ROW: ["image Image defaults \U0001f34c Nano Banana 2.1, 1:1, "
                                    "1 output arrow_forward"]},
                 checks={model_radio("Nano Banana 2.1"): [True], ("radio", r"^x1$", 0): [False],
                         ALWAYS: [True]},
                 url=f"https://flow.google.com/project/{PID}")
    await FlowPage(ui).apply_defaults("image", Defaults("Nano Banana 2.1", "1:1", 1))
    ops = ui.ops
    menu = ops.index(("activate", "button", r"^Aspect ratio: ", 0))
    assert ops[menu + 1] == ("dispatch", "menuitemradio", r"^1:1(?:\s|$)")
    assert ops.index(("activate", "radio", r"^x1$", 0)) > menu  # the count after the aspect
    assert not [op for op in ops if op[1:3] == ("radio", r"(^|\s)1:1$")]  # no aspect radio


def test_an_aspect_item_matches_its_ratio_only():
    from aistudio._flow.page import _aspect_item

    assert _aspect_item("1:1").search("1:1 Profile")
    assert not _aspect_item("1:1").search("21:9 Cinematic")
    assert not _aspect_item("1:1").search("1:16")


def test_the_model_radio_matches_its_leaving_note_but_not_a_longer_name():
    pattern = re.compile(model_radio("Nano Banana 2.1")[1])
    assert pattern.search("\U0001f34c Nano Banana 2.1")
    assert pattern.search("Nano Banana 2.1 Leaving Dec 5")
    assert not pattern.search("\U0001f34c Nano Banana 2.1 Lite")
    assert not re.compile(model_radio("Nano Banana 2")[1]).search("\U0001f34c Nano Banana 2.1")


async def test_a_list_choice_flow_never_saves_is_an_error(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(visible=GEAR, checks={model_radio("Veo 3.1 - Lite"): [False]},
                 url=f"https://flow.google.com/project/{PID}")
    with pytest.raises(BrowserError) as info:
        await FlowPage(ui, now=Clock()).apply_defaults("video", Defaults("Veo 3.1 - Lite",
                                                                         "9:16", 2))
    assert "save" in info.value.message


async def test_list_settings_that_do_not_take_effect_are_an_error(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui({"Kcr7Ub": [SAVED]}, visible=GEAR, inner={IMAGE_ROW: [IMAGE_SHOWN]},
                 checks={model_radio("Nano Banana 2.1"): [True],
                         ("radio", r"(^|\s)16:9$", 0): [True], ("radio", r"^x1$", 0): [False]},
                 url=f"https://flow.google.com/project/{PID}")
    with pytest.raises(BrowserError) as info:
        await FlowPage(ui).apply_defaults("image", Defaults("Nano Banana 2.1", "16:9", 1))
    assert "did not take effect" in info.value.message


ACCOUNT_SHOWN = {("button", "Account details"): [True]}


async def test_credits_from_the_account_menu(fake_ui):
    ui = fake_ui(texts={"body": ["Son 1,040 Google Flow credits Upgrade"]}, visible=ACCOUNT_SHOWN)
    assert await FlowPage(ui).credits() == 1040


SAVED = CapturedResponse("Kcr7Ub", 200, ")]}'\n", "")


async def test_apply_defaults_sets_model_aspect_count_and_checks_they_took(fake_ui):
    model_button = ("button", "Video generation default model")
    ui = fake_ui({"Kcr7Ub": [SAVED]},
                 inner={model_button: ["Omni 1.1 Flash arrow_drop_down",
                                       "Veo 3.1 - Lite arrow_drop_down"]},
                 checks={("radio", r"(^|\s)9:16$", 1): [True], ("radio", r"^x2$", 1): [True]},
                 url=f"https://flow.google.com/project/{PID}")
    await FlowPage(ui).apply_defaults("video", Defaults("Veo 3.1 - Lite", "9:16", 2))
    assert ("activate", "menuitem", re.escape("Veo 3.1 - Lite"), 0) in ui.ops
    assert ("activate", "radio", r"(^|\s)9:16$", 1) in ui.ops
    assert ("activate", "radio", r"^x2$", 1) in ui.ops
    # Flow keeps tune changes only after Save (live: the save call is Kcr7Ub).
    assert ui.ops.index(("activate", "button", "Save", 0)) > ui.ops.index(
        ("activate", "radio", r"^x2$", 1))


async def test_settings_flow_never_saves_are_an_error(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(inner={("button", "Video generation default model"): ["Veo 3.1 - Lite"]},
                 url=f"https://flow.google.com/project/{PID}")
    with pytest.raises(BrowserError) as info:
        await FlowPage(ui, now=Clock()).apply_defaults("video", Defaults("Veo 3.1 - Lite",
                                                                         "16:9", 1))
    assert "save" in info.value.message


async def test_settings_that_do_not_take_effect_are_an_error(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui({"Kcr7Ub": [SAVED]},
                 inner={("button", "Video generation default model"): ["Omni 1.1 Flash"]},
                 checks={("radio", r"(^|\s)16:9$", 1): [True], ("radio", r"^x1$", 1): [True]},
                 url=f"https://flow.google.com/project/{PID}")
    with pytest.raises(BrowserError):
        await FlowPage(ui).apply_defaults("video", Defaults("Veo 3.1 - Lite", "9:16", 2))


def test_picker_labels_keep_their_dashes_and_lose_icons():
    from aistudio._flow.page import _label

    assert _label("Veo 3.1 - Lite arrow_drop_down") == "Veo 3.1 - Lite"
    assert _label("🍌 Nano Banana 2.1 arrow_drop_down") == "Nano Banana 2.1"


async def test_new_session_expands_a_compact_prompt_box_first(fake_ui):
    # Live: the box can be collapsed ("Expand"); "Start new session" appears only once expanded.
    ui = fake_ui(visible={("button", NEW_SESSION): [False], ("button", "Expand"): [True]})
    await FlowPage(ui).new_session()
    assert ui.ops == [("activate", "button", "Expand", 0),
                      ("activate", "button", NEW_SESSION, 0)]


async def test_new_session_goes_through_the_history_list_when_the_header_has_no_button(fake_ui):
    # Live 2026-11-23: the chat header holds "Open session history", "Agent settings" and
    # "Close"; the history list has "Back" and "Create new session".
    ui = fake_ui(visible={("button", NEW_SESSION): [False],
                          ("button", "Open session history"): [True]})
    await FlowPage(ui).new_session()
    assert ui.ops == [("activate", "button", "Open session history", 0),
                      ("activate", "button", "Create new session", 0)]


async def test_enter_waits_until_the_editor_shows_the_prompt(fake_ui):
    # Live: a 2 KB prompt is inserted at once; Enter pressed immediately sent an empty box.
    ui = fake_ui({"StreamChat": [chat(stream(permission(cost=10)))]},
                 texts={PROMPT_EDITOR: ["", "", "Generate exactly 1 video."],
                        AGENT_MESSAGE: ["quote"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 video.")
    assert turn.quote is not None and ("key", "Enter") in ui.ops


async def test_a_prompt_that_never_reaches_the_editor_is_not_sent(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(texts={PROMPT_EDITOR: [""]})
    with pytest.raises(BrowserError) as info:
        await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 video.")
    assert "nothing was sent" in info.value.message
    assert ("key", "Enter") not in ui.ops


async def test_a_cut_prompt_is_not_sent(fake_ui):
    # Plan C review M1: 90% of the length is not the whole prompt.
    from aistudio.exceptions import BrowserError

    text = "Generate exactly 1 video of a red apple rolling slowly across a wooden kitchen table."
    ui = fake_ui(texts={PROMPT_EDITOR: [text[:-6]]})
    with pytest.raises(BrowserError):
        await FlowPage(ui, now=Clock()).submit_for_quote(text)
    assert ("key", "Enter") not in ui.ops



async def test_approve_presses_the_one_waiting_request(fake_ui):
    # Live: an older, answered request stays in the chat with disabled radios.
    from aistudio._browser.ui import CapturedResponse

    ui = fake_ui({"jwpduf": [CapturedResponse("jwpduf", 200, "", "")]},
                 enabled={("radio", "Approve"): [[False, True]]}, texts={PERMISSION_LAST: [ASKING]})
    page = FlowPage(ui, now=Clock(), clock=lambda: 0)
    await page.approve_and_follow(count=1, credits=10, timeout_s=2, kind="video")
    assert ("activate", "radio", "Approve", 1) in ui.ops and page.started


async def test_approve_refuses_two_waiting_requests(fake_ui):
    from aistudio.exceptions import BrowserError

    ui = fake_ui(enabled={("radio", "Approve"): [[True, True]]})
    page = FlowPage(ui, now=Clock())
    with pytest.raises(BrowserError) as info:
        await page.approve_and_follow(count=1, credits=10, timeout_s=2, kind="video")
    assert "nothing was spent" in info.value.message and not page.started
    assert not any(op[:3] == ("activate", "radio", "Approve") for op in ui.ops)


async def test_reject_presses_every_waiting_request_and_only_those(fake_ui):
    ui = fake_ui(enabled={("radio", "Reject"): [[False, True, True], [False, True, True],
                                                [False, False, True], [False, False, False]]})
    await FlowPage(ui).reject()
    assert [op for op in ui.ops if op[0] == "activate"] == [
        ("activate", "radio", "Reject", 1), ("activate", "radio", "Reject", 2)]



async def test_approve_checks_the_cost_flow_shows(fake_ui):
    # Live: the agent asked twice in one run; the request still waiting can differ from the
    # quote that was checked, so the cost it shows must match before Approve is pressed.
    from aistudio.exceptions import PlanMismatchError

    ui = fake_ui(texts={PERMISSION_LAST: [ASKING.replace("10 credits", "20 credits")]})
    page = FlowPage(ui, now=Clock())
    with pytest.raises(PlanMismatchError) as info:
        await page.approve_and_follow(count=1, credits=10, timeout_s=5, kind="video")
    assert "20" in info.value.message and not page.started
    assert not any(op[:3] == ("activate", "radio", "Approve") for op in ui.ops)



async def test_a_turn_reports_what_flow_generated(fake_ui):
    # Plan F: free models generate at once, with no permission request (live).
    from tests.unit.test_flow_rows import generated_call, generated_result

    ui = fake_ui({"StreamChat": [chat(stream(generated_call(), generated_result()))]},
                 texts={PROMPT_EDITOR: ["Generate exactly 1 image."], AGENT_MESSAGE: ["done"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 image.")
    assert turn.quote is None and [g.media_id for g in turn.generated] == ["g1"]


async def test_a_permission_request_wins_over_generated_results(fake_ui):
    from tests.unit.test_flow_rows import generated_call, generated_result

    ui = fake_ui({"StreamChat": [chat(stream(generated_call(), generated_result(),
                                             permission(cost=10)))]},
                 texts={PROMPT_EDITOR: ["Generate exactly 1 video."], AGENT_MESSAGE: ["q"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 video.")
    assert turn.quote is not None and turn.quote.credits == 10



async def test_reject_waits_for_the_request_and_says_how_many(fake_ui):
    # Plan F review I2: the permission message can render after the stream ends.
    ui = fake_ui(enabled={("radio", "Reject"): [[], [], [True], [True], [False]]})
    assert await FlowPage(ui).reject() == 1  # two polls, then it showed and was pressed
    ui = fake_ui(enabled={("radio", "Reject"): [[]]})
    assert await FlowPage(ui).reject() == 0
    ui = fake_ui(enabled={("radio", "Reject"): [[]]}, record_pauses=True)
    assert await FlowPage(ui).reject(expect=False) == 0
    assert len([op for op in ui.ops if op[0] == "pause"]) == 0
    assert ui.waits == []  # nothing pressed: no reply to wait for


async def test_reject_waits_for_the_agents_reply_to_it(fake_ui):
    # Live (2026-11-02): Reject starts an agent turn whose reply ("I've cancelled…") took ~24 s.
    # Closing the browser first left it to answer the next run's prompt instead of a quote.
    from aistudio._flow.page import REJECT_REPLY_TIMEOUT_S

    ui = fake_ui(enabled={("radio", "Reject"): [[True], [True], [False]]})
    assert await FlowPage(ui).reject() == 1
    assert ui.waits == [("StreamChat", REJECT_REPLY_TIMEOUT_S)]


async def test_approve_presses_only_the_newest_request(fake_ui):
    # Plan F review M1: the cost read is the newest message's; the radio pressed must be too.
    from aistudio.exceptions import BrowserError

    ui = fake_ui(enabled={("radio", "Approve"): [[True, False]]},
                 texts={PERMISSION_LAST: [ASKING]})
    page = FlowPage(ui, now=Clock())
    with pytest.raises(BrowserError):
        await page.approve_and_follow(count=1, credits=10, timeout_s=5, kind="video")
    assert not page.started


async def test_the_last_permission_in_a_stream_is_the_quote(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream(permission(cost=10), permission(cost=20)))]},
                 texts={PROMPT_EDITOR: ["Generate exactly 1 video."], AGENT_MESSAGE: ["q"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 video.")
    assert turn.quote.credits == 20


async def test_credits_wait_for_the_account_menu(fake_ui):
    # Live: one read found the menu still empty; the next run read 1,030.
    ui = fake_ui(texts={"body": ["", "Loading", "movie 1,030 Google Flow credits Upgrade"]},
                 visible=ACCOUNT_SHOWN)
    assert await FlowPage(ui).credits() == 1030
    ui = fake_ui(texts={"body": [""]}, visible=ACCOUNT_SHOWN)
    assert await FlowPage(ui).credits() is None



async def test_approve_never_takes_a_clip_made_before_the_run(fake_ui):
    # Two runs back to back: the first clip is inside the 120 s slack of the second.
    earlier = record(media_id="00000000-0000-0000-0000-00000000aaaa", created=CREATED - 60)
    ui = fake_ui({"as29s": [poll("as29s", earlier), poll("as29s", record(status=3))]},
                 texts={PERMISSION_LAST: [ASKING]})
    page = FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30)
    outcome = await page.approve_and_follow(count=1, credits=10, timeout_s=60, kind="video",
                                            known={"00000000-0000-0000-0000-00000000aaaa"})
    assert [m.media_id for m in outcome.media] == [MEDIA]



async def test_a_turn_notes_a_generation_still_running(fake_ui):
    # Plan F review M7: a call without a result means Flow is still making it (free).
    from tests.unit.test_flow_rows import generated_call

    ui = fake_ui({"StreamChat": [chat(stream(generated_call()))]},
                 texts={PROMPT_EDITOR: ["Generate exactly 1 image."], AGENT_MESSAGE: ["..."]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 image.")
    assert turn.quote is None and turn.generating



async def test_a_quote_turn_also_reports_what_flow_made(fake_ui):
    from tests.unit.test_flow_rows import generated_call, generated_result

    ui = fake_ui({"StreamChat": [chat(stream(generated_call(), generated_result(),
                                             permission(cost=10)))]},
                 texts={PROMPT_EDITOR: ["Generate exactly 1 video."], AGENT_MESSAGE: ["q"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("Generate exactly 1 video.")
    assert turn.quote is not None and [g.media_id for g in turn.generated] == ["g1"]


ANNOUNCED = [[[[["text", [None, None, "I will generate 1 image of Mila."]]]], None, "e0"]]


async def test_a_free_image_whose_result_comes_after_the_grace_is_still_followed(fake_ui):
    # Live 2026-11-02: the agent's "I will generate 1 image…" ended one StreamChat reply and the
    # generation came in a later one, after REPLY_GRACE_S: the run said "no quote; nothing was
    # spent" while Flow made the image. A free image run always generates, so it waits.
    from tests.unit.test_flow_rows import generated_call, generated_result

    later = [chat(stream(ANNOUNCED)), *[None] * 30,
             chat(stream(generated_call(), generated_result()))]
    ui = fake_ui({"StreamChat": later}, texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["done"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x", expect_generation=True)
    assert turn.quote is None and [g.media_id for g in turn.generated] == ["g1"]


async def test_a_free_image_reply_without_its_result_is_never_nothing_spent(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream(ANNOUNCED))]},
                 texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["I will generate 1 image"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x", timeout_s=60,
                                                            expect_generation=True)
    assert turn.quote is None and turn.generating and turn.answered


async def test_a_paid_run_still_stops_soon_after_a_reply_without_a_quote(fake_ui):
    later = [chat(stream(ANNOUNCED)), *[None] * 30, chat(stream(permission(cost=10)))]
    ui = fake_ui({"StreamChat": later}, texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["?"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x")
    assert turn.quote is None and not turn.generating and turn.answered


async def test_an_unfinished_reply_is_a_timeout(fake_ui):
    # Deferred minor #78: a StreamChat reply is captured only when its stream ends, so a free
    # run streaming past the limit looked like "no quote; nothing was spent".
    ui = fake_ui({}, texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["Generating your images…"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x", timeout_s=60)
    assert turn.quote is None and turn.generating and not turn.answered


async def test_a_reply_chrome_lost_is_flagged(fake_ui):
    # Live (2026-11-02): the page showed "…costing 10 credits?" with Approve/Reject, but the
    # StreamChat body reached aistudio empty (Chrome can drop a reply body)
    ui = fake_ui({"StreamChat": [chat("")]},
                 texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["costing 10 credits?"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x")
    assert turn.quote is None and turn.lost


async def test_a_read_reply_is_not_lost(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream(permission(cost=10)))]},
                 texts={PROMPT_EDITOR: ["x"], AGENT_MESSAGE: ["?"]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote("x")
    assert turn.quote is not None and not turn.lost
    assert ui.fetch_bodies  # Chrome can hand a StreamChat body over empty: fetch it ourselves


async def test_a_job_flow_failed_ends_the_follow_with_its_reason(fake_ui):
    # Live (2026-11-02): Flow showed "Failed" and the poll said status 4,
    # PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED; aistudio waited out the 25-minute timeout
    from tests.unit.test_flow_rows import FILTERED, failed_poll

    ui = fake_ui({"jwpduf": [poll("jwpduf", [None, 1030, [record(status=2, with_links=False)]]),
                             poll("jwpduf", [None, 1040, [failed_poll()]])]},
                 texts={PERMISSION_LAST: [ASKING]})
    outcome = await FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30).approve_and_follow(
        count=1, credits=10, timeout_s=600, kind="video")
    assert not outcome.timed_out and outcome.media == []
    assert [(m.media_id, m.error) for m in outcome.failed] == [(MEDIA, FILTERED)]
    assert outcome.credits_left == 1040


async def test_a_new_failed_card_in_the_chat_ends_the_follow(fake_ui):
    # Live (2026-11-02): a job failed with no status-4 poll aistudio could tie to it; the chat
    # showed a new "Failed – Something went wrong" card (flow-error-tile) and aistudio waited
    from aistudio._flow.page import ERROR_TILE

    ui = fake_ui({"jwpduf": [poll("jwpduf", [None, 1030, [record(status=2, with_links=False)]])]},
                 texts={PERMISSION_LAST: [ASKING]})
    ui.counts = {ERROR_TILE: [2, 2, 3]}  # two old cards before Approve, then a new one
    outcome = await FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30).approve_and_follow(
        count=1, credits=10, timeout_s=600, kind="video")
    assert not outcome.timed_out and outcome.media == []
    assert [(m.media_id, m.error) for m in outcome.failed] == [(MEDIA, "FLOW_SHOWED_FAILED")]


# Live 2026-12-04 (screenshot): a free model's agent asks in chat text, with no card.
FREE_ASKED = ("I will generate 2 images using Nano Banana 2.1 in 3:4 aspect ratio, using the "
              "attached reference image to guide the character's appearance. Because Nano Banana "
              "2.1 is your configured default image model, I'll generate the images using Nano "
              "Banana 2.1. Generating 2 images will cost 0 credits (Free). Do you want to proceed?")


def test_a_free_question_gives_count_model_and_aspect():
    from aistudio._flow.page import ChatAsk, chat_ask

    assert chat_ask(FREE_ASKED) == ChatAsk(2, "image", "Nano Banana 2.1", "3:4")
    assert chat_ask("Generating 1 image will cost 0 credits (Free). Do you want to proceed?") == (
        ChatAsk(1, "image", None, None))
    # a priced question keeps its price (checked against --max-credits); a plain reply is none
    assert chat_ask("Generating 2 images will cost 1,020 credits. Do you want to proceed?") == (
        ChatAsk(2, "image", None, None, 1020))
    assert chat_ask("I've generated it.") is None


async def test_a_free_question_ends_the_wait_for_a_generation(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream())]},
                 texts={PROMPT_EDITOR: ["Make 2 images."], AGENT_MESSAGE: [FREE_ASKED]})
    turn = await FlowPage(ui, now=Clock()).submit_for_quote(
        "Make 2 images.", expect_generation=True, timeout_s=240.0)
    assert turn.quote is None and turn.chat_ask is not None and turn.chat_ask.count == 2
    assert not turn.generating


PRICED_ASKED = ("I will generate 1 video using Veo 3.1 - Lite. Generating 1 video will cost 10 "
                "credits. Do you want to proceed?")


async def test_a_priced_chat_question_is_a_chat_quote_and_no_declines_it(fake_ui):
    ui = fake_ui({"StreamChat": [chat(stream()), chat(stream())]},
                 enabled={("radio", "Reject"): [[False]]},  # no card in the chat
                 texts={PROMPT_EDITOR: ["Make a video.", "no"], AGENT_MESSAGE: [PRICED_ASKED]})
    page = FlowPage(ui, now=Clock())
    turn = await page.submit_for_quote("Make a video.", timeout_s=60.0)
    assert turn.quote == Quote(1, "video", 10) and turn.quote_source == "chat"
    assert await page.reject() == 1
    assert ui.ops[-2:] == [("type", PROMPT_EDITOR, "no"), ("key", "Enter")]
    assert not any(op[0] == "activate" for op in ui.ops)  # no card to press


async def test_saying_yes_needs_a_question_waiting(fake_ui):
    from aistudio.exceptions import BrowserError

    page = FlowPage(fake_ui({}), now=Clock())
    with pytest.raises(BrowserError):
        await page.say_yes_and_follow(count=1, credits=10, timeout_s=5, kind="video")
    assert not page.started



def test_the_confirm_setting_matches_flows_current_and_old_names():
    # Live 2026-12-08: Flow's radio became "Always info"; aistudio read Always as Never and
    # refused every image ("Flow's agent is set to generate without asking first").
    assert ASKS_FIRST.search("Always info") and ASKS_FIRST.search("Always")
    assert ASKS_FIRST.search("Always - ask for confirmation before generating")
    assert not ASKS_FIRST.search("Always approve in project")
    assert not ASKS_FIRST.search("Never info")


async def test_read_defaults_reads_image_resolution_and_thinking(fake_ui):
    shown = "image Image defaults \U0001f34c Nano Banana 3, 21:9, 1 output arrow_forward"
    radios = {("radio", name): [True] for name in ("^1k$", "^2k$", "^low$", "^medium$", "^high$")}
    ui = fake_ui(
        visible={**GEAR, **radios},
        inner={IMAGE_ROW: [shown]},
        checks={ALWAYS: [True], ("radio", "^2k$", 0): [True], ("radio", "^high$", 0): [True]},
        url=f"https://flow.google.com/project/{PID}",
    )
    defaults = await FlowPage(ui).read_defaults("image")
    assert defaults == Defaults("Nano Banana 3", "21:9", 1, resolution="2k", thinking="high")
    assert defaults.asks is True
    assert ("activate", "button", r"^Image defaults\b", 0) in ui.ops


async def test_download_upscaled_decodes_sprcad_reply(fake_ui):
    import base64

    from aistudio._flow.page import UPSCALE_TIMEOUT_S
    from aistudio.exceptions import BrowserError

    edit_url = f"https://flow.google.com/project/{PID}/edit/m1"
    encoded = base64.b64encode(b"\x89PNG2k").decode()
    menu = {("menuitem", "."): [["1K Original size (1K)", "2K Upscaled", "4K Upscaled"]]}
    ui = fake_ui({"SPrCad": [poll("SPrCad", [["m1", "a lighthouse"], encoded])]},
                 labels=menu, url=edit_url)
    data = await FlowPage(ui).download_upscaled(PID, "m1", "2k")
    assert data == b"\x89PNG2k"
    assert ui.ops == [
        ("goto", edit_url),
        ("click", "button", "Download media", 0),
        ("click", "menuitem", "2K Upscaled", 0),
    ]
    assert ui.waits == [("SPrCad", UPSCALE_TIMEOUT_S)]
    empty = fake_ui({"SPrCad": [poll("SPrCad", [["m1"], ""])]}, labels=menu, url=edit_url)
    with pytest.raises(BrowserError) as info:
        await FlowPage(empty).download_upscaled(PID, "m1", "2k")
    assert "no upscaled image" in info.value.message
    wrong = fake_ui(url=f"https://flow.google.com/project/{PID}")
    with pytest.raises(BrowserError):
        await FlowPage(wrong).download_upscaled(PID, "m1", "2k")
    assert wrong.ops == [("goto", edit_url)]


async def test_download_upscaled_refuses_when_image_is_already_that_size(fake_ui):
    from aistudio.exceptions import ValidationError

    edit_url = f"https://flow.google.com/project/{PID}/edit/m1"
    menu = {("menuitem", "."): [["2K Original size (2K)", "4K Upscaled Upgrade",
                                 "8K Upscaled Upgrade"]]}
    ui = fake_ui(labels=menu, url=edit_url)
    with pytest.raises(ValidationError) as info:
        await FlowPage(ui).download_upscaled(PID, "m1", "2k")
    assert info.value.message == "this image is already 2k; download it without --upscale"
    assert not any(op[:2] == ("click", "menuitem") for op in ui.ops)
    assert ui.waits == []


async def test_download_upscaled_refuses_upgrade_gated_item(fake_ui):
    from aistudio.exceptions import ValidationError

    edit_url = f"https://flow.google.com/project/{PID}/edit/m1"
    by_disabled = fake_ui(
        labels={("menuitem", "."): [["1K Original size (1K)", "2K Upscaled", "4K Upscaled"]]},
        disabled={("menuitem", "4K Upscaled"): [True]},
        url=edit_url,
    )
    with pytest.raises(ValidationError) as info:
        await FlowPage(by_disabled).download_upscaled(PID, "m1", "4k")
    assert info.value.message == (
        "Flow offers 4k upscale for this image only on a higher Google plan "
        "(the menu says Upgrade)"
    )
    assert by_disabled.waits == []
    by_caption = fake_ui(
        labels={("menuitem", "."): [["2K Original size (2K)", "4K Upscaled Upgrade",
                                     "8K Upscaled Upgrade"]]},
        url=edit_url,
    )
    with pytest.raises(ValidationError) as info:
        await FlowPage(by_caption).download_upscaled(PID, "m1", "8k")
    assert "8k upscale" in info.value.message and "Upgrade" in info.value.message
    assert by_caption.waits == []


async def test_follow_asks_flow_itself_when_the_page_stops_polling(fake_ui, monkeypatch):
    # Live 2026-12-22: two clips were finished, and the CLI waited for a poll until its limit.
    from aistudio._flow.rows import ProjectContents, media_records
    from aistudio.exceptions import BrowserError

    ui = fake_ui({}, texts={PERMISSION_LAST: [ASKING]},
                 url=f"https://flow.google.com/project/{PID}")
    page = FlowPage(ui, now=Clock(), clock=lambda: CREATED - 30)
    bare, = media_records("as29s", record(status=3, with_links=False))
    full, = media_records("as29s", record(status=3))
    bare = dataclasses.replace(bare, model_key="macaron_cookie_t2v_3s_360p")
    image = dataclasses.replace(bare, media_id="image", seconds=None, model_key="GEM_PIX_2",
                                status=4)  # the agent's own image: not this clip, nor its failure
    upload = dataclasses.replace(bare, media_id="upload", model_key=None)
    before = dataclasses.replace(bare, media_id="before")
    asked = []

    async def contents(_project_id):
        asked.append("project")
        if len(asked) == 1:
            raise BrowserError("HTTP 500")  # one failed read never ends a paid wait
        return ProjectContents({}, [image, upload, before, bare])

    async def details(media_id):
        asked.append(media_id)
        if asked.count(media_id) == 1:
            raise BrowserError("HTTP 404")
        return full

    monkeypatch.setattr(page, "read_contents", contents)
    monkeypatch.setattr(page, "media_details", details)
    outcome = await page.approve_and_follow(count=1, credits=10, timeout_s=600, kind="video",
                                            known={"before"})
    assert [m.media_id for m in outcome.media] == [MEDIA] and not outcome.timed_out
    assert outcome.media[0].video_url
    assert asked == ["project", "project", MEDIA, MEDIA]


@pytest.mark.parametrize("key, found", [("abra_edit", True), ("macaron_cookie_edit", True),
                                        ("macaron_cookie_t2v_3s_360p", False)])
async def test_only_an_edit_clip_is_followed_after_an_edit(fake_ui, key, found):
    from aistudio._flow.page import EDIT_MODEL_KEYS

    assert bool(EDIT_MODEL_KEYS.search(key)) is found
