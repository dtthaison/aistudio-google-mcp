"""Pure wire parsers, chat-id normalisation and model matching for gemini.google.com."""

from __future__ import annotations

import json
from typing import Any

import pytest

from aistudio._gemini.wire import (
    RPC_CHATS,
    RPC_MODELS,
    RPC_TURNS,
    GeminiChat,
    GeminiModel,
    GeminiTurn,
    chat_id_from_url,
    chat_url,
    decode_chats,
    decode_models,
    decode_turns,
    match_model,
    normalize_chat_id,
    parse_chats,
    parse_current_model,
    parse_models,
    parse_picker_option,
    parse_turns,
    unwrap_rpc,
)
from aistudio.exceptions import AuthError, SchemaDriftError, ServerError, ValidationError


def batch_reply(rpcid: str, inner: Any) -> str:
    inner_str = json.dumps(inner, separators=(",", ":"))
    frame = json.dumps(
        [["wrb.fr", rpcid, inner_str, None, None, None, "generic"], ["di", 18]],
        separators=(",", ":"),
    )
    return f")]}}'\n\n{len(frame)}\n{frame}\n"


def model_entry(
    model_id: str,
    raw_name: str,
    description: str,
    label: str,
    display_name: str | None,
) -> list[Any]:
    row: list[Any] = [None] * 20
    row[0] = model_id
    row[1] = raw_name
    row[2] = description
    row[11] = label
    row[12] = description  # live: the Auto entry says "Adapts to your needs" here
    row[19] = display_name
    return row


def models_payload() -> list[Any]:
    outer: list[Any] = [None] * 16
    outer[15] = [
        model_entry("8c46e95b1a07cecc", "Auto", "Adapts to your needs", "Auto", "Auto"),
        model_entry(
            "205e9c61b2f311aa", "4 Hydrogen", "4 Hydrogen", "Everyday help", "4 Hydrogen"
        ),
        model_entry("9f31d0a81c44bb02", "Neon", "4 Neon", "Deeper analysis", "4 Neon"),
        model_entry("7a11c0de22334455", "Fallback Name", "Desc", "Experimental", None),
    ]
    return outer


def chats_payload() -> list[Any]:
    return [
        None,
        None,
        [
            ["c_1111222233334444", "Older Chat", None, None, None, [1797300000, 0]],
            ["c_cc31a325c61f6967", "Ping Pong Test", None, None, None, [1797304017, 426379000]],
        ],
    ]


def turn_entry(
    chat_id: str,
    resp_id: str,
    rc_id: str,
    prompt: str,
    answer: str,
    *,
    display_model: str | None = "4 Hydrogen",
    slug_model: str | None = "gemini-4-hydrogen",
    created_s: int = 1797304017,
) -> list[Any]:
    t3: list[Any] = [
        [[rc_id, [answer], []]],
        None,
        display_model,
        None,
        None,
        1,
        1,
        None,
        None,
        None,
        None,
        None,
        slug_model,
    ]
    return [
        [chat_id, resp_id],
        None,
        [[prompt, None, None, None, [[]]], 2, None, 1, "56fdd199312815e2"],
        t3,
        [created_s, 426379000],
    ]


def test_decode_models_prefers_display_name_and_falls_back_to_entry_1():
    raw = batch_reply(RPC_MODELS, models_payload())
    models = decode_models(200, raw)
    assert models == [
        GeminiModel("8c46e95b1a07cecc", "Auto", "Adapts to your needs", "Auto"),
        GeminiModel("205e9c61b2f311aa", "4 Hydrogen", "4 Hydrogen", "Everyday help"),
        GeminiModel("9f31d0a81c44bb02", "4 Neon", "4 Neon", "Deeper analysis"),
        GeminiModel("7a11c0de22334455", "Fallback Name", "Desc", "Experimental"),
    ]
    assert models[2].to_dict() == {
        "id": "9f31d0a81c44bb02",
        "name": "4 Neon",
        "description": "4 Neon",
        "label": "Deeper analysis",
    }


def test_decode_chats_orders_newest_first():
    raw = batch_reply(RPC_CHATS, chats_payload())
    chats = decode_chats(200, raw)
    assert chats == [
        GeminiChat(
            id="c_cc31a325c61f6967",
            title="Ping Pong Test",
            updated=1797304017,
            url="https://gemini.google.com/app/cc31a325c61f6967",
        ),
        GeminiChat(
            id="c_1111222233334444",
            title="Older Chat",
            updated=1797300000,
            url="https://gemini.google.com/app/1111222233334444",
        ),
    ]
    assert parse_chats([None, None, None]) == []


def test_decode_turns_reverses_to_oldest_first_and_extracts_model_slug_or_display():
    # Wire order from hNvQHb is newest first.
    newer = turn_entry(
        "c_cc31a325c61f6967",
        "r_6db76744a924d5dc",
        "rc_ab9ddadb49755323",
        "Second question",
        "gemini-fake-in-answer should not win over metadata",
        display_model="4 Neon",
        slug_model="gemini-4-neon",
        created_s=1797304099,
    )
    older = turn_entry(
        "c_cc31a325c61f6967",
        "r_1111111111111111",
        "rc_2222222222222222",
        "Reply with exactly: PONG 42",
        "PONG 42",
        display_model="4 Hydrogen",
        slug_model=None,
        created_s=1797304017,
    )
    raw = batch_reply(RPC_TURNS, [[newer, older], None, None, []])
    turns = decode_turns(200, raw)
    assert turns == [
        GeminiTurn(
            prompt="Reply with exactly: PONG 42",
            text="PONG 42",
            model="4 Hydrogen",
            created=1797304017,
        ),
        GeminiTurn(
            prompt="Second question",
            text="gemini-fake-in-answer should not win over metadata",
            model="gemini-4-neon",
            created=1797304099,
        ),
    ]


@pytest.mark.parametrize(
    "raw_id, expected",
    [
        ("c_cc31a325c61f6967", "c_cc31a325c61f6967"),
        ("cc31a325c61f6967", "c_cc31a325c61f6967"),
        ("  C_CC31A325C61F6967  ", "c_cc31a325c61f6967"),
        ("https://gemini.google.com/app/cc31a325c61f6967", "c_cc31a325c61f6967"),
        ("https://gemini.google.com/u/1/app/cc31a325c61f6967/?hl=en", "c_cc31a325c61f6967"),
    ],
)
def test_normalize_chat_id_accepts_prefixed_bare_and_url(raw_id: str, expected: str):
    assert normalize_chat_id(raw_id) == expected
    assert chat_url(raw_id) == "https://gemini.google.com/app/cc31a325c61f6967"


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "   ",
        "c_",
        "c_nothex",
        "not-a-hex-id",
        "http://gemini.google.com/app/cc31a325c61f6967",
        "https://evil.example.com/app/cc31a325c61f6967",
        "https://gemini.google.com/app",
        "https://gemini.google.com/other/cc31a325c61f6967",
    ],
)
def test_normalize_chat_id_rejects_invalid_values(bad_id: str):
    with pytest.raises(ValidationError):
        normalize_chat_id(bad_id)


def test_chat_id_from_url():
    assert chat_id_from_url("https://gemini.google.com/app") is None
    assert (
        chat_id_from_url("https://gemini.google.com/app/cc31a325c61f6967")
        == "c_cc31a325c61f6967"
    )
    assert chat_id_from_url("https://flow.google.com/app/cc31a325c61f6967") is None


def test_picker_parsing_and_model_matching_unique_ambiguous_upsell_unknown():
    assert parse_current_model("Open mode picker, currently 4 Hydrogen") == "4 Hydrogen"
    assert parse_current_model("Open mode picker", "Auto") == "Auto"

    options = [
        parse_picker_option("8c46e95b1a07cecc", "Auto Adapts to your needs", checked=False),
        parse_picker_option("205e9c61b2f311aa", "Everyday help\n4 Hydrogen", checked=True),
        parse_picker_option("9f31d0a81c44bb02", "Deeper analysis 4 Neon", checked=False),
        parse_picker_option(
            "upsell_MODE_CATEGORY_ULTRA",
            "Code & complex work 4 Carbon",
            checked=False,
        ),
    ]
    assert [o.name for o in options] == ["Auto", "4 Hydrogen", "4 Neon", "4 Carbon"]

    # Unique exact, prefix and substring matches (case-insensitive)
    assert match_model(options, "auto").name == "Auto"
    assert match_model(options, "Auto").name == "Auto"
    assert match_model(options, "hydrogen").name == "4 Hydrogen"
    assert match_model(options, "4 HYDROGEN").name == "4 Hydrogen"
    assert match_model(options, "neon").name == "4 Neon"

    # Ambiguous prefix and substring
    with pytest.raises(ValidationError, match="ambiguous"):
        match_model(options, "4")
    with pytest.raises(ValidationError, match="ambiguous"):
        match_model(options, "on")

    # Upsell model refused with plan message
    with pytest.raises(ValidationError, match="4 Carbon needs a higher Gemini plan"):
        match_model(options, "carbon")

    # Unknown and empty queries refused
    with pytest.raises(ValidationError, match="unknown Gemini model"):
        match_model(options, "xenon")
    with pytest.raises(ValidationError):
        match_model(options, "   ")


def test_http_and_er_frame_errors_carry_hints():
    with pytest.raises(AuthError) as auth_err:
        unwrap_rpc(RPC_MODELS, 401, "")
    assert auth_err.value.hint

    with pytest.raises(ServerError) as srv_err:
        unwrap_rpc(RPC_MODELS, 502, "")
    assert srv_err.value.hint

    er_auth = ")]}'\n\n30\n[[\"er\",null,null,null,null,401]]\n"
    with pytest.raises(AuthError) as frame_auth:
        unwrap_rpc(RPC_MODELS, 200, er_auth)
    assert frame_auth.value.hint

    er_server = ")]}'\n\n24\n[[\"er\",\"otAQ7b\",500]]\n"
    with pytest.raises(ServerError) as frame_srv:
        unwrap_rpc(RPC_MODELS, 200, er_server)
    assert frame_srv.value.hint


@pytest.mark.parametrize(
    "fn, drifted",
    [
        (parse_models, {}),
        (parse_models, []),
        (parse_models, [None] * 16),
        (parse_models, [*([None] * 15), [["id-only"]]]),
        (parse_chats, []),
        (parse_chats, [None, None, "not-a-list"]),
        (parse_chats, [None, None, [["c_abc123", "Title", None, None, None, "bad-ts"]]]),
        (parse_turns, []),
        (parse_turns, ["not-a-list", None, None, []]),
        (parse_turns, [[["not-ids"]]]),
        (parse_turns, [[[["c_1a", "r_1b"], None, [["hi"]], [[["bad_rc", ["ans"]]]], [1, 0]]]]),
        (parse_turns, [[[["c_1a", "r_1b"], None, [["hi"]], [[["rc_1", []]]], [1, 0]]]]),
    ],
)
def test_shape_drift_raises_schema_drift_error(fn: Any, drifted: Any):
    with pytest.raises(SchemaDriftError):
        fn(drifted)


def test_malformed_batchexecute_envelope_raises_schema_drift_error():
    with pytest.raises(SchemaDriftError):
        unwrap_rpc(RPC_MODELS, 200, ")]}'\n\n")
    with pytest.raises(SchemaDriftError):
        unwrap_rpc(RPC_MODELS, 200, ")]}'\n\nnot-json")
    with pytest.raises(SchemaDriftError):
        unwrap_rpc(RPC_MODELS, 200, ")]}'\n\n10\n[[\"di\",1]]\n")


def test_parse_turns_treats_a_null_turn_list_as_no_turns_yet():
    assert parse_turns([None, None, None, []]) == []
