import json

from click.testing import CliRunner

from aistudio.cli.main import cli

SUMMARY = {
    "accounts": [
        {
            "name": "personal",
            "profile": True,
            "current": False,
            "flow_credits": None,
            "flow_error": "session expired",
            "colab_units": 256.03,
            "colab_rate_per_hour": 9.59,
            "colab_active": 1,
            "colab_error": None,
        },
        {
            "name": "work",
            "profile": True,
            "current": True,
            "flow_credits": 642,
            "flow_error": None,
            "colab_units": 5.55,
            "colab_rate_per_hour": 0.0,
            "colab_active": 0,
            "colab_error": None,
        },
        {
            "name": "zeroaccount",
            "profile": True,
            "current": False,
            "flow_credits": 0,
            "flow_error": None,
            "colab_units": None,
            "colab_rate_per_hour": None,
            "colab_active": None,
            "colab_error": "not signed in",
        },
    ],
    "totals": {
        "flow_credits": 642,
        "colab_units": 261.58,
        "colab_rate_per_hour": 9.59,
        "colab_active": 1,
    },
}


def _fake_summary(calls: list[tuple[str, dict[str, object]]]):
    async def run(current: str, **kwargs: object):
        calls.append((current, kwargs))
        return SUMMARY

    return run


def test_usage_json_passes_options(monkeypatch):
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("aistudio.cli.usage_cmd.usage_summary", _fake_summary(calls))
    res = CliRunner().invoke(cli, ["-p", "work", "usage", "--visible", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout) == SUMMARY
    assert calls == [("work", {"flow": True, "colab": True, "visible": True})]


def test_usage_text_renders_aligned_rows_and_total(monkeypatch):
    monkeypatch.setattr("aistudio.cli.usage_cmd.usage_summary", _fake_summary([]))
    res = CliRunner().invoke(cli, ["-p", "work", "usage"])
    assert res.exit_code == 0, res.output
    lines = res.stdout.rstrip().splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("  personal")
    assert "Flow error: session expired" in lines[0]
    assert "Colab 256.03 units (9.59/hr, 1 running)" in lines[0]
    assert lines[1].startswith("* work")
    assert "Flow 642 credits" in lines[1]
    assert "Colab 5.55 units (0.00/hr, 0 running)" in lines[1]
    assert lines[2].startswith("  zeroaccount")
    assert "Flow 0 credits" in lines[2]
    assert "Colab not signed in" in lines[2]
    assert lines[3].startswith("  Total")
    assert "Flow 642 credits" in lines[3]
    assert "Colab 261.58 units (9.59/hr, 1 running)" in lines[3]
    # Name column is aligned: "Flow" starts at the same column on every line.
    assert len({line.index("Flow") for line in lines}) == 1


def test_no_flow_and_no_colab_is_validation_error():
    res = CliRunner().invoke(cli, ["usage", "--no-flow", "--no-colab", "--json"])
    assert res.exit_code == 1
    assert json.loads(res.stdout)["code"] == "VALIDATION_ERROR"


def test_backend_http_allowed_only_with_no_flow(monkeypatch):
    calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("aistudio.cli.usage_cmd.usage_summary", _fake_summary(calls))

    bad = CliRunner().invoke(cli, ["--backend", "http", "usage", "--json"])
    assert bad.exit_code == 1
    assert json.loads(bad.stdout)["code"] == "VALIDATION_ERROR"
    assert calls == []

    ok = CliRunner().invoke(cli, ["--backend", "http", "usage", "--no-flow", "--json"])
    assert ok.exit_code == 0, ok.output
    assert calls == [("default", {"flow": False, "colab": True, "visible": False})]
