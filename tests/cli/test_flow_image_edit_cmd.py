import json

import pytest
from click.testing import CliRunner

from aistudio.cli.main import cli
from tests.cli.test_flow_cmd import fake

PID = "72df29b1-e119-4741-ad44-ba18bc1ad34a"
DONE = {
    "status": "done",
    "media_id": "m-new",
    "source_media_id": "m-src",
    "path": "edited.png",
    "files": [{"path": "edited.png", "mime_type": "image/png", "bytes": 42, "media_id": "m-new"}],
    "credits_spent": 0,
    "credits_left": 1050,
    "project": PID,
}


@pytest.mark.parametrize(
    "extra_args",
    [
        [],
        ["--list", "--remove", "Cat"],
        ["--list", "--edit", "Cat=hat"],
        ["--list", "--color", "Cat=#10B981"],
        ["--list", "--extract", "Cat"],
        ["--list", "--background-only"],
        ["--extract", "Cat", "--remove", "Bicycle"],
        ["--extract", "Cat", "--edit", "Bicycle=red"],
        ["--extract", "Cat", "--color", "Bicycle=#10B981"],
        ["--remove", "Cat", "--background-only"],
        ["--background-only"],
        ["--edit", "Cat"],
        ["--edit", "=hat"],
        ["--edit", "Cat="],
        ["--color", "Cat=green"],
        ["--color", "Cat=10B981"],
        ["--color", "Cat=#123"],
    ],
)
def test_image_edit_option_validation_and_exclusivity(logged_in_profile, extra_args):
    logged_in_profile()
    res = CliRunner().invoke(cli, ["flow", "image-edit", "m-src", *extra_args, "--json"])
    assert res.exit_code == 1, res.output
    payload = json.loads(res.stdout)
    assert payload["error"] is True
    assert payload["code"] == "VALIDATION_ERROR"


def test_image_edit_refuses_existing_out_without_overwrite(logged_in_profile, tmp_path):
    logged_in_profile()
    target = tmp_path / "taken.png"
    target.write_bytes(b"old")
    res = CliRunner().invoke(
        cli, ["flow", "image-edit", "m-src", "--remove", "Cat", "-o", str(target), "--json"]
    )
    assert res.exit_code == 1, res.output
    assert json.loads(res.stdout)["code"] == "VALIDATION_ERROR"


def test_image_edit_list_json_and_text(logged_in_profile, monkeypatch):
    logged_in_profile()
    calls = []
    listed = {
        "media_id": "m-src",
        "project": PID,
        "segments": ["Cat", "Bicycle"],
        "count": 2,
    }
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_image_edit", fake(listed, calls))

    res_json = CliRunner().invoke(cli, ["flow", "image-edit", "m-src", "--list", "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert json.loads(res_json.stdout) == listed
    assert calls[-1][0] == ("m-src",)
    assert calls[-1][1]["list_segments"] is True

    res_txt = CliRunner().invoke(cli, ["flow", "image-edit", "m-src", "--list"])
    assert res_txt.exit_code == 0, res_txt.output
    assert res_txt.stdout.splitlines() == ["Cat", "Bicycle"]


def test_image_edit_passes_all_options_and_renders_summary(
    logged_in_profile, monkeypatch, tmp_path
):
    logged_in_profile()
    calls = []
    out = tmp_path / "edited.png"
    result = {**DONE, "path": str(out), "warnings": ["segment 'Cat' appears 2 times"]}
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_image_edit", fake(result, calls))

    res = CliRunner().invoke(
        cli,
        [
            "flow",
            "image-edit",
            "m-src",
            "--project",
            PID,
            "--remove",
            "Cat",
            "--remove",
            "White wall",
            "--edit",
            "Bicycle=rusty frame",
            "--color",
            "Potted plant=#10B981",
            "-o",
            str(out),
            "--overwrite",
            "--timeout",
            "300",
            "--max-credits",
            "5",
            "--visible",
        ],
    )
    assert res.exit_code == 0, res.output
    assert calls[0] == (
        ("m-src",),
        {
            "project": PID,
            "list_segments": False,
            "removes": ["Cat", "White wall"],
            "edits": ["Bicycle=rusty frame"],
            "colors": ["Potted plant=#10B981"],
            "extract": None,
            "background_only": False,
            "out": out,
            "overwrite": True,
            "timeout_s": 300.0,
            "max_credits": 5,
            "visible": True,
        },
    )
    assert str(out) in res.stdout
    assert "m-new" in res.stdout and PID in res.stdout
    assert "Spent 0 credits; 1050 left" in res.stdout
    assert "Warning: segment 'Cat' appears 2 times" in res.stderr


def test_image_edit_extract_background_only(logged_in_profile, monkeypatch):
    logged_in_profile()
    calls = []
    monkeypatch.setattr("aistudio.cli.flow_cmd.flow_image_edit", fake(DONE, calls))
    res = CliRunner().invoke(
        cli,
        ["flow", "image-edit", "m-src", "--extract", "Cat", "--background-only", "--json"],
    )
    assert res.exit_code == 0, res.output
    assert calls[0][1]["extract"] == "Cat"
    assert calls[0][1]["background_only"] is True
    assert calls[0][1]["max_credits"] is None
