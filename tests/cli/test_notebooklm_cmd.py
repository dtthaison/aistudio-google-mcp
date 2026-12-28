import json
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from aistudio._app import notebooklm as app
from aistudio._app import notebooklm_studio as studio
from aistudio.cli.main import cli

NB = "11111111-1111-4111-8111-111111111111"


class NoClient:
    def __init__(self, session, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


@pytest.fixture
def invoke(logged_in_profile, monkeypatch):
    logged_in_profile()
    monkeypatch.setattr("aistudio.cli.notebooklm_cmd.NotebookClient", NoClient)
    return lambda *argv: CliRunner().invoke(cli, ["notebooklm", *argv])


def fake(monkeypatch, module, name, result):
    calls = []

    async def run(client, *args, **kwargs):
        calls.append((args, kwargs))
        return result

    monkeypatch.setattr(module, name, run)
    return calls


def walk(command, path=()):
    if isinstance(command, click.Group):
        for name, sub in command.commands.items():
            yield from walk(sub, (*path, name))
    else:
        yield path, command


ALL = dict(walk(cli.commands["notebooklm"]))


def test_every_command_has_help_and_json(invoke):
    assert len(ALL) >= 60
    for path, command in ALL.items():
        assert command.help, path
        assert any("--json" in p.opts for p in command.params), path
        assert invoke(*path, "--help").exit_code == 0, path


def test_every_delete_asks_first(invoke, monkeypatch):
    fake(monkeypatch, app, "get_notebook", {"id": NB, "title": "Plan", "sources_count": 2})
    deleted = fake(monkeypatch, app, "delete_notebook", {"id": NB, "deleted": True})
    result = invoke("delete", NB, "--json")
    assert result.exit_code == 1 and "confirmation required" in result.stdout
    assert deleted == []
    assert invoke("delete", NB, "-y", "--json").exit_code == 0
    assert len(deleted) == 1


RISKY = {
    ("delete",): (), ("clear-chat",): (), ("source", "delete"): ("Page",), ("source", "clean"): (),
    ("note", "delete"): ("Page",), ("label", "delete"): ("Page",),
    ("label", "generate"): ("--all",), ("collection", "delete"): None,
    ("share", "public"): ("--on",), ("share", "add"): ("a@example.com",),
    ("share", "remove"): ("a@example.com",), ("product", "delete"): ("Page",),
    ("research", "cancel"): ("Page",),
}


def test_the_list_of_risky_commands_is_complete():
    assert {p for p, c in ALL.items() if any("--yes" in o.opts for o in c.params)} == set(RISKY)
    assert {p for p in ALL if p[-1] in ("delete", "clean", "clear-chat", "cancel", "remove")} \
        <= set(RISKY)


@pytest.mark.parametrize("path", RISKY)
def test_a_risky_command_changes_nothing_without_yes(invoke, monkeypatch, path):
    item = {"id": NB, "title": "Page", "name": "Page", "query": "Page", "sources_count": 1,
            "status": "error", "url": None, "drive_id": None, "created_at": None, "kind": "report"}
    for module, name, result in (
            (app, "get_notebook", item), (app, "notebook_id", NB), (app, "list_sources", [item]),
            (app, "find_note", (NB, item)), (app, "list_labels", [item]),
            (app, "list_collections", [item]), (studio, "find_product", (NB, item)),
            (studio, "find_research", (NB, item))):
        fake(monkeypatch, module, name, result)
    changed = [fake(monkeypatch, module, name, {}) for module, name in (
        (app, "delete_notebook"), (app, "delete_chat"), (app, "delete_sources"),
        (app, "delete_note"), (app, "delete_label"), (app, "delete_collection"),
        (app, "generate_labels"), (app, "set_public"), (app, "share_with"),
        (studio, "delete_product"), (studio, "cancel_research"))]
    args = RISKY[path]
    argv = [*path, *(("Page",) if args is None else (NB, *args)), "--json"]
    result = invoke(*argv)
    assert "confirmation required" in result.stdout, result.output
    assert not any(changed)
    invoke(*argv, "-y")
    assert sum(len(c) for c in changed) == 1


def test_list_filters_and_prints_json(invoke, monkeypatch):
    items = [{"id": NB, "title": t, "sources_count": 1, "role": "owner", "created_at": None}
             for t in ("Whale [notes]", "Other")]
    fake(monkeypatch, app, "list_notebooks", items)
    data = json.loads(invoke("list", "--search", "whale", "--json").stdout)
    assert data["count"] == 1 and data["notebooks"][0]["title"] == "Whale [notes]"
    assert "[notes]" in invoke("list").stdout


def test_make_passes_options_and_no_budget_by_default(invoke, monkeypatch, tmp_path):
    quote = {"notebook": NB, "quote_only": True, "kind": "video",
             "quota": {"action": "video", "estimated_percent": 9.39, "used_percent": {}}}
    calls = fake(monkeypatch, studio, "generate", quote)
    result = invoke("make", "video", NB, "on bees", "--style", "anime", "--language", "vi")
    assert result.exit_code == 0 and "Nothing was started" in result.stdout
    (_, product), kwargs = calls[0]
    assert product == studio.Product("video", "on bees", "vi", {"style": "anime"})
    assert kwargs["max_quota"] is None
    invoke("make", "quiz", NB, "--type", "short-answer", "--no-images", "--max-quota", "1.5",
           "--no-wait")
    (_, product), kwargs = calls[1]
    assert product.options == {"question_types": ("short-answer",), "images": False}
    assert (kwargs["max_quota"], kwargs["wait_s"]) == (1.5, None)
    for argv in (("--no-wait", "-o", str(tmp_path)), ("--save-as", "pptx")):
        result = invoke("make", "slide-deck", NB, *argv, "--json")
        assert json.loads(result.stdout)["code"] == "VALIDATION_ERROR"
    assert len(calls) == 2


def test_source_add_takes_one_kind_at_a_time(invoke, monkeypatch):
    calls = fake(monkeypatch, app, "add_url", {"id": "s", "title": "A", "type": "web_page",
                                               "status": "processing"})
    for argv in ((), ("https://a.test", "--text", "x"), ("--text", "x"), ("no-such-file.pdf",),
                 ("https://a.test", "https://b.test", "--title", "T"),
                 ("https://a.test", "--drive-type", "doc")):
        result = invoke("source", "add", NB, *argv, "--json")
        assert json.loads(result.stdout)["code"] == "VALIDATION_ERROR", argv
    assert calls == []
    result = invoke("source", "add", NB, "https://a.test", "--no-wait", "--json")
    assert json.loads(result.stdout)["count"] == 1


def test_source_add_says_what_was_added_before_an_error(invoke, monkeypatch):
    fake(monkeypatch, app, "add_url", {"id": "s1", "title": "A", "status": "ready"})
    monkeypatch.setattr(app, "add_file", None)
    result = invoke("source", "add", NB, "https://a.test", __file__, "--json")
    assert result.exit_code != 0 and "Already added: s1" in result.stderr


def test_ask_prints_the_answer_and_its_sources(invoke, monkeypatch):
    calls = fake(monkeypatch, app, "ask", {
        "answer": "41 m [1]", "references": [{"number": 1, "source_id": "s", "text": "a  b"}],
        "warnings": ["cut short"]})
    result = invoke("ask", NB, "How tall?", "--fresh", "-s", "Page")
    assert "41 m [1]" in result.stdout and "[1] s: a b" in result.stdout
    assert "cut short" in result.stderr
    assert calls[0][1] == {"sources": ("Page",), "follow_up": False, "save_as_note": None}


def test_deep_research_without_a_budget_only_quotes(invoke, monkeypatch):
    started = fake(monkeypatch, studio, "start_research", {
        "notebook": NB, "quote_only": True, "kind": "deep-research",
        "quota": {"action": "deep-research", "estimated_percent": 2.26, "used_percent": {}}})
    waited = fake(monkeypatch, studio, "wait_research", {})
    result = invoke("research", "start", NB, "bees", "--deep", "--import")
    assert "about 2.26%" in result.stdout and waited == []
    assert started[0][1] == {"deep": True, "drive": False, "max_quota": None}
    result = invoke("research", "start", NB, "bees", "--limit", "2", "--json")
    assert json.loads(result.stdout)["code"] == "VALIDATION_ERROR" and len(started) == 1


def test_source_text_does_not_replace_a_file(invoke, monkeypatch, tmp_path):
    fake(monkeypatch, app, "source_text", {"id": "s", "text": "new"})
    out = tmp_path / "a.txt"
    out.write_text("old")
    result = invoke("source", "text", NB, "Page", "-o", str(out), "--json")
    assert "already exists" in result.stdout and out.read_text() == "old"
    assert invoke("source", "text", NB, "Page", "-o", str(out), "--overwrite").exit_code == 0
    assert out.read_text() == "new"


def test_download_needs_a_product_or_all(invoke):
    for argv in ((), ("x", "--all"), ("--all", "--format", "md"), ("x", "--kind", "quiz")):
        result = invoke("product", "download", NB, *argv, "--json")
        assert json.loads(result.stdout)["code"] == "VALIDATION_ERROR", argv


def test_the_newer_options_reach_the_use_cases(invoke, monkeypatch):
    made = fake(monkeypatch, studio, "generate", {"id": "a1", "status": "pending"})
    assert invoke("make", "audio", "Bees", "hi", "--format", "immersive", "--show", "field_tape",
                  "--voice", "low", "--voice", "high", "--soundscape", "rain",
                  "--json").exit_code == 0
    assert made[0][0][1].options == {"format": "immersive", "show": "field_tape",
                                     "voices": ("low", "high"), "soundscape": "rain"}
    assert invoke("make", "slide-deck", "Bees", "--review", "--json").exit_code == 0
    assert made[1][1]["review"] is True and made[0][1]["review"] is False
    assert invoke("make", "slide-deck", "Bees", "--review", "-o", "x.pdf").exit_code == 1
    assert invoke("make", "audio", "Bees", "--show", "Two Words").exit_code == 2

    approved = fake(monkeypatch, studio, "approve_draft", {"id": "a1"})
    assert invoke("product", "approve", "Bees", "a1", "--change", "x", "--no-wait",
                  "--json").exit_code == 0
    assert approved[0][1] == {"change": "x", "max_quota": None, "wait_s": None}

    revised = fake(monkeypatch, studio, "revise_pages", {"id": "a2"})
    assert invoke("product", "revise", "Bees", "a1", "--change", "2", "big", "--add", "0", "new",
                  "--delete", "3", "--order", "2,1", "--max-quota", "2", "--json").exit_code == 0
    assert revised[0][0][2] == studio.Revision(((2, "big"),), ((0, "new"),), (3,), (2, 1))
    assert invoke("product", "revise", "Bees", "a1", "--order", "a,b").exit_code == 2
    assert invoke("product", "revise-slide", "Bees", "a1", "2", "big", "--json").exit_code == 0
    assert revised[1][0][2] == studio.Revision(((2, "big"),))

    ideas = fake(monkeypatch, app, "suggest_for", {"id": NB, "ideas": []})
    assert invoke("suggest", "Bees", "--for", "quiz", "--language", "vi", "--json").exit_code == 0
    assert ideas[0][0][1] == "quiz" and ideas[0][1]["language"] == "vi"
    assert invoke("suggest", "Bees", "--language", "vi").exit_code == 1


def test_the_skill_names_every_make_option_and_choice():
    """An agent only uses what the skill tells it about."""
    skill = Path(__file__).parents[2] / "integrations/claude-code/aistudio/SKILL.md"
    text = skill.read_text(encoding="utf-8")
    notes = text[text.index("- **NotebookLM (`aistudio notebooklm`).**"):]
    for path, command in ALL.items():
        if path[0] != "make":
            continue
        assert path[1] in notes, path
        for option in (p for p in command.params if isinstance(p, click.Option)):
            if option.name in ("output", "save_as", "wait", "timeout", "json_output", "text_file"):
                continue
            names = [n for n in option.opts if n.startswith("--")]
            assert any(n in text for n in names) or "-s" in option.opts, (path, names)
            if isinstance(option.type, click.Choice):
                missing = [c for c in option.type.choices if str(c) not in notes]
                assert not missing, (path, names, missing)
