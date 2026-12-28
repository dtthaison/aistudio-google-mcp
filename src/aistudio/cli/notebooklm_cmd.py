"""``aistudio notebooklm``: NotebookLM notebooks, sources, chat, notes, labels and sharing."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import click
from rich.table import Table

from aistudio._app import notebooklm as app
from aistudio._app.notebooklm_studio import check_target, write_text
from aistudio._auth.session import Session
from aistudio._notebooklm.client import NotebookClient
from aistudio.cli.error_handler import handle_errors
from aistudio.cli.inputs import read_text
from aistudio.cli.output import cells, confirm_or_fail, emit, json_option, stderr, stdout
from aistudio.cli.state import CliState
from aistudio.exceptions import ValidationError

T = TypeVar("T")
Data = dict[str, Any]

yes_option = click.option("-y", "--yes", is_flag=True, help="Do not ask for confirmation.")
source_option = click.option(
    "-s", "--source", "sources", multiple=True, metavar="SOURCE",
    help="Use only this source (id or exact title); repeat for more. Default: every source.")
text_file_option = click.option(
    "--file", "text_file", type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Read the text from a file instead.")
notebook_argument = click.argument("notebook")


def run(state: CliState, work: Callable[[NotebookClient], Awaitable[T]]) -> T:
    async def go() -> T:
        profile = state.profile()
        async with NotebookClient(Session.load(profile),
                                  reload=lambda: Session.load(profile)) as client:
            return await work(client)

    return asyncio.run(go())


def common(command: Callable[..., Any]) -> Callable[..., Any]:
    """The options and error handling every command here shares."""
    return json_option(click.pass_obj(handle_errors(command)))


def line(text: str, **style: Any) -> None:
    stdout.print(text, markup=False, highlight=False, **style)


def _show(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


_LONG = {"title", "query", "name", "source_ids", "notebook_ids"}  # columns that wrap


def table(key: str, *columns: str) -> Callable[[Data], None]:
    """A renderer for ``data[key]``, a list of dicts."""
    def render(data: Data) -> None:
        if not data[key]:
            line(f"No {key.replace('_', ' ')}.")
            return
        out = Table()
        for column in columns:
            out.add_column(column.replace("_", " "), no_wrap=column not in _LONG, overflow="fold",
                           min_width=12 if column in _LONG else None)
        for item in data[key]:
            out.add_row(*cells(*(_show(item.get(c)) for c in columns)))
        stdout.print(out)
    return render


def fields(data: Data) -> None:
    """Every plain value as ``name: value``, and nested ones indented below their name."""
    def walk(value: Any, name: str, depth: int) -> None:
        pad = "  " * depth
        if isinstance(value, dict):
            line(f"{pad}{name}:")
            for key, inner in value.items():
                walk(inner, key.replace("_", " "), depth + 1)
        elif isinstance(value, list):
            line(f"{pad}{name}:" + ("" if value else " none"))
            for inner in value:
                if isinstance(inner, dict):
                    first = " · ".join(_show(v) for v in inner.values()
                                       if v not in (None, "") and not isinstance(v, (dict, list)))
                    line(f"{pad}  - {first}")
                else:
                    line(f"{pad}  - {_show(inner)}")
        elif value is not None:
            line(f"{pad}{name}: {_show(value)}")

    for key, value in data.items():
        if key != "warnings":
            walk(value, key.replace("_", " "), 0)
    show_warnings(data)


def show_warnings(data: Data) -> None:
    for warning in data.get("warnings", []):
        stderr.print(f"Warning: {warning}", markup=False)


def listed(key: str, items: list[Data], **extra: Any) -> Data:
    return {**extra, key: items, "count": len(items)}


@click.group()
def notebooklm() -> None:
    """NotebookLM (notebook.google.com): notebooks, sources, answers and Studio products.

    NOTEBOOK is a notebook's id, link or exact title. Uses the same sign-in as the other
    commands, without a browser."""


# --- notebooks ---------------------------------------------------------------------------------


@notebooklm.command("list")
@click.option("--search", help="Only notebooks whose title contains TEXT.")
@common
def list_cmd(state: CliState, search: str | None, json_output: bool) -> None:
    """List your notebooks (free)."""
    items = run(state, app.list_notebooks)
    if search:
        items = [i for i in items if search.casefold() in i["title"].casefold()]
    emit(listed("notebooks", items), json_output=json_output,
         render=table("notebooks", "id", "title", "sources_count", "role"))


@notebooklm.command("get")
@notebook_argument
@common
def get_cmd(state: CliState, notebook: str, json_output: bool) -> None:
    """Show one notebook, its sources and its chat settings (free)."""
    emit(run(state, lambda c: app.get_notebook(c, notebook)), json_output=json_output,
         render=fields)


@notebooklm.command("create")
@click.argument("title")
@common
def create_cmd(state: CliState, title: str, json_output: bool) -> None:
    """Create an empty notebook (free)."""
    emit(run(state, lambda c: app.create_notebook(c, title)), json_output=json_output,
         render=fields)


@notebooklm.command("rename")
@notebook_argument
@click.argument("title", required=False)
@click.option("--emoji", help="The notebook's icon.")
@common
def rename_cmd(state: CliState, notebook: str, title: str | None, emoji: str | None,
               json_output: bool) -> None:
    """Change a notebook's title or emoji."""
    emit(run(state, lambda c: app.update_notebook(c, notebook, title=title, emoji=emoji)),
         json_output=json_output, render=fields)


@notebooklm.command("copy")
@notebook_argument
@click.argument("title")
@common
def copy_cmd(state: CliState, notebook: str, title: str, json_output: bool) -> None:
    """Copy a notebook, with its sources, under a new TITLE."""
    emit(run(state, lambda c: app.copy_notebook(c, notebook, title)), json_output=json_output,
         render=fields)


@notebooklm.command("delete")
@notebook_argument
@yes_option
@common
def delete_cmd(state: CliState, notebook: str, yes: bool, json_output: bool) -> None:
    """Delete a notebook with everything in it. This cannot be undone."""
    async def work(c: NotebookClient) -> Data:
        item = await app.get_notebook(c, notebook)
        confirm_or_fail(f"Delete the notebook {item['title']!r} and its {item['sources_count']} "
                        "source(s) for good?", yes=yes, json_output=json_output)
        return await app.delete_notebook(c, item["id"])

    emit(run(state, work), json_output=json_output, render=fields)


@notebooklm.command("summary")
@notebook_argument
@common
def summary_cmd(state: CliState, notebook: str, json_output: bool) -> None:
    """Show NotebookLM's summary of a notebook and its suggested topics."""
    def render(data: Data) -> None:
        line(data["summary"] or "No summary yet: the notebook has no ready source.")
        for topic in data["topics"]:
            line(f"- {topic['question']}")

    emit(run(state, lambda c: app.summarize(c, notebook)), json_output=json_output, render=render)


@notebooklm.command("suggest")
@notebook_argument
@click.option("--about", help="What the suggestions should be about.")
@click.option("--for", "kind", type=click.Choice(list(app.IDEAS)),
              help="Suggest prompts for \"make\" with this kind of product.")
@click.option("--language", metavar="CODE", help="With --for: their language.")
@source_option
@common
def suggest_cmd(state: CliState, notebook: str, about: str | None, kind: str | None,
                language: str | None, sources: tuple[str, ...], json_output: bool) -> None:
    """Suggest prompts and next questions for a notebook, or prompts for a product."""
    if language and not kind:
        raise ValidationError("--language goes with --for")
    if kind:
        emit(run(state, lambda c: app.suggest_for(c, notebook, kind, about=about, sources=sources,
                                                  language=language)),
             json_output=json_output, render=fields)
        return
    emit(run(state, lambda c: app.suggest(c, notebook, about=about, sources=sources)),
         json_output=json_output, render=fields)


# --- account -----------------------------------------------------------------------------------


@notebooklm.command("usage")
@common
def usage_cmd(state: CliState, json_output: bool) -> None:
    """Show how much NotebookLM quota is used and what each action costs (free)."""
    def render(data: Data) -> None:
        for name, window in data["windows"].items():
            line(f"{name.replace('_', '-')}: {_show(window['used_percent'])}% used, resets "
                 f"{window['resets_at'] or 'at an unknown time'}")
        for action in data["actions"]:
            if action["action"] and action["cost_percent"] is not None:
                out = action["available"] in (False, 0)
                state_text = "  (not enough quota left)" if out else ""
                line(f"  {action['action']}: about {action['cost_percent']:.2f}%{state_text}")

    emit(run(state, app.usage), json_output=json_output, render=render)


@notebooklm.command("language")
@click.argument("code", required=False)
@common
def language_cmd(state: CliState, code: str | None, json_output: bool) -> None:
    """Show the output language, or set it to CODE (e.g. en, vi) for the whole account."""
    async def work(c: NotebookClient) -> Data:
        if code:
            return await app.set_language(c, code)
        return {"output_language": await app.output_language(c)}

    emit(run(state, work), json_output=json_output,
         render=lambda d: line(d["output_language"] or "default"))


# --- chat --------------------------------------------------------------------------------------


@notebooklm.command("ask")
@notebook_argument
@click.argument("question", required=False)
@text_file_option
@source_option
@click.option("--fresh", is_flag=True,
              help="Do not show the model the notebook's earlier messages.")
@click.option("--save-note", metavar="TITLE", help="Also save the answer as a note.")
@common
def ask_cmd(state: CliState, notebook: str, question: str | None, text_file: Path | None,
            sources: tuple[str, ...], fresh: bool, save_note: str | None,
            json_output: bool) -> None:
    """Ask a notebook's sources; the answer cites them (uses a sliver of the quota).

    The question joins the notebook's own chat, as on the page."""
    text = read_text(question, text_file, arg="QUESTION", option="--file")

    def render(data: Data) -> None:
        line(data["answer"])
        if data["references"]:
            line("")
            for ref in data["references"]:
                passage = " ".join(ref["text"].split())
                line(f"[{ref['number']}] {ref['source_id']}: {passage[:160]}", style="dim")
        show_warnings(data)

    emit(run(state, lambda c: app.ask(c, notebook, text, sources=sources, follow_up=not fresh,
                                      save_as_note=save_note)),
         json_output=json_output, render=render)


@notebooklm.command("history")
@notebook_argument
@click.option("--limit", type=click.IntRange(1, 500), default=50, show_default=True,
              help="How many of the newest messages to show.")
@common
def history_cmd(state: CliState, notebook: str, limit: int, json_output: bool) -> None:
    """Show a notebook's chat, oldest message first (free)."""
    def render(data: Data) -> None:
        for message in data["messages"]:
            line(f"\n--- {message['role']} ({message['created_at']}) ---", style="dim")
            line(message["text"])
        if not data["messages"]:
            line("No messages.")

    emit(run(state, lambda c: app.history(c, notebook, limit)), json_output=json_output,
         render=render)


@notebooklm.command("clear-chat")
@notebook_argument
@yes_option
@common
def clear_chat_cmd(state: CliState, notebook: str, yes: bool, json_output: bool) -> None:
    """Delete a notebook's chat history. This cannot be undone."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        confirm_or_fail(f"Delete the chat history of notebook {nb}?", yes=yes,
                        json_output=json_output)
        return await app.delete_chat(c, nb)

    emit(run(state, work), json_output=json_output, render=fields)


@notebooklm.command("configure")
@notebook_argument
@click.option("--goal", type=click.Choice(sorted(app.GOALS)), help="How the chat should answer.")
@click.option("--prompt", help="Your own instructions for the chat (sets the goal to custom).")
@click.option("--length", type=click.Choice(sorted(app.LENGTHS)), help="How long answers are.")
@common
def configure_cmd(state: CliState, notebook: str, goal: str | None, prompt: str | None,
                  length: str | None, json_output: bool) -> None:
    """Show or change how a notebook's chat answers."""
    if prompt and goal not in (None, "custom"):
        raise ValidationError("--prompt goes with --goal custom")
    emit(run(state, lambda c: app.configure_chat(c, notebook, goal=goal, prompt=prompt,
                                                 length=length)),
         json_output=json_output, render=fields)


# --- sources -----------------------------------------------------------------------------------


@notebooklm.group("source")
def source() -> None:
    """A notebook's sources: links, files, text, Google Drive and Play Books."""


wait_option = click.option("--wait/--no-wait", default=True, show_default=True,
                           help="Wait until NotebookLM has read the source.")
timeout_option = click.option("--timeout", type=click.IntRange(1), default=300, show_default=True,
                              help="Seconds to wait.")


@source.command("list")
@notebook_argument
@common
def source_list(state: CliState, notebook: str, json_output: bool) -> None:
    """List a notebook's sources (free)."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        return listed("sources", await app.list_sources(c, nb), notebook=nb)

    emit(run(state, work), json_output=json_output,
         render=table("sources", "id", "title", "type", "status"))


@source.command("add")
@notebook_argument
@click.argument("items", nargs=-1, metavar="[URL_OR_FILE]...")
@click.option("--text", help="Add this text as a source (needs --title).")
@click.option("--drive", metavar="ID_OR_LINK", help="Add a Google Drive file.")
@click.option("--drive-type", type=click.Choice(list(app.DRIVE_TYPES)),
              help="The Drive file's type, when --drive is an id.")
@click.option("--title", help="A title for the one source being added.")
@wait_option
@timeout_option
@common
def source_add(state: CliState, notebook: str, items: tuple[str, ...], text: str | None,
               drive: str | None, drive_type: str | None, title: str | None, wait: bool,
               timeout: int, json_output: bool) -> None:
    """Add web pages, YouTube videos and local files, or text, or a Google Drive file.

    A Google Doc, Slides, Sheet or Drive PDF stays linked and can be refreshed."""
    if sum((bool(items), text is not None, drive is not None)) != 1:
        raise ValidationError("give links or files, or --text, or --drive (one kind at a time)")
    if text is not None and not title:
        raise ValidationError("--text needs --title")
    if drive_type and drive is None:
        raise ValidationError("--drive-type goes with --drive")
    if title and len(items) > 1:
        raise ValidationError("--title goes with a single source")
    for item in items:
        if "://" not in item and not Path(item).expanduser().is_file():
            raise ValidationError(f"{item!r} is not a link or an existing file")

    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        added: list[Data] = []
        try:
            if text is not None:
                added.append(await app.add_text(c, nb, title or "", text))
            elif drive is not None:
                added.append(await app.add_drive(c, nb, drive, kind=drive_type, title=title))
            for item in items:
                if "://" in item:
                    added.append(await app.add_url(c, nb, item))
                    if title:
                        added[-1] = await app.rename_source(c, nb, added[-1]["id"], title)
                else:
                    added.append(await app.add_file(c, nb, Path(item).expanduser(), title))
        except Exception:
            if added:
                stderr.print("Already added: " + ", ".join(a["id"] for a in added), markup=False)
            raise
        if wait:
            added = await app.wait_sources(c, nb, [a["id"] for a in added],
                                           timeout_s=float(timeout))
        data = listed("sources", added, notebook=nb)
        failed = [a for a in added if a["status"] == "error"]
        if failed:
            data["warnings"] = [f"NotebookLM could not read {a['title'] or a['id']!r}"
                                for a in failed]
        return data

    def render(data: Data) -> None:
        table("sources", "id", "title", "type", "status")(data)
        show_warnings(data)

    emit(run(state, work), json_output=json_output, render=render)


@source.command("wait")
@notebook_argument
@click.argument("items", nargs=-1, metavar="[SOURCE]...")
@timeout_option
@common
def source_wait(state: CliState, notebook: str, items: tuple[str, ...], timeout: int,
                json_output: bool) -> None:
    """Wait until sources (default: all) are ready."""
    async def work(c: NotebookClient) -> Data:
        nb, ids = await app.source_ids(c, notebook, items)
        return listed("sources", await app.wait_sources(c, nb, ids, timeout_s=float(timeout)),
                      notebook=nb)

    emit(run(state, work), json_output=json_output,
         render=table("sources", "id", "title", "type", "status"))


@source.command("text")
@notebook_argument
@click.argument("source_ref", metavar="SOURCE")
@click.option("--html", "as_html", is_flag=True, help="The page NotebookLM shows, as HTML.")
@click.option("-o", "--output", type=click.Path(dir_okay=False, path_type=Path),
              help="Write the text to a file.")
@click.option("--overwrite", is_flag=True, help="Replace the -o file if it is already there.")
@common
def source_text(state: CliState, notebook: str, source_ref: str, as_html: bool,
                output: Path | None, overwrite: bool, json_output: bool) -> None:
    """Print the full text NotebookLM read from a source (free)."""
    if output is not None:
        check_target(output, overwrite)
    data = run(state, lambda c: app.source_text(c, notebook, source_ref, as_html=as_html))
    if output is not None:
        write_text(output, data.pop("text"))
        data["file"] = str(output.resolve())
    emit(data, json_output=json_output,
         render=lambda d: line(d["text"] if "text" in d else d["file"]))


@source.command("guide")
@notebook_argument
@click.argument("source_ref", metavar="SOURCE")
@common
def source_guide(state: CliState, notebook: str, source_ref: str, json_output: bool) -> None:
    """Show NotebookLM's summary and key topics of one source."""
    emit(run(state, lambda c: app.source_guide(c, notebook, source_ref)),
         json_output=json_output, render=fields)


@source.command("search")
@notebook_argument
@click.argument("query")
@source_option
@click.option("--limit", type=click.IntRange(1), default=10, show_default=True,
              help="How many passages to show.")
@common
def source_search(state: CliState, notebook: str, query: str, sources: tuple[str, ...],
                  limit: int, json_output: bool) -> None:
    """Find the passages that match QUERY best, without asking the model."""
    def render(data: Data) -> None:
        for hit in data["hits"]:
            line(f"{hit['rank']}. {hit['source_id']} [{hit['start']}-{hit['end']}]", style="dim")
            line(hit["text"].strip())
        if not data["hits"]:
            line("No match.")

    emit(run(state, lambda c: app.search_sources(c, notebook, query, sources=sources,
                                                 limit=limit)),
         json_output=json_output, render=render)


@source.command("rename")
@notebook_argument
@click.argument("source_ref", metavar="SOURCE")
@click.argument("title")
@common
def source_rename(state: CliState, notebook: str, source_ref: str, title: str,
                  json_output: bool) -> None:
    """Change a source's title."""
    emit(run(state, lambda c: app.rename_source(c, notebook, source_ref, title)),
         json_output=json_output, render=fields)


@source.command("append")
@notebook_argument
@click.argument("source_ref", metavar="SOURCE")
@click.argument("text", required=False)
@text_file_option
@click.option("--heading", default="", help="A heading above the added text.")
@common
def source_append(state: CliState, notebook: str, source_ref: str, text: str | None,
                  text_file: Path | None, heading: str, json_output: bool) -> None:
    """Add text to the end of a text source."""
    body = read_text(text, text_file, arg="TEXT", option="--file")
    emit(run(state, lambda c: app.append_source(c, notebook, source_ref, body, heading)),
         json_output=json_output, render=fields)


@source.command("refresh")
@notebook_argument
@click.argument("source_ref", metavar="SOURCE")
@click.option("--check", is_flag=True, help="Only say whether the source is out of date.")
@common
def source_refresh(state: CliState, notebook: str, source_ref: str, check: bool,
                   json_output: bool) -> None:
    """Read a Google Drive source again, or only --check whether a source changed."""
    work = app.source_is_fresh if check else app.refresh_source
    emit(run(state, lambda c: work(c, notebook, source_ref)), json_output=json_output,
         render=fields)


@source.command("copy")
@notebook_argument
@click.argument("target")
@source_option
@common
def source_copy(state: CliState, notebook: str, target: str, sources: tuple[str, ...],
                json_output: bool) -> None:
    """Copy sources (default: all) to the TARGET notebook."""
    emit(run(state, lambda c: app.copy_sources(c, notebook, sources, target)),
         json_output=json_output, render=table("copied", "id", "title", "type"))


@source.command("delete")
@notebook_argument
@click.argument("items", nargs=-1, required=True, metavar="SOURCE...")
@yes_option
@common
def source_delete(state: CliState, notebook: str, items: tuple[str, ...], yes: bool,
                  json_output: bool) -> None:
    """Delete sources from a notebook."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        found = await app.list_sources(c, nb)
        chosen = {s["id"]: s for s in (app.pick(found, i, "source") for i in items)}
        ids = list(chosen)
        names = "; ".join(s["title"] or s["id"] for s in chosen.values())
        confirm_or_fail(f"Delete {len(ids)} source(s) from notebook {nb}: {names}?",
                        yes=yes, json_output=json_output)
        return await app.delete_sources(c, nb, ids)

    emit(run(state, work), json_output=json_output, render=fields)


@source.command("clean")
@notebook_argument
@yes_option
@common
def source_clean(state: CliState, notebook: str, yes: bool, json_output: bool) -> None:
    """Delete sources that failed to load and later copies of the same link."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        junk = app.junk_sources(await app.list_sources(c, nb))
        if not junk:
            return {"notebook": nb, "deleted": []}
        what = "; ".join(f"{j['title'] or j['id']} ({j['reason']})" for j in junk)
        confirm_or_fail(f"Delete {len(junk)} source(s): {what}?", yes=yes,
                        json_output=json_output)
        return await app.delete_sources(c, nb, [j["id"] for j in junk])

    emit(run(state, work), json_output=json_output, render=fields)


@source.command("books")
@common
def source_books(state: CliState, json_output: bool) -> None:
    """List your Google Play Books that NotebookLM can use (free)."""
    async def work(c: NotebookClient) -> Data:
        return listed("books", await app.list_books(c))

    emit(run(state, work), json_output=json_output, render=table("books", "id", "title", "blocked"))


@source.command("add-book")
@notebook_argument
@click.argument("book")
@common
def source_add_book(state: CliState, notebook: str, book: str, json_output: bool) -> None:
    """Add one of your Google Play Books (id or exact title from "books")."""
    emit(run(state, lambda c: app.add_book(c, notebook, book)), json_output=json_output,
         render=fields)


# --- notes -------------------------------------------------------------------------------------


@notebooklm.group("note")
def note() -> None:
    """A notebook's notes."""


@note.command("list")
@notebook_argument
@common
def note_list(state: CliState, notebook: str, json_output: bool) -> None:
    """List a notebook's notes (free)."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        return listed("notes", await app.list_notes(c, nb), notebook=nb)

    emit(run(state, work), json_output=json_output,
         render=table("notes", "id", "title", "updated_at"))


@note.command("get")
@notebook_argument
@click.argument("note_ref", metavar="NOTE")
@common
def note_get(state: CliState, notebook: str, note_ref: str, json_output: bool) -> None:
    """Print a note (free)."""
    async def work(c: NotebookClient) -> Data:
        return (await app.find_note(c, notebook, note_ref))[1]

    emit(run(state, work), json_output=json_output, render=lambda d: line(d["content"]))


@note.command("create")
@notebook_argument
@click.argument("title")
@click.argument("text", required=False)
@text_file_option
@common
def note_create(state: CliState, notebook: str, title: str, text: str | None,
                text_file: Path | None, json_output: bool) -> None:
    """Write a note with a TITLE."""
    body = read_text(text, text_file, arg="TEXT", option="--file")
    emit(run(state, lambda c: app.create_note(c, notebook, title, body)),
         json_output=json_output, render=fields)


@note.command("update")
@notebook_argument
@click.argument("note_ref", metavar="NOTE")
@click.argument("text", required=False)
@text_file_option
@click.option("--title", help="A new title.")
@common
def note_update(state: CliState, notebook: str, note_ref: str, text: str | None,
                text_file: Path | None, title: str | None, json_output: bool) -> None:
    """Replace a note's text, its title, or both."""
    body = None
    if text is not None or text_file is not None:
        body = read_text(text, text_file, arg="TEXT", option="--file")
    emit(run(state, lambda c: app.update_note(c, notebook, note_ref, title=title, content=body)),
         json_output=json_output, render=fields)


@note.command("delete")
@notebook_argument
@click.argument("note_ref", metavar="NOTE")
@yes_option
@common
def note_delete(state: CliState, notebook: str, note_ref: str, yes: bool,
                json_output: bool) -> None:
    """Delete a note."""
    async def work(c: NotebookClient) -> Data:
        nb, item = await app.find_note(c, notebook, note_ref)
        confirm_or_fail(f"Delete the note {item['title']!r}?", yes=yes, json_output=json_output)
        return await app.delete_note(c, nb, item["id"])

    emit(run(state, work), json_output=json_output, render=fields)


# --- labels ------------------------------------------------------------------------------------


@notebooklm.group("label")
def label() -> None:
    """Labels that group a notebook's sources."""


@label.command("list")
@notebook_argument
@common
def label_list(state: CliState, notebook: str, json_output: bool) -> None:
    """List a notebook's labels and their sources (free)."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        return listed("labels", await app.list_labels(c, nb), notebook=nb)

    emit(run(state, work), json_output=json_output,
         render=table("labels", "id", "name", "emoji", "source_ids"))


@label.command("create")
@notebook_argument
@click.argument("name")
@click.option("--emoji", default="", help="The label's icon.")
@common
def label_create(state: CliState, notebook: str, name: str, emoji: str,
                 json_output: bool) -> None:
    """Create an empty label."""
    emit(run(state, lambda c: app.create_label(c, notebook, name, emoji)),
         json_output=json_output, render=fields)


@label.command("generate")
@notebook_argument
@click.option("--all", "all_sources", is_flag=True,
              help="Sort every source again, not only those without a label.")
@yes_option
@common
def label_generate(state: CliState, notebook: str, all_sources: bool, yes: bool,
                   json_output: bool) -> None:
    """Let NotebookLM sort the sources into labels."""
    if all_sources:
        confirm_or_fail("Sort every source again? This replaces the labels you have", yes=yes,
                        json_output=json_output)
    emit(run(state, lambda c: app.generate_labels(c, notebook, all_sources=all_sources)),
         json_output=json_output, render=table("labels", "id", "name", "emoji", "source_ids"))


@label.command("update")
@notebook_argument
@click.argument("label_ref", metavar="LABEL")
@click.option("--name", help="A new name.")
@click.option("--emoji", help="A new icon.")
@click.option("--add", multiple=True, metavar="SOURCE", help="Put a source in the label.")
@click.option("--remove", multiple=True, metavar="SOURCE", help="Take a source out of it.")
@common
def label_update(state: CliState, notebook: str, label_ref: str, name: str | None,
                 emoji: str | None, add: tuple[str, ...], remove: tuple[str, ...],
                 json_output: bool) -> None:
    """Rename a label, change its icon, or change which sources it holds."""
    emit(run(state, lambda c: app.update_label(c, notebook, label_ref, name=name, emoji=emoji,
                                               add=add, remove=remove)),
         json_output=json_output, render=fields)


@label.command("delete")
@notebook_argument
@click.argument("label_ref", metavar="LABEL")
@yes_option
@common
def label_delete(state: CliState, notebook: str, label_ref: str, yes: bool,
                 json_output: bool) -> None:
    """Delete a label; its sources stay."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        item = app.pick(await app.list_labels(c, nb), label_ref, "label", name="name")
        confirm_or_fail(f"Delete the label {item['name']!r}?", yes=yes, json_output=json_output)
        return await app.delete_label(c, nb, item["id"])

    emit(run(state, work), json_output=json_output, render=fields)


# --- collections -------------------------------------------------------------------------------


@notebooklm.group("collection")
def collection() -> None:
    """Collections that group notebooks on the home page."""


@collection.command("list")
@common
def collection_list(state: CliState, json_output: bool) -> None:
    """List your collections and their notebooks (free)."""
    async def work(c: NotebookClient) -> Data:
        return listed("collections", await app.list_collections(c))

    emit(run(state, work), json_output=json_output,
         render=table("collections", "id", "name", "emoji", "notebook_ids"))


@collection.command("create")
@click.argument("name")
@common
def collection_create(state: CliState, name: str, json_output: bool) -> None:
    """Create an empty collection."""
    emit(run(state, lambda c: app.create_collection(c, name)), json_output=json_output,
         render=fields)


@collection.command("update")
@click.argument("collection_ref", metavar="COLLECTION")
@click.option("--name", help="A new name.")
@click.option("--emoji", help="A new icon.")
@click.option("--add", multiple=True, metavar="NOTEBOOK", help="Put a notebook in it.")
@click.option("--remove", multiple=True, metavar="NOTEBOOK", help="Take a notebook out of it.")
@common
def collection_update(state: CliState, collection_ref: str, name: str | None, emoji: str | None,
                      add: tuple[str, ...], remove: tuple[str, ...], json_output: bool) -> None:
    """Rename a collection, change its icon, or change which notebooks it holds."""
    emit(run(state, lambda c: app.update_collection(c, collection_ref, name=name, emoji=emoji,
                                                    add=add, remove=remove)),
         json_output=json_output, render=fields)


@collection.command("delete")
@click.argument("collection_ref", metavar="COLLECTION")
@yes_option
@common
def collection_delete(state: CliState, collection_ref: str, yes: bool, json_output: bool) -> None:
    """Delete a collection; its notebooks stay."""
    async def work(c: NotebookClient) -> Data:
        item = app.pick(await app.list_collections(c), collection_ref, "collection", name="name")
        confirm_or_fail(f"Delete the collection {item['name']!r}?", yes=yes,
                        json_output=json_output)
        return await app.delete_collection(c, item["id"])

    emit(run(state, work), json_output=json_output, render=fields)


# --- sharing -----------------------------------------------------------------------------------


@notebooklm.group("share")
def share() -> None:
    """Who can open a notebook."""


@share.command("status")
@notebook_argument
@common
def share_status(state: CliState, notebook: str, json_output: bool) -> None:
    """Show who can open a notebook (free)."""
    emit(run(state, lambda c: app.sharing(c, notebook)), json_output=json_output, render=fields)


@share.command("public")
@notebook_argument
@click.option("--on/--off", "public", default=None, required=True,
              help="Let anyone with the link open it, or only the people you invited.")
@yes_option
@common
def share_public(state: CliState, notebook: str, public: bool, yes: bool,
                 json_output: bool) -> None:
    """Turn a notebook's public link on or off."""
    async def work(c: NotebookClient) -> Data:
        item = await app.get_notebook(c, notebook)
        if public:
            confirm_or_fail(f"Let anyone with the link open {item['title']!r} and its sources?",
                            yes=yes, json_output=json_output)
        return await app.set_public(c, item["id"], public)

    emit(run(state, work), json_output=json_output, render=fields)


@share.command("view")
@notebook_argument
@click.argument("level", type=click.Choice(["full", "chat"]))
@common
def share_view(state: CliState, notebook: str, level: str, json_output: bool) -> None:
    """Choose what viewers see: the full notebook or only its chat."""
    emit(run(state, lambda c: app.set_view(c, notebook, level == "chat")),
         json_output=json_output, render=fields)


@share.command("add")
@notebook_argument
@click.argument("emails", nargs=-1, required=True, metavar="EMAIL...")
@click.option("--role", type=click.Choice(sorted(app.ROLE_CODES)), default="viewer",
              show_default=True, help="What they may do.")
@click.option("--notify", is_flag=True, help="Send them an email from Google.")
@click.option("--message", default="", help="A message for that email.")
@yes_option
@common
def share_add(state: CliState, notebook: str, emails: tuple[str, ...], role: str, notify: bool,
              message: str, yes: bool, json_output: bool) -> None:
    """Give people access to a notebook, or change their role."""
    if message and not notify:
        raise ValidationError("--message goes with --notify")
    async def work(c: NotebookClient) -> Data:
        item = await app.get_notebook(c, notebook)
        confirm_or_fail(f"Give {', '.join(emails)} {role} access to {item['title']!r}?", yes=yes,
                        json_output=json_output)
        return await app.share_with(c, item["id"], emails, role=role, notify=notify,
                                    message=message)

    emit(run(state, work), json_output=json_output, render=fields)


@share.command("remove")
@notebook_argument
@click.argument("emails", nargs=-1, required=True, metavar="EMAIL...")
@yes_option
@common
def share_remove(state: CliState, notebook: str, emails: tuple[str, ...], yes: bool,
                 json_output: bool) -> None:
    """Take people's access to a notebook away."""
    async def work(c: NotebookClient) -> Data:
        item = await app.get_notebook(c, notebook)
        confirm_or_fail(f"Take access to {item['title']!r} away from {', '.join(emails)}?",
                        yes=yes, json_output=json_output)
        return await app.share_with(c, item["id"], emails, role=None)

    emit(run(state, work), json_output=json_output, render=fields)
