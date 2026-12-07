"""``aistudio colab``: run Google's Colab CLI (the google-colab-cli library) as one named account.

The Colab CLI signs in with OAuth and keeps one token and one session list. To keep several
accounts apart, each account gets its own keychain entry (``google-colab-cli`` /
``oauth_token:<account>``) and its own session list
(``~/.config/colab-cli/sessions-<account>.json``), the same layout as the ``colab-acc``
wrapper, so a sign-in made with either tool works for both.

google-colab-cli needs Python 3.12 or newer; on older Pythons it is not installed and the
command says so.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from aistudio.exceptions import (
    AuthError,
    NotFoundError,
    SchemaDriftError,
    ServerError,
    ValidationError,
)
from aistudio.paths import list_profiles

_ACCOUNT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Subcommands that start a Colab VM. A VM uses compute units while it runs (a GPU or TPU fast),
# so these need --allow-spend, the same rule as every other paid command here.
SPENDING_SUBCOMMANDS = frozenset({"new", "run"})

# Global options of the Colab CLI that take a value as the next word.
_VALUE_OPTIONS = frozenset({"-c", "--client-oauth-config", "--config", "--auth"})


def colab_account(profile_name: str, override: str | None = None) -> str:
    """The Colab account name: --account if given, else the aistudio profile's name."""
    account = override or profile_name
    if not _ACCOUNT.match(account):
        raise ValidationError(
            f"invalid Colab account name {account!r}",
            hint="use letters, digits, '.', '_' or '-' (at most 64 characters)",
        )
    return account


def config_dir() -> Path:
    return Path.home() / ".config" / "colab-cli"


_SESSION_FILE = re.compile(r"^sessions-(.+)\.json(?:\.lock)?$")


def _signed_in(account: str) -> bool | None:
    """Whether the keychain holds ACCOUNT's Colab token; None when the keychain can't be read."""
    try:
        import keyring

        return keyring.get_password("google-colab-cli", f"oauth_token:{account}") is not None
    except Exception:  # noqa: BLE001 (any keyring backend failure means "unknown", not a crash)
        return None


def _session_count(path: Path) -> int:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return 0
    return len(data) if isinstance(data, (dict, list)) else 0


def list_accounts(current: str) -> dict[str, Any]:
    """Every Colab account known here: the aistudio profiles plus any account with a session list.

    The token itself is never read out, only whether the keychain has one.
    """
    folder = config_dir()
    names = set(list_profiles())
    if folder.is_dir():
        for path in folder.iterdir():
            match = _SESSION_FILE.match(path.name)
            if match and _ACCOUNT.match(match.group(1)):
                names.add(match.group(1))
    profiles = set(list_profiles())
    accounts = [
        {"name": name, "current": name == current, "profile": name in profiles,
         "signed_in": _signed_in(name),
         "sessions": _session_count(folder / f"sessions-{name}.json")}
        for name in sorted(names)
    ]
    return {"accounts": accounts, "count": len(accounts), "current": current}


def subcommand(args: Sequence[str]) -> str | None:
    """The Colab subcommand in ARGS: the first word that is not an option or an option's value."""
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in _VALUE_OPTIONS:
            skip = True
        elif not arg.startswith("-"):
            return arg
    return None


def needs_spend_ack(args: Sequence[str]) -> bool:
    if any(a in ("-h", "--help") for a in args):
        return False
    return subcommand(args) in SPENDING_SUBCOMMANDS


def _load_colab() -> tuple[Any, Any]:
    try:
        import colab_cli.auth as auth
        import colab_cli.cli as colab_cli
    except ImportError as exc:
        hint = ("google-colab-cli needs Python 3.12 or newer; reinstall aistudio with one"
                if sys.version_info < (3, 12) else "reinstall aistudio to get google-colab-cli")
        raise NotFoundError("the Colab CLI (google-colab-cli) is not installed",
                            hint=hint) from exc
    return auth, colab_cli


def _reset_state() -> None:
    """Clear the Colab CLI's cached client and stores, in place: ``colab_cli.cli`` holds its own
    reference to the same object, so it is re-initialised rather than replaced."""
    common = sys.modules.get("colab_cli.common")
    state = getattr(common, "state", None)
    if state is not None:
        type(state).__init__(state)


def run_colab(account: str, args: Sequence[str]) -> int:
    """Run the Colab CLI with ARGS as ACCOUNT and return its exit code."""
    auth, colab_cli = _load_colab()
    folder = config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    saved = auth.KEYRING_USERNAME, auth.LEGACY_TOKEN_PATH
    auth.KEYRING_USERNAME = f"oauth_token:{account}"
    # The library would also read (and then delete) its single legacy token file; point that
    # at a per-account name nothing writes, so one account never picks up another's token.
    auth.LEGACY_TOKEN_PATH = str(folder / f"token-{account}.json.unused")
    argv = ["--config", str(folder / f"sessions-{account}.json"), *args]
    # The library keeps one module-level ``state`` that caches its signed-in client and session
    # list; a second run in the same process (``aistudio usage``) would reuse the first
    # account's client (live 2026-12-07: every account showed the first one's balance).
    _reset_state()
    # The library sets the root logger to DEBUG and adds its own handlers (a log file that
    # redacts secrets; stderr only with --logtostderr). aistudio's own root handlers would then
    # print every DEBUG record, request headers with the bearer token among them, so take them
    # off for the run and put everything back afterwards.
    root = logging.getLogger()
    saved_level, saved_handlers = root.level, list(root.handlers)
    for handler in saved_handlers:
        root.removeHandler(handler)
    try:
        colab_cli.app(args=argv, prog_name="colab")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    finally:
        auth.KEYRING_USERNAME, auth.LEGACY_TOKEN_PATH = saved
        for handler in list(root.handlers):
            if handler not in saved_handlers:
                root.removeHandler(handler)
                handler.close()
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
    return 0


_BALANCE = re.compile(r"^Current balance:\s*(-?\d+(?:\.\d+)?)\s+compute units?\b", re.MULTILINE)
_RATE = re.compile(r"^Usage rate:\s*(-?\d+(?:\.\d+)?)/hr\b", re.MULTILINE)
_ACTIVE = re.compile(r"^Active assignments:\s*(\d+)\b", re.MULTILINE)


class _SignInNeeded(Exception):  # noqa: N818 (a signal, not an error users see)
    """The Colab library wanted an interactive sign-in during a read-only summary."""


def colab_usage(account: str) -> dict[str, Any]:
    """Read ACCOUNT's Colab compute-unit balance with ``colab usage`` (free, read-only).

    Only call this for an account that is already signed in: for an account with no stored
    token, the Colab CLI opens a Google sign-in in the browser, which a summary must never do.
    """
    account = colab_account(account)
    auth, _ = _load_colab()
    # A stored token whose refresh fails makes the library start an interactive sign-in
    # (``_run_remote_flow``), which would leave a summary waiting for input: refuse it here.
    asked: list[bool] = []

    def no_sign_in(*_args: Any, **_kwargs: Any) -> Any:
        asked.append(True)
        raise _SignInNeeded

    saved_flow = getattr(auth, "_run_remote_flow", None)
    auth._run_remote_flow = no_sign_in
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            returncode = run_colab(account, ["usage"])
    except _SignInNeeded:
        returncode = 1
    finally:
        if saved_flow is None:
            del auth._run_remote_flow
        else:
            auth._run_remote_flow = saved_flow
    if asked:
        raise AuthError(f"the Colab sign-in for {account!r} has expired",
                        hint=f"sign in again: aistudio colab --account {account} usage")
    hint = f"re-run `aistudio colab --account {account} usage` to see Colab's own output"
    if returncode != 0:
        raise ServerError(f"colab usage for {account!r} exited with code {returncode}", hint=hint)
    text = buf.getvalue()
    balance = _BALANCE.search(text)
    if balance is None:
        err = SchemaDriftError("colab usage", (), "Current balance")
        err.hint = hint
        raise err
    rate = _RATE.search(text)
    active = _ACTIVE.search(text)
    return {
        "account": account,
        "balance": float(balance.group(1)),
        "rate_per_hour": float(rate.group(1)) if rate else 0.0,
        "active": int(active.group(1)) if active else 0,
    }
