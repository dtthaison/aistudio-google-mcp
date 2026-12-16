"""CLI tests for ``aistudio gemini`` (chat, models, chats, get)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from click.testing import CliRunner

from aistudio.cli.main import cli
from aistudio.exceptions import WaitTimeoutError
from aistudio.paths import Profile

CHAT_RESULT = {
    "chat_id": "c_cc31a325c61f6967",
    "url": "https://gemini.google.com/app/cc31a325c61f6967",
    "model": "4 Hydrogen",
    "prompt": "Hello Gemini",
    "text": "Hello back!",
    "warnings": [],
}

MODELS_RESULT = {
    "models": [
        {
            "id": "8c46e95b1a07cecc",
            "name": "Auto",
            "description": "Adapts to your needs",
            "label": "Auto",
        },
        {
            "id": "205e9c61b2f311aa",
            "name": "4 Hydrogen",
            "description": "4 Hydrogen",
            "label": "Everyday help",
        },
    ],
    "count": 2,
}

CHATS_RESULT = {
    "chats": [
        {
            "id": "c_cc31a325c61f6967",
            "title": "Ping Pong Test",
            "updated": 1797304017,
            "url": "https://gemini.google.com/app/cc31a325c61f6967",
        }
    ],
    "count": 1,
}

GET_RESULT = {
    "id": "c_cc31a325c61f6967",
    "url": "https://gemini.google.com/app/cc31a325c61f6967",
    "turns": [
        {
            "prompt": "Ping",
            "text": "Pong",
            "model": "gemini-4-hydrogen",
            "created": 1797304017,
        }
    ],
}


def test_gemini_chat_json_and_prompt_file_wiring(monkeypatch, tmp_path: Path):
    calls: list[tuple[str, str, dict[str, Any]]] = []

    async def fake_chat(profile: Profile, prompt: str, **kwargs: Any) -> dict[str, Any]:
        calls.append((profile.name, prompt, kwargs))
        return {**CHAT_RESULT, "prompt": prompt}

    monkeypatch.setattr("aistudio.cli.gemini_cmd.gemini_chat", fake_chat)
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("From file prompt", encoding="utf-8")

    res = CliRunner().invoke(
        cli,
        [
            "-p",
            "work",
            "gemini",
            "chat",
            "--prompt-file",
            str(prompt_file),
            "--model",
            "hydrogen",
            "--chat",
            "cc31a325c61f6967",
            "--timeout",
            "120",
            "--visible",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["chat_id"] == "c_cc31a325c61f6967"
    assert data["prompt"] == "From file prompt"
    assert len(calls) == 1
    profile_name, sent_prompt, kwargs = calls[0]
    assert profile_name == "work"
    assert sent_prompt == "From file prompt"
    assert kwargs["model"] == "hydrogen"
    assert kwargs["chat"] == "cc31a325c61f6967"
    assert kwargs["timeout_s"] == 120.0
    assert kwargs["visible"] is True
    assert kwargs["on_start"] is None


def test_gemini_chat_human_output_and_no_spend_log(monkeypatch, aistudio_home: Path):
    async def fake_chat(profile: Profile, prompt: str, **kwargs: Any) -> dict[str, Any]:
        return {**CHAT_RESULT, "warnings": ["first-run notice shown"]}

    monkeypatch.setattr("aistudio.cli.gemini_cmd.gemini_chat", fake_chat)
    res = CliRunner().invoke(cli, ["gemini", "chat", "Hello Gemini"])
    assert res.exit_code == 0, res.output
    assert "Hello back!" in res.stdout
    assert "c_cc31a325c61f6967" in res.stdout
    assert "4 Hydrogen" in res.stdout
    assert not list(aistudio_home.rglob("spend.jsonl"))


def test_gemini_chat_requires_exactly_one_of_prompt_or_prompt_file(tmp_path: Path):
    prompt_file = tmp_path / "p.txt"
    prompt_file.write_text("hi", encoding="utf-8")

    neither = CliRunner().invoke(cli, ["gemini", "chat", "--json"])
    assert neither.exit_code == 1
    assert json.loads(neither.stdout)["code"] == "VALIDATION_ERROR"

    both = CliRunner().invoke(
        cli,
        ["gemini", "chat", "inline", "--prompt-file", str(prompt_file), "--json"],
    )
    assert both.exit_code == 1
    assert json.loads(both.stdout)["code"] == "VALIDATION_ERROR"


def test_gemini_chat_timeout_exits_2_and_http_backend_refused(monkeypatch):
    bad_backend = CliRunner().invoke(cli, ["--backend", "http", "gemini", "models", "--json"])
    assert bad_backend.exit_code == 1
    assert json.loads(bad_backend.stdout)["code"] == "VALIDATION_ERROR"

    async def slow_chat(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WaitTimeoutError(
            "Gemini did not finish answering within 5s",
            hint=(
                "check the conversation in Gemini: "
                "https://gemini.google.com/app/cc31a325c61f6967"
            ),
        )

    monkeypatch.setattr("aistudio.cli.gemini_cmd.gemini_chat", slow_chat)
    timed_out = CliRunner().invoke(cli, ["gemini", "chat", "hi", "--json"])
    assert timed_out.exit_code == 2
    err = json.loads(timed_out.stdout)
    assert err["code"] == "TIMEOUT"
    assert "https://gemini.google.com/app/cc31a325c61f6967" in err["hint"]


def test_gemini_models_chats_and_get_cli(monkeypatch):
    seen: list[tuple[str, Any]] = []

    async def fake_models(profile: Profile, *, visible: bool = False) -> dict[str, Any]:
        seen.append(("models", profile.name, visible))
        return MODELS_RESULT

    async def fake_chats(
        profile: Profile, *, search: str | None = None, visible: bool = False
    ) -> dict[str, Any]:
        seen.append(("chats", profile.name, search, visible))
        return CHATS_RESULT

    async def fake_get(
        profile: Profile, chat_id: str, *, visible: bool = False
    ) -> dict[str, Any]:
        seen.append(("get", profile.name, chat_id, visible))
        return GET_RESULT

    monkeypatch.setattr("aistudio.cli.gemini_cmd.gemini_models", fake_models)
    monkeypatch.setattr("aistudio.cli.gemini_cmd.gemini_chats", fake_chats)
    monkeypatch.setattr("aistudio.cli.gemini_cmd.gemini_get", fake_get)

    runner = CliRunner()

    m_json = runner.invoke(cli, ["-p", "acct", "gemini", "models", "--json"])
    assert m_json.exit_code == 0, m_json.output
    assert json.loads(m_json.stdout) == MODELS_RESULT

    m_human = runner.invoke(cli, ["gemini", "models"])
    assert m_human.exit_code == 0, m_human.output
    assert "4 Hydrogen" in m_human.stdout

    c_json = runner.invoke(cli, ["gemini", "chats", "--search", "ping", "--json"])
    assert c_json.exit_code == 0, c_json.output
    assert json.loads(c_json.stdout) == CHATS_RESULT

    c_human = runner.invoke(cli, ["gemini", "chats"])
    assert c_human.exit_code == 0, c_human.output
    assert "Ping Pong Test" in c_human.stdout

    g_json = runner.invoke(cli, ["gemini", "get", "c_cc31a325c61f6967", "--json"])
    assert g_json.exit_code == 0, g_json.output
    assert json.loads(g_json.stdout) == GET_RESULT

    g_human = runner.invoke(cli, ["gemini", "get", "c_cc31a325c61f6967"])
    assert g_human.exit_code == 0, g_human.output
    assert "Ping" in g_human.stdout and "Pong" in g_human.stdout

    assert ("models", "acct", False) in seen
    assert ("chats", "default", "ping", False) in seen
    assert ("get", "default", "c_cc31a325c61f6967", False) in seen


def test_skill_frontmatter_description_mentions_gemini_and_fits_limit():
    skill = Path(__file__).resolve().parents[2] / "integrations/claude-code/aistudio/SKILL.md"
    raw = skill.read_text(encoding="utf-8")
    _, frontmatter_text, _ = raw.split("---", 2)
    meta = yaml.safe_load(frontmatter_text)
    description = meta["description"]
    assert isinstance(description, str)
    assert len(description) < 1024
    assert "chatting with the Gemini app (gemini.google.com)" in description
    assert "API key" not in description
