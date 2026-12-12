import json

import pytest
from click.testing import CliRunner

from aistudio.cli.main import cli

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"


def fake(result, calls):
    async def run(profile, *args, **kwargs):
        calls.append((args, kwargs))
        return result

    return run


@pytest.mark.parametrize("name", ["layers", "sticker", "svg"])
def test_help_names_the_tool_and_has_no_budget_option(name):
    res = CliRunner().invoke(cli, ["flow", name, "--help"])
    assert res.exit_code == 0, res.output
    assert "measured" in res.output and "--allow-remix" in res.output
    assert "--max-credits" not in res.output


@pytest.mark.parametrize("argv", [
    ["flow", "layers", "cat.png"],
    ["flow", "sticker", "a cat"],
    ["flow", "svg", "a poster"],
])
def test_out_is_required(logged_in_profile, argv):
    logged_in_profile()
    res = CliRunner().invoke(cli, argv)
    assert res.exit_code == 2
    assert "-o" in res.output


def test_a_bad_style_is_refused(logged_in_profile, tmp_path):
    logged_in_profile()
    res = CliRunner().invoke(cli, ["flow", "sticker", "a cat", "-o", str(tmp_path / "s.png"),
                                   "--style", "glitter"])
    assert res.exit_code == 2
    assert "die-cut" in res.output


def test_layers_passes_its_options(logged_in_profile, monkeypatch, tmp_path):
    logged_in_profile()
    calls = []
    result = {"tool_id": "ee11", "project": PID, "source": "cat.png", "credits_before": 100,
              "credits_after": 100, "credits_spent": 0,
              "layers": [{"name": "Background", "index": 0, "width": 8, "height": 6,
                          "mime": "image/png", "path": str(tmp_path / "00-Background.png")}]}
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_layers", fake(result, calls))
    res = CliRunner().invoke(cli, ["flow", "layers", "cat.png", "-o", str(tmp_path), "--force",
                                   "--project", PID, "--timeout", "120", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout) == result
    assert calls == [(("cat.png", tmp_path), {"project": PID, "allow_remix": False, "force": True,
                                              "visible": False, "timeout_s": 120.0})]
    res = CliRunner().invoke(cli, ["flow", "layers", "cat.png", "-o", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "Background" in res.stdout and "8x6" in res.stdout


def test_sticker_passes_the_style(logged_in_profile, monkeypatch, tmp_path):
    logged_in_profile()
    calls = []
    out = tmp_path / "s.png"
    result = {"path": str(out), "media_id": "m1", "width": 1024, "height": 1024,
              "credits_before": 100, "credits_after": 100, "credits_spent": 0,
              "remix_created": True}
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_sticker", fake(result, calls))
    res = CliRunner().invoke(cli, ["flow", "sticker", "a cat", "-o", str(out), "--style",
                                   "die-cut", "--allow-remix"])
    assert res.exit_code == 0, res.output
    assert calls == [(("a cat", out), {"style": "die-cut", "project": None, "allow_remix": True,
                                       "force": False, "visible": False, "timeout_s": 240.0})]
    assert "1024x1024" in res.stdout and "remix" in res.output


def test_svg_prints_the_scene_and_gallery(logged_in_profile, monkeypatch, tmp_path):
    logged_in_profile()
    result = {"svg": {"path": str(tmp_path / "scene.svg"), "bytes": 5000, "images": 3,
                      "texts": 2},
              "saved": [{"media_id": "m1", "path": str(tmp_path / "a.png")}],
              "credits_before": None, "credits_after": None, "credits_spent": None}
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_svg", fake(result, []))
    res = CliRunner().invoke(cli, ["flow", "svg", "a poster", "-o", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "3 images" in res.stdout and "m1" in res.stdout


def test_an_existing_sticker_is_kept_without_force(logged_in_profile, tmp_path):
    logged_in_profile()
    out = tmp_path / "s.png"
    out.write_bytes(b"old")
    res = CliRunner().invoke(cli, ["flow", "sticker", "a cat", "-o", str(out), "--json"])
    assert res.exit_code == 1, res.output
    assert json.loads(res.stdout)["code"] == "VALIDATION_ERROR"
    assert out.read_bytes() == b"old"


def test_a_full_layers_folder_is_refused_without_force(logged_in_profile, tmp_path):
    logged_in_profile()
    image = tmp_path / "cat.png"
    image.write_bytes(b"x")
    full = tmp_path / "out"
    full.mkdir()
    (full / "old.png").write_bytes(b"old")
    res = CliRunner().invoke(cli, ["flow", "layers", str(image), "-o", str(full), "--json"])
    assert res.exit_code == 1, res.output
    assert "not empty" in res.stdout
