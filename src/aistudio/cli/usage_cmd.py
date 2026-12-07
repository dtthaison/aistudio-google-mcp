"""``aistudio usage``: Flow credits and Colab compute units across every account."""

from __future__ import annotations

import asyncio
from typing import Any

import click

from aistudio._app.usage import usage_summary
from aistudio.cli.error_handler import handle_errors
from aistudio.cli.output import emit, json_option, stdout
from aistudio.cli.state import CliState
from aistudio.exceptions import ValidationError
from aistudio.paths import resolve_profile_name

_FLOW_REASONS = frozenset({"not logged in", "no aistudio profile"})
_COLAB_REASONS = frozenset({"not signed in", "sign-in unknown"})


def _flow_cell(row: dict[str, Any]) -> str:
    if row["flow_credits"] is not None:
        return f"Flow {row['flow_credits']} credits"
    err = row["flow_error"]
    if err in _FLOW_REASONS:
        return f"Flow {err}"
    if err:
        return f"Flow error: {err}"
    return ""


def _colab_cell(row: dict[str, Any]) -> str:
    if row["colab_units"] is not None:
        rate = row["colab_rate_per_hour"] or 0.0
        active = row["colab_active"] or 0
        return f"Colab {row['colab_units']:.2f} units ({rate:.2f}/hr, {active} running)"
    err = row["colab_error"]
    if err in _COLAB_REASONS:
        return f"Colab {err}"
    if err:
        return f"Colab error: {err}"
    return ""


def _render(data: dict[str, Any], *, show_flow: bool = True, show_colab: bool = True) -> None:
    totals = data["totals"]
    rows: list[tuple[str, str, str, str]] = [
        (
            "*" if a["current"] else " ",
            a["name"],
            _flow_cell(a) if show_flow else "",
            _colab_cell(a) if show_colab else "",
        )
        for a in data["accounts"]
    ]
    total_flow = f"Flow {totals['flow_credits']} credits" if show_flow else ""
    total_colab = (
        f"Colab {totals['colab_units']:.2f} units "
        f"({totals['colab_rate_per_hour']:.2f}/hr, {totals['colab_active']} running)"
        if show_colab
        else ""
    )
    rows.append((" ", "Total", total_flow, total_colab))
    name_w = max(len(name) for _, name, _, _ in rows)
    flow_w = max(len(flow_col) for _, _, flow_col, _ in rows) if show_flow else 0
    for marker, name, flow_col, colab_col in rows:
        parts = [f"{marker} {name:<{name_w}}"]
        if show_flow and show_colab:
            parts.append(f"{flow_col:<{flow_w}}")
            parts.append(colab_col)
        elif show_flow:
            parts.append(flow_col)
        elif show_colab:
            parts.append(colab_col)
        stdout.print("  ".join(parts).rstrip(), markup=False)


@click.command("usage")
@click.option("--no-flow", is_flag=True, help="Skip Flow credit checks (opens no browser).")
@click.option("--no-colab", is_flag=True, help="Skip Colab compute-unit checks.")
@click.option("--visible", is_flag=True, help="Show browser windows instead of minimizing them.")
@json_option
@click.pass_obj
@handle_errors
def usage(
    state: CliState, no_flow: bool, no_colab: bool, visible: bool, json_output: bool
) -> None:
    """Flow credits and Colab compute units for every account (free: reads balances, spends
    nothing)."""
    if no_flow and no_colab:
        raise ValidationError(
            "cannot combine --no-flow and --no-colab",
            hint="leave at least one of Flow or Colab enabled",
        )
    if not no_flow:
        state.require_browser()
    current = resolve_profile_name(state.profile_name)
    result = asyncio.run(
        usage_summary(current, flow=not no_flow, colab=not no_colab, visible=visible)
    )
    emit(
        result,
        json_output=json_output,
        render=lambda d: _render(d, show_flow=not no_flow, show_colab=not no_colab),
    )
