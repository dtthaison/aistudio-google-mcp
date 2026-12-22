import pytest

from aistudio._flow.models import (
    ASPECTS,
    RETIRED_VIDEO_MODELS,
    Decision,
    Expect,
    check_options,
    check_upscale,
    decide,
    find_model,
    instruction,
    label_to_id,
    resolution_problem,
)
from aistudio._flow.rows import Plan, Quote
from aistudio.exceptions import ValidationError

LITE = find_model("veo-3.1-lite", "video")
QUOTE = Quote(count=1, kind="video", credits=10)
PLAN = Plan(model="Veo 3.1 - Lite", seconds=8)
EXPECT = Expect(kind="video", count=1, model="Veo 3.1 - Lite", seconds=8)


def test_find_model_by_cli_id_and_kind():
    assert (LITE.label, LITE.durations) == ("Veo 3.1 - Lite", (4, 6, 8))
    assert find_model("NANO-BANANA-3", "image").label == "Nano Banana 3"
    assert find_model("nano-banana-2.1", "image").label == "Nano Banana 2.1"
    with pytest.raises(ValidationError) as info:
        find_model("veo-3.1-lite", "image")
    assert "flow video" in info.value.hint


def test_retired_nano_banana_pro_points_to_nano_banana_3():
    with pytest.raises(ValidationError) as info:
        find_model("NANO-BANANA-PRO", "image")
    assert info.value.hint and "nano-banana-3" in info.value.hint


def test_nano_banana_2_lite_is_refused_for_flow_image():
    with pytest.raises(ValidationError) as info:
        find_model("NANO-BANANA-2-LITE", "image")
    assert info.value.message == (
        "Flow lists Nano Banana 2 Lite as an image default but saves Nano Banana 2.1 instead"
    )
    assert info.value.hint == "use -m nano-banana-2.1 or -m nano-banana-3"


@pytest.mark.parametrize("kind,model,aspect,count,duration", [
    ("video", "veo-3.1-lite", None, None, 10),     # Lite is 4, 6 or 8 s
    ("video", None, "4:3", None, None),            # video is 16:9 or 9:16
    ("image", None, None, 5, None),                # 1-4 outputs
    ("image", None, None, None, 8),                # images have no length
])
def test_check_options_rejects_what_flow_does_not_offer(kind, model, aspect, count, duration):
    with pytest.raises(ValidationError):
        check_options(kind, find_model(model, kind) if model else None, aspect, count, duration)


def test_omni_1_2_flash_is_a_video_model():
    omni = find_model("omni-1.2-flash", "video")
    assert (omni.label, omni.durations) == ("Omni 1.2 Flash", tuple(range(3, 16)))


@pytest.mark.parametrize("model", ["omni-1.1-flash", "veo-3.1-fast", "veo-3.1-quality"])
def test_video_models_flow_retired_are_refused_but_still_name_old_clips(model):
    with pytest.raises(ValidationError) as info:
        find_model(model, "video")
    assert "retired" in info.value.message and "omni-1.2-flash" in info.value.hint
    assert label_to_id(RETIRED_VIDEO_MODELS[model]) == model


def test_check_options_accepts_valid_choices():
    check_options("video", LITE, "9:16", 4, 6)
    check_options("image", None, "3:4", 2, None)


def test_image_aspects_and_model_tuning_options():
    assert len(ASPECTS["image"]) == 14
    nb21 = find_model("nano-banana-2.1", "image")
    nb3 = find_model("nano-banana-3", "image")
    for aspect in ASPECTS["image"]:
        check_options("image", nb3, aspect, 1, None, resolution="2k", thinking="high")
    check_options("image", nb21, "1:1", 1, None, thinking="medium")
    for kwargs in ({"resolution": "1k"}, {"thinking": "low"}):
        with pytest.raises(ValidationError):
            check_options("video", LITE, "16:9", 1, 8, **kwargs)
    with pytest.raises(ValidationError) as info:
        check_options("image", nb21, "1:1", 1, None, resolution="2k")
    assert info.value.hint and "nano-banana-3" in info.value.hint
    omni = find_model("omni-1.2-flash", "video")
    check_options("video", omni, "16:9", 1, 15, resolution="360p")
    with pytest.raises(ValidationError) as info:
        check_options("video", LITE, "16:9", 1, 8, resolution="360p")
    assert info.value.hint == "choose a model that supports it: omni-1.2-flash"
    for bad in ({"resolution": "4k"}, {"thinking": "off"}):
        with pytest.raises(ValidationError):
            check_options("image", nb3, "1:1", 1, None, **bad)


def test_check_upscale_allows_free_2k_and_needs_budget_for_4k_and_8k():
    check_upscale("image", None, None)
    check_upscale("image", "2k", None)
    check_upscale("image", "2k", 0)
    check_upscale("image", "2k", 1)
    check_upscale("image", "4k", 10)
    check_upscale("image", "8k", 10)
    for size in ("4k", "8k"):
        for budget in (None, 0):
            with pytest.raises(ValidationError) as info:
                check_upscale("image", size, budget)
            assert "--max-credits" in info.value.message
    with pytest.raises(ValidationError):
        check_upscale("video", "2k", None)
    with pytest.raises(ValidationError):
        check_upscale("image", "16k", 10)


def test_instruction_is_explicit():
    text = instruction("video", "a red apple", count=2, model_label="Veo 3.1 - Lite", seconds=8,
                       aspect="9:16")
    assert text == ("Generate exactly 2 8-second videos with Veo 3.1 - Lite in 9:16. Do not make "
                    "a storyboard or any other videos. " + FRESH + " Prompt: a red apple")
    tuned = instruction("image", "a lighthouse", count=1, model_label="Nano Banana 3",
                        seconds=None, aspect="8:1", resolution="2k", thinking="high")
    assert ("Generate exactly 1 image with Nano Banana 3 in 8:1 at 2k resolution "
            "with high thinking.") in tuned


FRESH = ("This is a new request: earlier cancelled requests do not apply, so ask for permission "
         "as usual.")


@pytest.mark.parametrize("quote,plan,budget,decision", [
    (QUOTE, PLAN, None, Decision.QUOTE_ONLY),
    (QUOTE, PLAN, 10, Decision.APPROVE),
    (QUOTE, PLAN, 9, Decision.REJECT_OVER_BUDGET),
    (Quote(2, "video", 20), PLAN, 50, Decision.REJECT_MISMATCH),        # count
    (Quote(1, "image", 2), PLAN, 50, Decision.REJECT_MISMATCH),         # kind
    (QUOTE, Plan("Veo 3.1 - Fast", 8), 50, Decision.REJECT_MISMATCH),  # model
    (QUOTE, Plan("Veo 3.1 - Lite", 6), 50, Decision.REJECT_MISMATCH),  # length
    (QUOTE, Plan(None, None), 50, Decision.APPROVE),  # unstated: settings were saved and re-read
])
def test_decide_matrix(quote, plan, budget, decision):
    assert decide(quote, plan, EXPECT, budget)[0] is decision


def test_decide_names_each_mismatch_and_ignores_unrequested_fields():
    _, wrong = decide(Quote(2, "video", 20), Plan("Veo 3.1 - Fast", 6), EXPECT, 50)
    assert wrong == ["count: expected 1, quoted 2", "model: expected 'Veo 3.1 - Lite', planned "
                     "'Veo 3.1 - Fast'", "length: expected 8 s, planned 6 s"]
    loose = Expect(kind="video", count=1, model=None, seconds=None)
    assert decide(QUOTE, Plan(None, None), loose, 10)[0] is Decision.APPROVE


def test_instruction_has_no_newlines_since_enter_submits():
    text = instruction("video", "para one\n\npara two\r\nthree", count=1, model_label=None,
                       seconds=None, aspect=None)
    assert "\n" not in text and "\r" not in text
    assert text.endswith("Prompt: para one para two three")


def test_priced_actions_need_a_budget_that_covers_them():
    from aistudio._flow.models import check_direct_spend
    from aistudio.exceptions import OverBudgetError

    assert check_direct_spend("character", "Nano Banana 2.1", None) == 0
    assert check_direct_spend("extend", "Veo 3.1 - Lite", 10) == 10
    with pytest.raises(OverBudgetError) as info:
        check_direct_spend("extend", "Veo 3.1 - Lite", None)
    assert "--max-credits 10" in info.value.hint
    with pytest.raises(OverBudgetError):
        check_direct_spend("extend", "Veo 3.1 - Lite", 9)


def test_unpriced_actions_are_refused():
    from aistudio._flow.models import check_direct_spend

    with pytest.raises(ValidationError) as info:
        check_direct_spend("extend", "Veo 3.1 - Fast", 100)
    assert "price" in info.value.message



def test_measured_prices():
    # Plan G: the user-approved measurements (findings, "Flow paid measurements").
    from aistudio._flow.models import check_direct_spend
    from aistudio.exceptions import OverBudgetError

    assert check_direct_spend("character", "Nano Banana Pro", None) == 0
    assert check_direct_spend("body", "Nano Banana 2.1", None) == 0
    assert check_direct_spend("edit", "Omni 1.1 Flash", 20) == 20
    with pytest.raises(OverBudgetError):
        check_direct_spend("edit", "Omni 1.1 Flash", None)
    assert check_direct_spend("character", "Nano Banana 2 Lite", None) == 0
    for action, label in (("character", "Nano Banana 3"), ("body", "Nano Banana Pro")):
        with pytest.raises(ValidationError):
            check_direct_spend(action, label, 100)


def test_a_plan_at_another_video_resolution_is_a_mismatch():
    plan = "a video using Omni 1.2 Flash, at 360p resolution. costing 8 credits?"
    assert resolution_problem(plan, "360p") is None
    assert "planned 360p" in (resolution_problem(plan, "720p") or "")
    silent = "a video using Omni 1.2 Flash, costing 24 credits?"
    assert "none named" in (resolution_problem(silent, "360p") or "")
    assert resolution_problem(silent, "720p") is None  # 720p is Flow's own default
