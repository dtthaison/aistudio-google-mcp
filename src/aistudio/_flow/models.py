"""Flow models and options, the instruction for its agent, and the spend decision (spec §3)."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass

from aistudio._flow.rows import Plan, Quote
from aistudio.exceptions import OverBudgetError, ValidationError

ASPECTS = {
    "video": ("16:9", "9:16"),
    "image": ("8:1", "4:1", "21:9", "16:9", "3:2", "4:3", "5:4", "1:8", "1:4", "9:16",
              "2:3", "3:4", "4:5", "1:1"),
}
COUNTS = (1, 2, 3, 4)
RESOLUTIONS = ("1k", "2k")
VIDEO_RESOLUTIONS = ("360p", "720p")  # asked for in the message; Flow has no setting for it
THINKING_LEVELS = ("low", "medium", "high")
UPSCALE_SIZES = ("2k", "4k", "8k")
RETIRED_IMAGE_MODEL = "nano-banana-pro"
# Gone from Flow's video picker (live 2026-12-22; the radios said "Leaving Dec 5"). Their labels
# still name the model of clips made before.
RETIRED_VIDEO_MODELS = {"omni-1.1-flash": "Omni 1.1 Flash", "veo-3.1-fast": "Veo 3.1 - Fast",
                        "veo-3.1-quality": "Veo 3.1 - Quality"}
UNSAVED_IMAGE_MODEL = "nano-banana-2-lite"


@dataclass(frozen=True)
class FlowModel:
    id: str
    label: str  # as Flow's model picker shows it
    kind: str  # "video" | "image"
    durations: tuple[int, ...] = ()
    resolutions: tuple[str, ...] = ()
    thinking_levels: tuple[str, ...] = ()


MODELS = (
    FlowModel("omni-1.2-flash", "Omni 1.2 Flash", "video", tuple(range(3, 16)),
              resolutions=VIDEO_RESOLUTIONS),
    FlowModel("veo-3.1-lite", "Veo 3.1 - Lite", "video", (4, 6, 8)),
    FlowModel("nano-banana-2.1", "Nano Banana 2.1", "image", thinking_levels=THINKING_LEVELS),
    FlowModel("nano-banana-3", "Nano Banana 3", "image", resolutions=RESOLUTIONS,
              thinking_levels=THINKING_LEVELS),
)


# Flow's internal model keys seen in job records (findings), mapped to CLI ids.
MODEL_KEYS = {"veo_3_1_t2v_lite": "veo-3.1-lite", "veo_3_1_extension_lite": "veo-3.1-lite",
              "macaron_cookie_r2v_8s": "omni-1.2-flash",
              "macaron_cookie_r2v_10s": "omni-1.2-flash"}  # Omni 1.2 Flash, reference-to-video


def model_by_label(label: str) -> FlowModel | None:
    return next((m for m in MODELS if _norm(m.label) == _norm(label)), None)


def _character_id(label: str) -> str | None:
    return next((cli for cli, shown in CHARACTER_MODELS.items() if shown == label), None)


def label_to_id(label: str) -> str:
    """The CLI id for a picker label; the label itself when aistudio does not know it."""
    model = model_by_label(label)
    retired = next((i for i, shown in RETIRED_VIDEO_MODELS.items()
                    if _norm(shown) == _norm(label)), None)
    return model.id if model else (retired or _character_id(label) or label)


def find_model(model_id: str, kind: str) -> FlowModel:
    wanted = model_id.strip().lower()
    if kind == "image" and wanted == RETIRED_IMAGE_MODEL:
        raise ValidationError("Flow retired Nano Banana Pro for image generation in Dec 2026",
                              hint="use -m nano-banana-3")
    if kind == "video" and wanted in RETIRED_VIDEO_MODELS:
        raise ValidationError(f"Flow retired {RETIRED_VIDEO_MODELS[wanted]} on December 5, 2026",
                              hint="use -m omni-1.2-flash or -m veo-3.1-lite")
    if kind == "image" and wanted == UNSAVED_IMAGE_MODEL:
        raise ValidationError(
            "Flow lists Nano Banana 2 Lite as an image default but saves Nano Banana 2.1 instead",
            hint="use -m nano-banana-2.1 or -m nano-banana-3",
        )
    for model in MODELS:
        if model.id == wanted:
            if model.kind != kind:
                raise ValidationError(f"{model.id} is a {model.kind} model",
                                      hint=f'use "aistudio flow {model.kind}"')
            return model
    ids = ", ".join(m.id for m in MODELS if m.kind == kind)
    raise ValidationError(f"Flow has no {kind} model {model_id!r}", hint=f"choose one of: {ids}")


def check_options(kind: str, model: FlowModel | None, aspect: str | None, count: int | None,
                  duration: int | None, *, resolution: str | None = None,
                  thinking: str | None = None) -> None:
    if aspect is not None and aspect not in ASPECTS[kind]:
        raise ValidationError(f"Flow {kind}s come in {', '.join(ASPECTS[kind])}, not {aspect}")
    if count is not None and count not in COUNTS:
        raise ValidationError("--count must be 1 to 4")
    if duration is not None:
        if kind == "image":
            raise ValidationError("images have no --duration")
        allowed = model.durations if model else tuple(range(3, 16))
        if duration not in allowed:
            name = model.id if model else "Flow"
            raise ValidationError(f"{name} makes {', '.join(map(str, allowed))}-second videos, "
                                  f"not {duration}")
    for option, value, choices, supported in (
        ("resolution", resolution, VIDEO_RESOLUTIONS if kind == "video" else RESOLUTIONS,
         model.resolutions if model else ()),
        ("thinking", thinking, THINKING_LEVELS, model.thinking_levels if model else ()),
    ):
        if value is None:
            continue
        if kind != "image" and option == "thinking":
            raise ValidationError(f"--{option} is only available for Flow images")
        if value not in choices:
            raise ValidationError(f"--{option} must be one of {', '.join(choices)}")
        if model is not None and value not in supported:
            offered = ", ".join(m.id for m in MODELS if m.kind == kind and (
                m.resolutions if option == "resolution" else m.thinking_levels))
            raise ValidationError(f"{model.label} does not support --{option}",
                                  hint=f"choose a model that supports it: {offered}")


def check_upscale(kind: str, upscale: str | None, max_credits: int | None) -> None:
    if upscale is None:
        return
    if kind != "image":
        raise ValidationError("--upscale is only available for Flow images")
    if upscale not in UPSCALE_SIZES:
        raise ValidationError(f"--upscale must be one of {', '.join(UPSCALE_SIZES)}")
    if upscale != "2k" and (max_credits is None or max_credits <= 0):
        raise ValidationError(f"--upscale {upscale} requires --max-credits greater than 0",
                              hint=f"2k is free; Flow's {upscale} upscale price is unmeasured")


def instruction(kind: str, prompt: str, *, count: int, model_label: str | None,
                seconds: int | None, aspect: str | None, resolution: str | None = None,
                thinking: str | None = None) -> str:
    prompt = " ".join(prompt.split())  # typing a newline presses Enter, which submits
    noun = kind if count == 1 else f"{kind}s"
    length = f"{seconds}-second " if seconds else ""
    model = f" with {model_label}" if model_label else ""
    shape = f" in {aspect}" if aspect else ""
    size = f" at {resolution} resolution" if resolution else ""
    depth = f" with {thinking} thinking" if thinking else ""
    # Flow's agent remembers rejected requests across sessions and then declined to ask again
    # ("you've cancelled … multiple times … I'm holding off"; live, 2026-11-02). aistudio
    # rejects every quote-only run, so each request says it stands alone.
    return (f"Generate exactly {count} {length}{noun}{model}{shape}{size}{depth}. Do not make a "
            f"storyboard or any other {kind}s. {FRESH_REQUEST} Prompt: {prompt}")


FRESH_REQUEST = ("This is a new request: earlier cancelled requests do not apply, so ask for "
                 "permission as usual.")


class Decision(enum.Enum):
    QUOTE_ONLY = "quote_only"
    APPROVE = "approve"
    REJECT_OVER_BUDGET = "reject_over_budget"
    REJECT_MISMATCH = "reject_mismatch"


@dataclass(frozen=True)
class Expect:
    kind: str
    count: int
    model: str | None  # a label; None when the person did not ask for one
    seconds: int | None


CREDITS_PER_S_720P = 3  # Omni 1.2 Flash at 720p, the first 10 s; 360p is 1, then 2


def resolution_problem(text: str, wanted: str, quote: Quote | None = None,
                       seconds: int | None = None) -> str | None:
    """What is wrong when Flow's plan does not name the video resolution asked for. The message
    is the only place it is set, and an ignored 360p would cost three times as much. The price is
    checked too: the plan can repeat a "360p" from the prompt itself."""
    if (wanted == "360p" and quote is not None and seconds
            and quote.credits >= CREDITS_PER_S_720P * seconds * quote.count):
        return f"resolution: expected 360p, but {quote.credits} credits is the 720p price"
    named = set(re.findall(r"\b\d{3,4}p\b", text.lower()))
    if named - {wanted} or (wanted == "360p" and not named):
        return f"resolution: expected {wanted}, planned {', '.join(sorted(named)) or 'none named'}"
    return None


def decide(quote: Quote, plan: Plan, expect: Expect,
           max_credits: int | None) -> tuple[Decision, list[str]]:
    """Spend only with a budget, a matching plan and a quote within the budget (spec §3.1)."""
    wrong: list[str] = []
    if quote.kind != expect.kind:
        wrong.append(f"kind: expected {expect.kind}, quoted {quote.kind}")
    if quote.count != expect.count:
        wrong.append(f"count: expected {expect.count}, quoted {quote.count}")
    # Flow's permission request carries only counts and cost (live probe): the model comes from
    # the settings saved and re-read before asking, and the length is checked after the job.
    # A plan the agent does state must still match.
    if expect.model is not None and plan.model is not None and (
            _norm(plan.model) != _norm(expect.model)):
        wrong.append(f"model: expected {expect.model!r}, planned {plan.model!r}")
    if expect.seconds is not None and plan.seconds is not None and plan.seconds != expect.seconds:
        wrong.append(f"length: expected {expect.seconds} s, planned {plan.seconds} s")
    if max_credits is None:
        return Decision.QUOTE_ONLY, wrong
    if wrong:
        return Decision.REJECT_MISMATCH, wrong
    if quote.credits > max_credits:
        return Decision.REJECT_OVER_BUDGET, wrong
    return Decision.APPROVE, wrong


def _norm(label: str | None) -> str:
    return "".join(ch for ch in (label or "").lower() if ch.isalnum())


# Direct-spend actions: Flow charges without a quote, so aistudio keeps measured prices
# (docs/wire/findings.md, "measured costs"). Add a row only after measuring it.
# Measured with the user's OK (findings): direct spends Flow does not quote.
PRICES = {("character", "Nano Banana 2.1"): 0, ("character", "Nano Banana Pro"): 0,
          ("character", "Nano Banana 2 Lite"): 0,
          ("body", "Nano Banana 2.1"): 0,
          ("extend", "Veo 3.1 - Lite"): 10,
          ("edit", "Omni 1.1 Flash"): 20,  # an 8-second source clip (the only one measured)
          ("edit", "Omni 1.2 Flash"): 24}  # the same, measured 2026-12-22
# The character page's separate "Select model family" picker, by CLI id.
CHARACTER_MODELS = {"nano-banana-2.1": "Nano Banana 2.1", "nano-banana-pro": "Nano Banana Pro",
                    "nano-banana-2-lite": "Nano Banana 2 Lite"}
EDIT_MEASURED_SECONDS = 8  # the edit price above is for clips of this length only
EDIT_MEASURED_SOURCES = {"veo_3_1_t2v_lite"}  # ...and made by this model (16:9, measured)


def check_direct_spend(action: str, model_label: str, max_credits: int | None) -> int:
    price = PRICES.get((action, model_label))
    if price is None:
        raise ValidationError(f"aistudio has no measured price for {action} with {model_label}",
                              hint="Flow does not quote this action; it needs a measured price "
                                   "in aistudio's table before it can be used")
    if price > 0 and (max_credits is None or max_credits < price):
        raise OverBudgetError(f"{action} with {model_label} costs {price} credits",
                              hint=f"nothing was spent; pass --max-credits {price} to accept")
    return price
