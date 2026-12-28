"""``aistudio notebooklm make|product|research``: Studio products and source research."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import click

from aistudio._app import notebooklm as app
from aistudio._app import notebooklm_studio as studio
from aistudio._notebooklm.client import NotebookClient
from aistudio.cli.inputs import read_text
from aistudio.cli.notebooklm_cmd import (
    Data,
    common,
    fields,
    line,
    listed,
    notebook_argument,
    notebooklm,
    run,
    source_option,
    table,
    text_file_option,
    yes_option,
)
from aistudio.cli.output import confirm_or_fail, emit, stderr
from aistudio.cli.state import CliState
from aistudio.exceptions import ValidationError

F = TypeVar("F", bound=Callable[..., Any])

max_quota_option = click.option(
    "--max-quota", type=click.FloatRange(min=0, min_open=True), metavar="PERCENT",
    help="The most quota this run may use, in percent. Without it nothing is made: the command "
         "only says what it would cost.")
product_argument = click.argument("product_ref", metavar="PRODUCT")


def _wait(default: int) -> Callable[[F], F]:
    def add(command: F) -> F:
        command = click.option("--timeout", type=click.IntRange(1), default=default,
                               show_default=True, help="Seconds to wait.")(command)
        return click.option("--wait/--no-wait", default=True, show_default=True,
                            help="Wait until it is finished.")(command)
    return add


def _render_run(data: Data) -> None:
    if data.get("quote_only"):
        quota = data["quota"]
        cost = quota["estimated_percent"]
        price = "an unknown share" if cost is None else f"about {cost:g}%"
        line(f"{data['kind']}: {price} of your NotebookLM quota. Nothing was started; add "
             "--max-quota PERCENT to run it.")
        return
    fields({k: v for k, v in data.items() if k != "source_ids"})


# --- make --------------------------------------------------------------------------------------


@notebooklm.group("make")
def make() -> None:
    """Make a Studio product from a notebook (uses NotebookLM quota).

    Without --max-quota a command only says what it would cost."""


def _choice(name: str, values: dict[str, int], text: str) -> Callable[[F], F]:
    return click.option(name, type=click.Choice(list(values)), help=text)


def _maker(kind: str, about: str, timeout: int, *options: Callable[[Any], Any]) -> None:
    """Register ``make KIND``; ``options`` are the ones only this kind has."""
    formats = studio.FORMATS[kind]

    def command(state: CliState, notebook: str, prompt: str | None, text_file: Path | None,
                sources: tuple[str, ...], language: str | None, max_quota: float | None,
                wait: bool, timeout: int, output: Path | None, json_output: bool,
                later: bool, review: bool = False, save_as: str | None = None,
                **chosen: Any) -> None:
        if text_file is not None:
            prompt = read_text(prompt, text_file, arg="PROMPT", option="--file")
        if later and wait:
            wait = False  # NotebookLM decides when it runs
        if review and output:
            raise ValidationError("--review stops at a draft, so there is no file for -o yet")
        if (output or save_as) and not wait:
            raise ValidationError("-o and --save-as need --wait (and no --later)")
        if save_as and not output:
            raise ValidationError("--save-as goes with -o")
        product = studio.Product(kind, prompt, language,
                                 {k: v for k, v in chosen.items() if v not in (None, ())})

        def started(data: Data) -> None:
            if not json_output:
                stderr.print(f"Started {kind} {data['id']}"
                             + ("; waiting for NotebookLM…" if wait else ""), markup=False)

        emit(run(state, lambda c: studio.generate(
            c, notebook, product, sources=sources, max_quota=max_quota, later=later,
            review=review,
            wait_s=float(timeout) if wait else None, output=output, fmt=save_as,
            on_start=started)), json_output=json_output, render=_render_run)

    command.__doc__ = about
    wrapped: Any = common(command)
    if len(formats) > 1:
        wrapped = click.option("--save-as", type=click.Choice(formats),
                               help=f"File type for -o (default {formats[0]}).")(wrapped)
    wrapped = click.option("-o", "--output", type=click.Path(path_type=Path),
                           help="Save the finished file here (a file or a folder).")(wrapped)
    wrapped = max_quota_option(_wait(timeout)(wrapped))
    wrapped = click.option("--later", is_flag=True,
                           help="NotebookLM's \"Generate later\": it runs when there is room; do "
                                "not wait for it.")(wrapped)
    wrapped = click.option("--language", metavar="CODE",
                           help="Its language, e.g. en or vi (default: the account's).")(wrapped)
    wrapped = source_option(text_file_option(wrapped))
    for option in reversed(options):
        wrapped = option(wrapped)
    make.command(kind)(notebook_argument(click.argument("prompt", required=False)(wrapped)))


def _show_type(_ctx: click.Context, _param: click.Parameter, value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", value):
        raise click.BadParameter("a type is lower-case words joined by _")
    return value


def _review(what: str) -> Callable[[F], F]:
    return click.option("--review", is_flag=True,
                        help=f"Stop at a draft of the {what}: \"product get\" shows it and "
                             "\"product approve\" goes on.")


_images = click.option("--images/--no-images", default=None, help="Use pictures from the sources.")
_quantity = _choice("--quantity", studio.QUANTITIES, "How many (default standard).")
_difficulty = _choice("--difficulty", studio.DIFFICULTIES, "How hard (default medium).")

_maker("audio", "Make an audio overview; PROMPT says what to focus on.", 1800,
       _choice("--format", studio.AUDIO_FORMATS, "Kind of show (default deep-dive)."),
       _choice("--length", studio.AUDIO_LENGTHS, "How long it is."),
       click.option("--minutes", type=click.Choice(studio.IMMERSIVE_MINUTES),
                    help="Length of an immersive audio (default 5)."),
       click.option("--show", metavar="TYPE", callback=_show_type,
                    help="Kind of immersive show, e.g. investigative or field_tape; \"notebooklm "
                         "suggest --for immersive-audio\" lists ideas with their type."),
       click.option("--voice", "voices", multiple=True, metavar="TEXT",
                    help="Describe a voice of an immersive audio; repeat for each speaker."),
       click.option("--soundscape", help="Describe the background sound of an immersive audio."))
_maker("video", "Make a video overview; a cinematic one costs far more quota.", 3600,
       _choice("--format", studio.VIDEO_FORMATS, "Kind of video (default explainer)."),
       _choice("--style", studio.VIDEO_STYLES, "Look of the pictures (default auto)."),
       click.option("--style-prompt", help="Your own look, with --style custom."),
       _review("producer notes"))
_maker("slide-deck", "Make a slide deck (PDF and PPTX).", 1800,
       _choice("--format", studio.SLIDE_FORMATS, "A detailed deck or one to present."),
       _choice("--length", studio.SLIDE_LENGTHS, "How long it is."),
       _review("slide outline"))
_maker("infographic", "Make an infographic (PNG).", 1200,
       _choice("--orientation", studio.ORIENTATIONS, "Shape (default landscape)."),
       _choice("--detail", studio.DETAILS, "How much it shows (default standard)."),
       _choice("--style", studio.INFOGRAPHIC_STYLES, "Look (default auto)."))
_maker("report", "Make a written report (Markdown); PROMPT adds instructions.", 900,
       click.option("--format", type=click.Choice([*studio.REPORTS, "custom"]),
                    help="Kind of report (default briefing); custom follows only PROMPT."))
_maker("interactive-report", "Make a report to click through on the page.", 1800,
       _choice("--format", studio.INTERACTIVE_REPORTS, "Kind of report (default "
                                                       "learning-overview)."))
_maker("comic", "Make a comic (PDF); the longer it is, the more quota it costs.", 1800,
       _choice("--style", studio.COMIC_STYLES, "Look."),
       _choice("--format", studio.COMIC_FORMATS, "Shape (default landscape)."),
       _choice("--length", studio.COMIC_LENGTHS, "How long it is (default medium)."))
_maker("site", "Make a small web page from the sources (HTML).", 1200)
_maker("quiz", "Make a quiz.", 900, _quantity, _difficulty,
       click.option("--type", "question_types", multiple=True,
                    type=click.Choice(list(studio.QUESTION_TYPES)),
                    help="Allow only this kind of question; repeat for more."), _images)
_maker("flashcards", "Make flashcards.", 900, _quantity, _difficulty, _images)
_maker("mind-map", "Make a mind map.", 600)


# --- products ----------------------------------------------------------------------------------


@notebooklm.group("product")
def product() -> None:
    """The Studio products a notebook has: list, wait for, save, change or delete them."""


@product.command("list")
@notebook_argument
@click.option("--kind", type=click.Choice(studio.KINDS), help="Only this kind.")
@common
def product_list(state: CliState, notebook: str, kind: str | None, json_output: bool) -> None:
    """List a notebook's products (free)."""
    async def work(c: NotebookClient) -> Data:
        nb = await app.notebook_id(c, notebook)
        return listed("products", await studio.list_products(c, nb, kind), notebook=nb)

    emit(run(state, work), json_output=json_output,
         render=table("products", "id", "title", "kind", "status"))


@product.command("get")
@notebook_argument
@product_argument
@common
def product_get(state: CliState, notebook: str, product_ref: str, json_output: bool) -> None:
    """Show a product, its status and the prompt it was made with (free)."""
    async def work(c: NotebookClient) -> Data:
        nb, item = await studio.find_product(c, notebook, product_ref)
        return {"notebook": nb, **item}

    emit(run(state, work), json_output=json_output, render=fields)


@product.command("wait")
@notebook_argument
@product_argument
@click.option("--timeout", type=click.IntRange(1), default=1800, show_default=True,
              help="Seconds to wait.")
@common
def product_wait(state: CliState, notebook: str, product_ref: str, timeout: int,
                 json_output: bool) -> None:
    """Wait until a product is finished (free)."""
    async def work(c: NotebookClient) -> Data:
        nb, item = await studio.find_product(c, notebook, product_ref)
        return {"notebook": nb,
                **await studio.wait_product(c, nb, item["id"], timeout_s=float(timeout))}

    emit(run(state, work), json_output=json_output, render=fields)


@product.command("download")
@notebook_argument
@click.argument("product_ref", metavar="[PRODUCT]", required=False)
@click.option("--all", "everything", is_flag=True, help="Save every finished product.")
@click.option("--kind", type=click.Choice(studio.KINDS), help="With --all: only this kind.")
@click.option("--format", "fmt", type=click.Choice(sorted({f for v in studio.FORMATS.values()
                                                           for f in v})),
              help="pptx for a deck, md for the words of a deck or comic, md or html for a quiz, "
                   "cards or mind map, json for a table.")
@click.option("-o", "--output", type=click.Path(path_type=Path),
              help="A file, or a folder (always a folder with --all).")
@click.option("--overwrite", is_flag=True, help="Replace a file that exists.")
@common
def product_download(state: CliState, notebook: str, product_ref: str | None, everything: bool,
                     kind: str | None, fmt: str | None, output: Path | None, overwrite: bool,
                     json_output: bool) -> None:
    """Save a finished product to disk (free)."""
    if everything == (product_ref is not None):
        raise ValidationError("give a PRODUCT or --all")
    if everything and fmt:
        raise ValidationError("--format goes with one PRODUCT")
    if kind and not everything:
        raise ValidationError("--kind goes with --all")

    async def work(c: NotebookClient) -> Data:
        if product_ref is None:
            return await studio.download_all(c, notebook, kind=kind, folder=output or Path("."),
                                             overwrite=overwrite)
        return await studio.download(c, notebook, product_ref, output=output, fmt=fmt,
                                     overwrite=overwrite)

    emit(run(state, work), json_output=json_output, render=fields)


@product.command("rename")
@notebook_argument
@product_argument
@click.argument("title")
@common
def product_rename(state: CliState, notebook: str, product_ref: str, title: str,
                   json_output: bool) -> None:
    """Change a product's title."""
    emit(run(state, lambda c: studio.rename_product(c, notebook, product_ref, title)),
         json_output=json_output, render=fields)


@product.command("delete")
@notebook_argument
@product_argument
@yes_option
@common
def product_delete(state: CliState, notebook: str, product_ref: str, yes: bool,
                   json_output: bool) -> None:
    """Delete a product. This cannot be undone."""
    async def work(c: NotebookClient) -> Data:
        nb, item = await studio.find_product(c, notebook, product_ref)
        confirm_or_fail(f"Delete the {item['kind']} {item['title']!r}?", yes=yes,
                        json_output=json_output)
        return await studio.delete_product(c, nb, item)

    emit(run(state, work), json_output=json_output, render=fields)


@product.command("retry")
@notebook_argument
@product_argument
@max_quota_option
@_wait(1800)
@common
def product_retry(state: CliState, notebook: str, product_ref: str, max_quota: float | None,
                  wait: bool, timeout: int, json_output: bool) -> None:
    """Make a failed product again (uses quota)."""
    emit(run(state, lambda c: studio.retry_product(c, notebook, product_ref, max_quota=max_quota,
                                                   wait_s=float(timeout) if wait else None)),
         json_output=json_output, render=_render_run)


@product.command("approve")
@notebook_argument
@product_argument
@click.option("--change", metavar="TEXT", help="What to do differently from the draft.")
@max_quota_option
@_wait(1800)
@common
def product_approve(state: CliState, notebook: str, product_ref: str, change: str | None,
                    max_quota: float | None, wait: bool, timeout: int, json_output: bool) -> None:
    """Go on from a draft made with --review (uses quota)."""
    emit(run(state, lambda c: studio.approve_draft(c, notebook, product_ref, change=change,
                                                   max_quota=max_quota,
                                                   wait_s=float(timeout) if wait else None)),
         json_output=json_output, render=_render_run)


def _page_text(name: str, about: str) -> Callable[[F], F]:
    return click.option(name, multiple=True, type=(click.IntRange(0 if name == "--add" else 1),
                                                   str), metavar="PAGE TEXT", help=about)


def _pages(_ctx: click.Context, _param: click.Parameter, value: str | None) -> tuple[int, ...]:
    try:
        return tuple(int(v) for v in value.split(",")) if value else ()
    except ValueError:
        raise click.BadParameter("give page numbers with commas, e.g. 3,1,2") from None


@product.command("revise")
@notebook_argument
@product_argument
@_page_text("--change", "Change this page; repeat for more pages.")
@_page_text("--add", "Add a page after this one (0: at the start); repeat for more.")
@click.option("--delete", "deletes", type=click.IntRange(1), multiple=True, metavar="PAGE",
              help="Leave this page out; repeat for more.")
@click.option("--order", callback=_pages, metavar="PAGES",
              help="The new order of the pages you keep, e.g. 3,1,2.")
@max_quota_option
@_wait(1200)
@common
def product_revise(state: CliState, notebook: str, product_ref: str,
                   change: tuple[tuple[int, str], ...], add: tuple[tuple[int, str], ...],
                   deletes: tuple[int, ...], order: tuple[int, ...], max_quota: float | None,
                   wait: bool, timeout: int, json_output: bool) -> None:
    """Change the pages of a slide deck or comic (uses quota).

    NotebookLM makes a new copy; the old one stays. Pages are counted from 1, as they are now.
    """
    revision = studio.Revision(change, add, deletes, order)
    emit(run(state, lambda c: studio.revise_pages(c, notebook, product_ref, revision,
                                                  max_quota=max_quota,
                                                  wait_s=float(timeout) if wait else None)),
         json_output=json_output, render=_render_run)


@product.command("revise-slide")
@notebook_argument
@product_argument
@click.argument("slide", type=click.IntRange(1))
@click.argument("prompt")
@max_quota_option
@_wait(1200)
@common
def product_revise_slide(state: CliState, notebook: str, product_ref: str, slide: int,
                         prompt: str, max_quota: float | None, wait: bool, timeout: int,
                         json_output: bool) -> None:
    """Change one SLIDE, counted from 1: short for "revise --change SLIDE PROMPT" (uses quota)."""
    revision = studio.Revision(changes=((slide, prompt),))
    emit(run(state, lambda c: studio.revise_pages(c, notebook, product_ref, revision,
                                                  max_quota=max_quota,
                                                  wait_s=float(timeout) if wait else None)),
         json_output=json_output, render=_render_run)


@product.command("copy")
@notebook_argument
@click.argument("target")
@click.argument("product_refs", nargs=-1, required=True, metavar="PRODUCT...")
@common
def product_copy(state: CliState, notebook: str, target: str, product_refs: tuple[str, ...],
                 json_output: bool) -> None:
    """Copy products to the TARGET notebook."""
    emit(run(state, lambda c: studio.copy_products(c, notebook, product_refs, target)),
         json_output=json_output, render=table("copied", "id", "title", "kind"))


@product.command("export")
@notebook_argument
@product_argument
@click.option("--to", type=click.Choice(["docs", "sheets"]),
              help="Default: Sheets for a data table, Docs for a report.")
@click.option("--title", help="The new file's title.")
@common
def product_export(state: CliState, notebook: str, product_ref: str, to: str | None,
                   title: str | None, json_output: bool) -> None:
    """Save a report or data table to your Google Drive."""
    emit(run(state, lambda c: studio.export_product(c, notebook, product_ref, to, title)),
         json_output=json_output, render=fields)


@product.command("choices")
@notebook_argument
@common
def product_choices(state: CliState, notebook: str, json_output: bool) -> None:
    """Show the formats this account can pick and NotebookLM's report ideas (free)."""
    emit(run(state, lambda c: studio.choices(c, notebook)), json_output=json_output,
         render=fields)


# --- research ----------------------------------------------------------------------------------


@notebooklm.group("research")
def research() -> None:
    """Let NotebookLM find new sources on the web or in your Drive."""


def _import_options(command: F) -> F:
    command = click.option("--limit", type=click.IntRange(1), help="Add at most this many."
                           )(command)
    return click.option("--report/--no-report", default=None,
                        help="Also add the report of a deep run (default: yes, but not with "
                             "--url).")(command)


def _render_research(data: Data) -> None:
    if data.get("quote_only"):
        _render_run(data)
        return
    line(f"{data.get('id')}  {data.get('status', '')}  {data.get('query') or ''}")
    if data.get("summary"):
        line(data["summary"])
    for item in data.get("sources", []):
        line(f"- {item['title']}  {item['url'] or '(report)'}")
    if "imported" in data:
        line(f"Added {len(data['imported'])} source(s).")


@research.command("start")
@notebook_argument
@click.argument("query")
@click.option("--deep", is_flag=True,
              help="A longer study with a report (uses quota, needs --max-quota).")
@click.option("--drive", is_flag=True, help="Search your Google Drive, not the web.")
@click.option("--import", "import_all", is_flag=True, help="Add what it finds to the notebook.")
@max_quota_option
@_import_options
@_wait(1800)
@common
def research_start(state: CliState, notebook: str, query: str, deep: bool, drive: bool,
                   import_all: bool, max_quota: float | None, limit: int | None,
                   report: bool | None, wait: bool, timeout: int, json_output: bool) -> None:
    """Look for sources about QUERY."""
    if import_all and not wait:
        raise ValidationError("--import needs --wait")
    if not import_all and (limit is not None or report is not None):
        raise ValidationError("--limit and --report go with --import")

    async def work(c: NotebookClient) -> Data:
        begun = await studio.start_research(c, notebook, query, deep=deep, drive=drive,
                                            max_quota=max_quota)
        if begun.get("quote_only") or not wait:
            return begun
        if not json_output:
            stderr.print(f"Research {begun['id']} started; waiting…", markup=False)
        done = await studio.wait_research(c, begun["notebook"], begun["ids"],
                                          timeout_s=float(timeout))
        if import_all and done["status"] == "completed":
            added = await studio.import_research(c, begun["notebook"], done["id"], urls=(),
                                                 limit=limit, report=report)
            done["imported"] = added["imported"]
        return done

    emit(run(state, work), json_output=json_output, render=_render_research)


@research.command("list")
@notebook_argument
@common
def research_list(state: CliState, notebook: str, json_output: bool) -> None:
    """List a notebook's research runs (free)."""
    data = run(state, lambda c: studio.list_research(c, notebook))
    for item in data["research"]:
        item["found"] = len(item.pop("sources"))
        item.pop("summary")
    emit({**data, "count": len(data["research"])}, json_output=json_output,
         render=table("research", "id", "query", "mode", "status", "found"))


@research.command("get")
@notebook_argument
@click.argument("task", required=False, metavar="[RESEARCH]")
@common
def research_get(state: CliState, notebook: str, task: str | None, json_output: bool) -> None:
    """Show what a research run found, with its report (free; default: the newest)."""
    async def work(c: NotebookClient) -> Data:
        nb, found = await studio.find_research(c, notebook, task)
        return {"notebook": nb, **found}

    def render(data: Data) -> None:
        _render_research(data)
        for item in data["sources"]:
            if item["report"]:
                line(f"\n{item['report']}")

    emit(run(state, work), json_output=json_output, render=render)


@research.command("wait")
@notebook_argument
@click.argument("task", required=False, metavar="[RESEARCH]")
@click.option("--timeout", type=click.IntRange(1), default=1800, show_default=True,
              help="Seconds to wait.")
@common
def research_wait(state: CliState, notebook: str, task: str | None, timeout: int,
                  json_output: bool) -> None:
    """Wait until a research run (default: the newest) is finished (free)."""
    async def work(c: NotebookClient) -> Data:
        nb, found = await studio.find_research(c, notebook, task)
        return await studio.wait_research(c, nb, [found["id"]], timeout_s=float(timeout))

    emit(run(state, work), json_output=json_output, render=_render_research)


@research.command("import")
@notebook_argument
@click.argument("task", required=False, metavar="[RESEARCH]")
@click.option("--url", "urls", multiple=True, help="Add only this link; repeat for more.")
@_import_options
@common
def research_import(state: CliState, notebook: str, task: str | None, urls: tuple[str, ...],
                    limit: int | None, report: bool | None, json_output: bool) -> None:
    """Add what a finished research run found to the notebook."""
    emit(run(state, lambda c: studio.import_research(c, notebook, task, urls=urls, limit=limit,
                                                     report=report)),
         json_output=json_output, render=fields)


@research.command("cancel")
@notebook_argument
@click.argument("task", metavar="RESEARCH")
@yes_option
@common
def research_cancel(state: CliState, notebook: str, task: str, yes: bool,
                    json_output: bool) -> None:
    """Stop a research run."""
    async def work(c: NotebookClient) -> Data:
        nb, found = await studio.find_research(c, notebook, task)
        confirm_or_fail(f"Stop the research {found['query']!r}?", yes=yes,
                        json_output=json_output)
        return await studio.cancel_research(c, nb, found["id"])

    emit(run(state, work), json_output=json_output, render=fields)


@research.command("discover")
@notebook_argument
@click.argument("query", required=False)
@common
def research_discover(state: CliState, notebook: str, query: str | None,
                      json_output: bool) -> None:
    """Suggest web sources at once (no QUERY: something new about the notebook's topic)."""
    emit(run(state, lambda c: studio.discover(c, notebook, query)), json_output=json_output,
         render=_render_research)
