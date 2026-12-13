import json
from functools import partial

import pytest
from click.testing import CliRunner

from aistudio._app import spend
from aistudio._app.flow_layer_tools import flow_layers, flow_sticker, flow_svg
from aistudio.cli.main import cli
from tests.unit.test_app_flow_layer_tools import (
    LAYERS,
    gallery_harness,
    gallery_image,
    harness,
    png,
)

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
    profile = logged_in_profile()
    out = tmp_path / "s.png"
    kw, made = gallery_harness([[], [gallery_image("m1")]], credits=(100, 96))
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_sticker", partial(flow_sticker, **kw))
    res = CliRunner().invoke(cli, ["flow", "sticker", "a cat", "-o", str(out), "--style",
                                   "die-cut", "--allow-remix", "--project", PID])
    assert res.exit_code == 0, res.output
    assert ("act", 3, None) in made["session"].calls
    assert "1024x1024" in res.stdout and "remix" in res.output
    (entry,) = spend.read_entries(profile)
    assert entry["command"] == "flow sticker" and entry["credits_spent"] == 4


def test_svg_prints_the_scene_and_gallery(logged_in_profile, monkeypatch, tmp_path):
    profile = logged_in_profile()
    kw, _ = gallery_harness([[], [gallery_image("m1")]], svg=True, layered=True)
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_svg", partial(flow_svg, **kw))
    res = CliRunner().invoke(cli, ["flow", "svg", "a poster", "-o", str(tmp_path / "scene"),
                                   "--allow-remix", "--project", PID])
    assert res.exit_code == 0, res.output
    assert "3 images" in res.stdout and "m1" in res.stdout and "remix" in res.output
    (entry,) = spend.read_entries(profile)
    assert entry["command"] == "flow svg" and entry["credits_spent"] == 0


@pytest.mark.parametrize("timeout", [False, True])
def test_layers_records_measured_spend_even_on_failure(logged_in_profile, monkeypatch, tmp_path,
                                                       timeout):
    logged_in_profile()
    image = tmp_path / "cat.png"
    image.write_bytes(png(8, 8))
    states = [{"ids": [], "layers": []}] * 40 if timeout else [{"ids": []}, {"layers": LAYERS}]
    kw, _ = harness(credits=(100, 96), states=states)
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_layers", partial(flow_layers, **kw))
    run = CliRunner().invoke(cli, ["flow", "layers", str(image), "-o", str(tmp_path / "out"),
                                   "--project", PID, "--timeout", "30", "--json"])
    assert run.exit_code == int(timeout), run.output
    result = json.loads(run.stdout)
    if timeout:
        assert "credits fell by 4" in result["hint"] and "--timeout" in result["hint"]
    else:
        assert result["credits_spent"] == 4
    report = CliRunner().invoke(cli, ["spend", "--json"])
    assert report.exit_code == 0, report.output
    (entry,) = json.loads(report.stdout)["entries"]
    assert entry["command"] == "flow layers" and entry["credits_spent"] == 4
    assert entry["status"] == ("failed" if timeout else "done")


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
