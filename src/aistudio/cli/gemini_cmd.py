"""``aistudio gemini``: chat, models and conversation history on gemini.google.com."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from aistudio._app.gemini import gemini_chat, gemini_chats, gemini_get, gemini_models
from aistudio.cli.error_handler import handle_errors
from aistudio.cli.inputs import read_text
from aistudio.cli.output import cells, emit, json_option, stderr, stdout
from aistudio.cli.state import CliState


def _format_unix(seconds: int | None) -> str:
    if seconds is None:
        return ""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _render_chat(data: dict[str, Any]) -> None:
    stdout.print(data["text"], markup=False, highlight=False)
    meta = f"{data['chat_id']} · {data['model']}" if data.get("model") else data["chat_id"]
    stdout.print(meta, style="dim", markup=False, highlight=False)
    for warning in data.get("warnings", []):
        stderr.print(f"Warning: {warning}", markup=False)


def _render_models(data: dict[str, Any]) -> None:
    if not data["models"]:
        stdout.print("No models.", markup=False)
        return
    table = Table()
    table.add_column("name", no_wrap=True)
    table.add_column("label")
    table.add_column("description")
    table.add_column("id", no_wrap=True)
    for m in data["models"]:
        table.add_row(*cells(m["name"], m["label"], m["description"], m["id"]))
    stdout.print(table)


def _render_chats(data: dict[str, Any]) -> None:
    if not data["chats"]:
        stdout.print("No chats.", markup=False)
        return
    table = Table()
    table.add_column("id", no_wrap=True)
    table.add_column("updated", no_wrap=True)
    table.add_column("title", overflow="fold")
    for c in data["chats"]:
        table.add_row(*cells(c["id"], _format_unix(c["updated"]), c["title"]))
    stdout.print(table)


def _render_get(data: dict[str, Any]) -> None:
    stdout.print(f"{data['id']}  {data['url']}", markup=False, highlight=False)
    for turn in data["turns"]:
        when = _format_unix(turn["created"])
        model = turn["model"] or "unknown"
        stdout.print(f"\n--- user ({when}) ---", style="dim", markup=False, highlight=False)
        stdout.print(turn["prompt"], markup=False, highlight=False)
        stdout.print(f"--- {model} ---", style="dim", markup=False, highlight=False)
        stdout.print(turn["text"], markup=False, highlight=False)


@click.group()
def gemini() -> None:
    """Chat with the Gemini web app (gemini.google.com) through your signed-in browser."""


@gemini.command("chat")
@click.argument("prompt", required=False)
@click.option(
    "--prompt-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Read the prompt from a file instead.",
)
@click.option(
    "-m",
    "--model",
    help='Model name or unique prefix/substring, e.g. "auto", "hydrogen", "neon".',
)
@click.option(
    "--chat",
    help="Continue a conversation (c_<hex>, <hex>, or https://gemini.google.com/app/<hex>).",
)
@click.option(
    "--timeout",
    type=click.IntRange(1),
    default=300,
    show_default=True,
    help="Seconds to wait for Gemini to finish answering.",
)
@click.option("--visible", is_flag=True, help="Show the browser window.")
@json_option
@click.pass_obj
@handle_errors
def chat_cmd(
    state: CliState,
    prompt: str | None,
    prompt_file: Path | None,
    model: str | None,
    chat: str | None,
    timeout: int,
    visible: bool,
    json_output: bool,
) -> None:
    """Send a prompt to the Gemini app (uses your Gemini app daily limits, no credits)."""
    state.require_browser()
    content = read_text(prompt, prompt_file, arg="PROMPT", option="--prompt-file")
    window = "visible" if visible else "minimized"

    def notice() -> None:
        stderr.print(f"Asking Gemini in a {window} Chrome window…", markup=False)

    result = asyncio.run(
        gemini_chat(
            state.profile(),
            content,
            model=model,
            chat=chat,
            timeout_s=float(timeout),
            visible=visible,
            on_start=None if json_output else notice,
        )
    )
    emit(result, json_output=json_output, render=_render_chat)


@gemini.command("models")
@click.option("--visible", is_flag=True, help="Show the browser window.")
@json_option
@click.pass_obj
@handle_errors
def models_cmd(state: CliState, visible: bool, json_output: bool) -> None:
    """List the Gemini app models this account can pick (free)."""
    state.require_browser()
    result = asyncio.run(gemini_models(state.profile(), visible=visible))
    emit(result, json_output=json_output, render=_render_models)


@gemini.command("chats")
@click.option("--search", help="Only conversations whose title or id contains TEXT.")
@click.option("--visible", is_flag=True, help="Show the browser window.")
@json_option
@click.pass_obj
@handle_errors
def chats_cmd(state: CliState, search: str | None, visible: bool, json_output: bool) -> None:
    """List your Gemini app conversations, newest first (free)."""
    state.require_browser()
    result = asyncio.run(gemini_chats(state.profile(), search=search, visible=visible))
    emit(result, json_output=json_output, render=_render_chats)


@gemini.command("get")
@click.argument("chat_id")
@click.option("--visible", is_flag=True, help="Show the browser window.")
@json_option
@click.pass_obj
@handle_errors
def get_cmd(state: CliState, chat_id: str, visible: bool, json_output: bool) -> None:
    """Show one Gemini app conversation's turns, oldest first (free)."""
    state.require_browser()
    result = asyncio.run(gemini_get(state.profile(), chat_id, visible=visible))
    emit(result, json_output=json_output, render=_render_get)
