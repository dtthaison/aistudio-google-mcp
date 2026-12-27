import json

import click
import pytest
from click.testing import CliRunner

from aistudio._app import notebooklm as app
from aistudio._app import notebooklm_studio as studio
from aistudio.cli.main import cli

NB = "11111111-1111-4111-8111-111111111111"


class NoClient:
    def __init__(self, session):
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
    risky = [p for p in ALL if p[-1] in ("delete", "clean", "clear-chat", "cancel", "public",
                                         "remove") or p == ("share", "add")]
    assert len(risky) == 12
    for path in risky:
        assert any("--yes" in p.opts for p in ALL[path].params), path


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
    fake(monkeypatch, studio, "start_research", {
        "notebook": NB, "quote_only": True, "kind": "deep-research",
        "quota": {"action": "deep-research", "estimated_percent": 2.26, "used_percent": {}}})
    waited = fake(monkeypatch, studio, "wait_research", {})
    result = invoke("research", "start", NB, "bees", "--deep", "--import")
    assert "about 2.26%" in result.stdout and waited == []


def test_download_needs_a_product_or_all(invoke):
    for argv in ((), ("x", "--all"), ("--all", "--format", "md"), ("x", "--kind", "quiz")):
        result = invoke("product", "download", NB, *argv, "--json")
        assert json.loads(result.stdout)["code"] == "VALIDATION_ERROR", argv
