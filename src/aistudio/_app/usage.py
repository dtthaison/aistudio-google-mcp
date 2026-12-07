"""``aistudio usage``: Flow credits and Colab compute units across every account."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from aistudio._app.colab import colab_usage, list_accounts
from aistudio._app.flow import flow_credits
from aistudio._app.profiles import profile_list
from aistudio.exceptions import AIStudioError
from aistudio.paths import get_profile


async def _read_flow(
    name: str,
    *,
    visible: bool,
    flow_credits_fn: Callable[..., Any],
    get_profile_fn: Callable[..., Any],
) -> tuple[int | None, str | None]:
    try:
        data = await flow_credits_fn(get_profile_fn(name), visible=visible)
        return int(data["credits"]), None
    except AIStudioError as exc:
        return None, exc.message
    except Exception as exc:  # noqa: BLE001 (one account's failure must not hide the others)
        return None, str(exc) or type(exc).__name__


def _read_colab(
    name: str,
    colab_usage_fn: Callable[..., Any],
) -> tuple[float | None, float | None, int | None, str | None]:
    try:
        info = colab_usage_fn(name)
        return (
            float(info["balance"]),
            float(info["rate_per_hour"]),
            int(info["active"]),
            None,
        )
    except AIStudioError as exc:
        return None, None, None, exc.message
    except Exception as exc:  # noqa: BLE001 (one account's failure must not hide the others)
        return None, None, None, str(exc) or type(exc).__name__


async def usage_summary(
    current: str,
    *,
    flow: bool = True,
    colab: bool = True,
    visible: bool = False,
    flow_credits_fn: Callable[..., Any] = flow_credits,
    colab_usage_fn: Callable[..., Any] = colab_usage,
    profiles_fn: Callable[..., Any] = profile_list,
    accounts_fn: Callable[..., Any] = list_accounts,
    get_profile_fn: Callable[..., Any] = get_profile,
) -> dict[str, Any]:
    """Read Flow credits and Colab compute units for every known account (free, read-only).

    Logged-in profiles are read one at a time so only one profile browser opens at once; Colab
    usage is read only for accounts already signed in so no sign-in prompt ever opens.
    """
    profiles = profiles_fn(current)["profiles"]
    profile_map: dict[str, dict[str, Any]] = {p["name"]: p for p in profiles}

    flow_by_name: dict[str, tuple[int | None, str | None]] = {}
    if flow:
        for p in profiles:
            name = p["name"]
            if not p.get("logged_in"):
                flow_by_name[name] = (None, "not logged in")
            else:
                flow_by_name[name] = await _read_flow(
                    name,
                    visible=visible,
                    flow_credits_fn=flow_credits_fn,
                    get_profile_fn=get_profile_fn,
                )

    colab_accounts = accounts_fn(current)["accounts"] if colab else []
    signed_in_colab: set[str] = set()
    colab_by_name: dict[str, tuple[float | None, float | None, int | None, str | None]] = {}
    if colab:
        for a in colab_accounts:
            name = a["name"]
            if a.get("signed_in") is None:  # the keychain could not be read
                colab_by_name[name] = (None, None, None, "sign-in unknown")
                signed_in_colab.add(name)
                continue
            if a.get("signed_in") is not True:
                continue
            signed_in_colab.add(name)
            colab_by_name[name] = _read_colab(name, colab_usage_fn)

    rows: list[dict[str, Any]] = []
    for name in sorted(set(profile_map) | signed_in_colab):
        is_profile = name in profile_map
        if not flow:
            f_credits, f_error = None, None
        elif is_profile:
            f_credits, f_error = flow_by_name[name]
        else:
            f_credits, f_error = None, "no aistudio profile"

        if not colab:
            c_units, c_rate, c_active, c_error = None, None, None, None
        elif name in colab_by_name:
            c_units, c_rate, c_active, c_error = colab_by_name[name]
        else:
            c_units, c_rate, c_active, c_error = None, None, None, "not signed in"

        rows.append({
            "name": name,
            "profile": is_profile,
            "current": name == current,
            "flow_credits": f_credits,
            "flow_error": f_error,
            "colab_units": c_units,
            "colab_rate_per_hour": c_rate,
            "colab_active": c_active,
            "colab_error": c_error,
        })

    totals = {
        "flow_credits": sum(r["flow_credits"] for r in rows if r["flow_credits"] is not None),
        "colab_units": round(
            sum((r["colab_units"] for r in rows if r["colab_units"] is not None), 0.0), 2
        ),
        "colab_rate_per_hour": round(
            sum(
                (r["colab_rate_per_hour"] for r in rows if r["colab_rate_per_hour"] is not None),
                0.0,
            ),
            2,
        ),
        "colab_active": sum(r["colab_active"] for r in rows if r["colab_active"] is not None),
    }
    return {"accounts": rows, "totals": totals}
