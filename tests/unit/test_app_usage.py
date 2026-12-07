import asyncio
from pathlib import Path

from aistudio._app.usage import usage_summary
from aistudio.exceptions import BrowserError, ServerError
from aistudio.paths import Profile


def _fake_profile(name: str) -> Profile:
    return Profile(name=name, root=Path("fake-profiles") / name)


async def test_usage_summary_merges_rows_in_order_and_sums_totals():
    in_flight = 0
    seen_flow: list[tuple[str, bool]] = []

    def profiles_fn(current: str):
        assert current == "work"
        return {
            "profiles": [
                {"name": "work", "current": True, "logged_in": True},
                {"name": "personal", "current": False, "logged_in": True},
                {"name": "idle", "current": False, "logged_in": False},
            ]
        }

    def accounts_fn(current: str):
        assert current == "work"
        return {
            "accounts": [
                {"name": "idle", "current": False, "profile": True, "signed_in": False,
                 "sessions": 0},
                {"name": "lab", "current": False, "profile": False, "signed_in": True,
                 "sessions": 2},
                {"name": "leftover", "current": False, "profile": False, "signed_in": False,
                 "sessions": 0},
                {"name": "personal", "current": False, "profile": True, "signed_in": False,
                 "sessions": 0},
                {"name": "work", "current": True, "profile": True, "signed_in": True,
                 "sessions": 1},
            ]
        }

    async def flow_credits_fn(profile: Profile, *, visible: bool = False):
        nonlocal in_flight
        in_flight += 1
        assert in_flight == 1  # one browser at a time
        seen_flow.append((profile.name, visible))
        await asyncio.sleep(0)
        in_flight -= 1
        return {"credits": {"work": 642, "personal": 58}[profile.name]}

    def colab_usage_fn(account: str):
        return {
            "work": {"account": "work", "balance": 5.55, "rate_per_hour": 0.0, "active": 0},
            "lab": {"account": "lab", "balance": 256.03, "rate_per_hour": 9.59, "active": 1},
        }[account]

    result = await usage_summary(
        "work",
        visible=True,
        flow_credits_fn=flow_credits_fn,
        colab_usage_fn=colab_usage_fn,
        profiles_fn=profiles_fn,
        accounts_fn=accounts_fn,
        get_profile_fn=_fake_profile,
    )

    assert seen_flow == [("work", True), ("personal", True)]
    assert result["accounts"] == [
        {
            "name": "idle",
            "profile": True,
            "current": False,
            "flow_credits": None,
            "flow_error": "not logged in",
            "colab_units": None,
            "colab_rate_per_hour": None,
            "colab_active": None,
            "colab_error": "not signed in",
        },
        {
            "name": "lab",
            "profile": False,
            "current": False,
            "flow_credits": None,
            "flow_error": "no aistudio profile",
            "colab_units": 256.03,
            "colab_rate_per_hour": 9.59,
            "colab_active": 1,
            "colab_error": None,
        },
        {
            "name": "personal",
            "profile": True,
            "current": False,
            "flow_credits": 58,
            "flow_error": None,
            "colab_units": None,
            "colab_rate_per_hour": None,
            "colab_active": None,
            "colab_error": "not signed in",
        },
        {
            "name": "work",
            "profile": True,
            "current": True,
            "flow_credits": 642,
            "flow_error": None,
            "colab_units": 5.55,
            "colab_rate_per_hour": 0.0,
            "colab_active": 0,
            "colab_error": None,
        },
    ]
    assert result["totals"] == {
        "flow_credits": 700,
        "colab_units": 261.58,
        "colab_rate_per_hour": 9.59,
        "colab_active": 1,
    }


async def test_failure_on_one_account_still_reads_the_next():
    seen: list[str] = []

    def profiles_fn(current: str):
        return {
            "profiles": [
                {"name": "alpha", "current": True, "logged_in": True},
                {"name": "beta", "current": False, "logged_in": True},
            ]
        }

    def accounts_fn(current: str):
        return {
            "accounts": [
                {"name": "alpha", "current": True, "profile": True, "signed_in": True,
                 "sessions": 0},
                {"name": "beta", "current": False, "profile": True, "signed_in": True,
                 "sessions": 0},
            ]
        }

    async def flow_credits_fn(profile: Profile, *, visible: bool = False):
        seen.append(profile.name)
        if profile.name == "alpha":
            raise BrowserError("window closed")
        return {"credits": 120}

    def colab_usage_fn(account: str):
        if account == "beta":
            raise ServerError("colab timed out")
        return {"account": account, "balance": 12.5, "rate_per_hour": 1.25, "active": 1}

    result = await usage_summary(
        "alpha",
        flow_credits_fn=flow_credits_fn,
        colab_usage_fn=colab_usage_fn,
        profiles_fn=profiles_fn,
        accounts_fn=accounts_fn,
        get_profile_fn=_fake_profile,
    )

    assert seen == ["alpha", "beta"]
    alpha, beta = result["accounts"]
    assert alpha["flow_credits"] is None and alpha["flow_error"] == "window closed"
    assert alpha["colab_units"] == 12.5 and alpha["colab_error"] is None
    assert beta["flow_credits"] == 120 and beta["flow_error"] is None
    assert beta["colab_units"] is None and beta["colab_error"] == "colab timed out"
    assert result["totals"] == {
        "flow_credits": 120,
        "colab_units": 12.5,
        "colab_rate_per_hour": 1.25,
        "colab_active": 1,
    }


async def test_not_signed_in_colab_account_is_never_passed_to_colab_usage():
    called: list[str] = []

    def profiles_fn(current: str):
        return {
            "profiles": [
                {"name": "signed", "current": True, "logged_in": False},
                {"name": "unsigned", "current": False, "logged_in": False},
                {"name": "unknown", "current": False, "logged_in": False},
            ]
        }

    def accounts_fn(current: str):
        return {
            "accounts": [
                {"name": "leftover", "current": False, "profile": False, "signed_in": False,
                 "sessions": 1},
                {"name": "signed", "current": True, "profile": True, "signed_in": True,
                 "sessions": 1},
                {"name": "unknown", "current": False, "profile": True, "signed_in": None,
                 "sessions": 0},
                {"name": "unsigned", "current": False, "profile": True, "signed_in": False,
                 "sessions": 0},
            ]
        }

    def colab_usage_fn(account: str):
        called.append(account)
        return {"account": account, "balance": 10.0, "rate_per_hour": 0.0, "active": 0}

    result = await usage_summary(
        "signed",
        flow=False,
        colab_usage_fn=colab_usage_fn,
        profiles_fn=profiles_fn,
        accounts_fn=accounts_fn,
        get_profile_fn=_fake_profile,
    )

    assert called == ["signed"]
    assert [r["name"] for r in result["accounts"]] == ["signed", "unknown", "unsigned"]
    by_name = {r["name"]: r for r in result["accounts"]}
    assert by_name["unsigned"]["colab_error"] == "not signed in"
    assert by_name["unknown"]["colab_error"] == "sign-in unknown"  # keychain unreadable


async def test_flow_false_never_calls_flow_credits_and_colab_false_skips_colab():
    async def no_flow(profile: Profile, *, visible: bool = False):
        raise AssertionError("flow_credits_fn must not be called when flow=False")

    def no_colab(account: str):
        raise AssertionError("colab_usage_fn must not be called when colab=False")

    def profiles_fn(current: str):
        return {"profiles": [{"name": "work", "current": True, "logged_in": True}]}

    def accounts_fn(current: str):
        return {
            "accounts": [
                {"name": "lab", "current": False, "profile": False, "signed_in": True,
                 "sessions": 1},
                {"name": "work", "current": True, "profile": True, "signed_in": True,
                 "sessions": 0},
            ]
        }

    only_colab = await usage_summary(
        "work",
        flow=False,
        flow_credits_fn=no_flow,
        colab_usage_fn=lambda a: {"account": a, "balance": 1.0, "rate_per_hour": 0.0, "active": 0},
        profiles_fn=profiles_fn,
        accounts_fn=accounts_fn,
        get_profile_fn=_fake_profile,
    )
    assert all(
        r["flow_credits"] is None and r["flow_error"] is None for r in only_colab["accounts"]
    )

    only_flow = await usage_summary(
        "work",
        colab=False,
        flow_credits_fn=lambda p, *, visible=False: asyncio.sleep(0, result={"credits": 50}),
        colab_usage_fn=no_colab,
        profiles_fn=profiles_fn,
        accounts_fn=accounts_fn,
        get_profile_fn=_fake_profile,
    )
    assert [r["name"] for r in only_flow["accounts"]] == ["work"]
    row = only_flow["accounts"][0]
    assert row["flow_credits"] == 50
    assert (row["colab_units"], row["colab_rate_per_hour"], row["colab_active"],
            row["colab_error"]) == (None, None, None, None)
