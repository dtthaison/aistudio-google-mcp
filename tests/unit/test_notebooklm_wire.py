import json

import pytest

from aistudio._notebooklm import rows
from aistudio._notebooklm.wire import Rpc, unwrap
from aistudio.exceptions import (
    AIStudioError,
    NotFoundError,
    RateLimitError,
    SchemaDriftError,
    ServerError,
)

NB = "11111111-1111-4111-8111-111111111111"
SRC = "22222222-2222-4222-8222-222222222222"
ART = "33333333-3333-4333-8333-333333333333"


def reply(*entries):
    return ")]}'\n\n" + "".join(f"12\n{json.dumps([e], ensure_ascii=False)}\n" for e in entries)


def frame(rpc, payload, status=None):
    inner = None if payload is None else json.dumps(payload, ensure_ascii=False)
    return ["wrb.fr", rpc.value, inner, None, None, status, "generic"]


def pad(values, length):
    row = [None] * length
    for index, value in values.items():
        row[index] = value
    return row


def test_unwrap_returns_the_payload_of_its_own_frame():
    text = reply(["di", 1], frame(Rpc.LIST_NOTES, ["other"]), frame(Rpc.GET_NOTEBOOK, [[1]]))
    assert unwrap(Rpc.GET_NOTEBOOK, text) == [[1]]


def test_unwrap_keeps_a_line_separator_inside_a_string():
    assert unwrap(Rpc.GET_SOURCE, reply(frame(Rpc.GET_SOURCE, ["a\u2028b"]))) == ["a\u2028b"]


def test_unwrap_an_empty_reply_is_none_and_a_missing_one_is_drift():
    assert unwrap(Rpc.DELETE_NOTE, reply(frame(Rpc.DELETE_NOTE, None))) is None
    with pytest.raises(SchemaDriftError):
        unwrap(Rpc.DELETE_NOTE, reply(["di", 1]))


@pytest.mark.parametrize("entry, error", [
    (frame(Rpc.GET_NOTEBOOK, None, [5]), NotFoundError),
    (frame(Rpc.GET_NOTEBOOK, None, [8]), RateLimitError),
    (["er", Rpc.GET_NOTEBOOK.value, 5], NotFoundError),
    (["er", None, None], ServerError),
])
def test_unwrap_errors(entry, error):
    with pytest.raises(AIStudioError) as caught:
        unwrap(Rpc.GET_NOTEBOOK, reply(entry))
    assert isinstance(caught.value, error)


def test_parse_notebook():
    row = pad({0: "thought\nPlan", 1: [[[SRC]]], 2: NB, 3: "🧪",
               5: pad({0: 1, 5: [1700000100], 8: [1700000000, 5]}, 9),
               7: [[2, "Be brief"], [5]]}, 12)
    assert rows.parse_notebook(row) == {
        "id": NB, "title": "Plan", "emoji": "🧪", "role": "owner", "sources_count": 1,
        "created_at": "2023-11-14T22:13:20Z", "last_viewed_at": "2023-11-14T22:15:00Z",
        "url": f"https://notebook.google.com/notebook/{NB}"}
    assert rows.parse_chat_settings(row) == {"goal": "custom", "prompt": "Be brief",
                                             "length": "shorter"}
    assert rows.parse_chat_settings([])["goal"] == "default"
    assert rows.parse_notebooks(None) == rows.parse_notebooks([None]) == []
    with pytest.raises(SchemaDriftError):
        rows.parse_notebooks([[["no id"]]])


def test_parse_quota_names_known_actions_and_keeps_unknown_ones():
    quota = rows.parse_quota([None, [[0, 0, 0, 0, 1, [1700000000], 3.70956, 96.29],
                                     [0, 0, 0, 0, 7, None, None, 100.0]], None,
                              [[1, True, 6, 3, None, 8.6833], [33, False, None, 1, None, 15.1]]])
    assert quota["windows"]["five_hour"] == {"used_percent": 3.71, "remaining_percent": 96.29,
                                             "resets_at": "2023-11-14T22:13:20Z"}
    assert quota["windows"]["window_7"]["used_percent"] == 0
    assert quota["actions"] == [
        {"code": 1, "action": "audio", "available": True, "cost_percent": 8.6833},
        {"code": 33, "action": None, "available": False, "cost_percent": 15.1}]


def source_row(code=5, status=2, sid=(SRC,), meta=None, title="Page"):
    return [list(sid), title, pad({1: 9, 2: [1700000000], 4: code, 7: ["https://a.test/"],
                                   **(meta or {})}, 20), [None, status]]


def test_parse_source():
    source = rows.parse_source(source_row())
    assert source == {"id": SRC, "title": "Page", "type": "web_page", "status": "ready",
                      "url": "https://a.test/", "drive_id": None, "words": 9,
                      "created_at": "2023-11-14T22:13:20Z"}
    drive = rows.parse_source(source_row(14, 1, (None, 1, [SRC]), {19: "application/pdf"}))
    assert (drive["id"], drive["type"], drive["status"]) == (SRC, "pdf", "processing")
    assert rows.parse_source(source_row(99, 77))["type"] == "unknown"


@pytest.mark.parametrize("wrap", [lambda r: [[r]], lambda r: [[[r]]], lambda r: [r]])
def test_find_sources_in_any_wrapper(wrap):
    assert [s["id"] for s in rows.find_sources(wrap(source_row()))] == [SRC]


def test_find_sources_finds_all_and_nothing():
    other = source_row(sid=(ART,))
    assert [s["id"] for s in rows.find_sources([[source_row(), other]])] == [SRC, ART]
    assert rows.find_sources([[], None, [[]]]) == []


def test_registered_source_id():
    assert rows.registered_source_id([[ART], [[[SRC], "a.pdf"]]], ART) == SRC
    with pytest.raises(SchemaDriftError) as caught:
        rows.registered_source_id([[ART]], ART)
    assert "may have been made" in caught.value.hint
    assert rows.find_sources([ART]) == []


def test_parse_source_text_and_guide():
    payload = [source_row(), None, None, [[[0, 5, [[[0, 5, ["Hello"]]]], [5, 9, ["world"]]]]],
               [None, "<p>Hi</p>"]]
    data = rows.parse_source_text(payload)
    assert (data["text"], data["html"]) == ("Hello\nworld", "<p>Hi</p>")
    with pytest.raises(SchemaDriftError):
        rows.parse_source_text([])
    assert rows.parse_source_guide([[[[SRC], ["Short"], [["a", "b"]]]]]) == {
        "summary": "Short", "keywords": ["a", "b"]}


def test_parse_chunks_best_first():
    payload = [[[SRC, [[[[["second"]]], 2, [[None, 0, 6]]], [[[["first"]]], 1, [[None, 6, 11]]]]]]]
    hits = rows.parse_chunks(payload)
    assert [(h["rank"], h["text"], h["start"]) for h in hits] == [(1, "first", 6), (2, "second", 0)]


def test_parse_fresh():
    assert rows.parse_fresh([]) is rows.parse_fresh(True) is True
    assert rows.parse_fresh([[None, False, [SRC]]]) is False
    with pytest.raises(SchemaDriftError):
        rows.parse_fresh([["?"]])


def test_parse_turns_oldest_first_with_citations():
    blocks = [[0, 5, [[[0, 5, ["Title"]]]]], [5, 9, [[[5, 9, ["Tall"]]]]]]
    cite = [["c1"], [None, None, 0.5, [[None, 0, 4]], [blocks], [[[SRC], ART]], ["c1"]]]
    answer = ["41 m [1]", None, ["chat", "turn", 1], None, [None, None, None, [cite], 1]]
    payload = [[["b", [1700000001], 2, None, [answer]], ["a", [1700000000], 1, "How tall?"]]]
    turns = rows.parse_turns(payload)
    assert [t["role"] for t in turns] == ["user", "notebooklm"]
    assert turns[0]["text"] == "How tall?"
    assert turns[1]["references"] == [{"number": 1, "source_id": SRC, "text": "Title\nTall"}]


def test_parse_notes_skips_deleted_and_marks_mind_maps():
    tree = json.dumps({"name": "Root", "children": []})
    body = [ART, tree, [2, None, [1700000000]], None, "Map"]
    notes = rows.parse_notes([[[NB, None, 2], [ART, body], [SRC, [SRC, "{not json", None, None,
                                                                 "N"]]]])
    assert [(n["title"], n["is_mind_map"]) for n in notes] == [("Map", True), ("N", False)]


def test_parse_groups_reads_both_member_shapes():
    assert rows.parse_groups([["L", [[SRC]], ART, "x"]], "source_ids")[0]["source_ids"] == [SRC]
    assert rows.parse_groups([["C", [NB], ART]], "notebook_ids") == [
        {"id": ART, "name": "C", "emoji": None, "notebook_ids": [NB]}]
    assert rows.parse_groups([["C", None, ART, ""]], "x")[0]["x"] == []


def test_parse_sharing():
    state = rows.parse_sharing([[["a@example.com", 3, [], ["Ann"]]], [True], 1000, True], NB)
    assert state["public"] and state["url"].endswith(NB)
    assert state["people"] == [{"email": "a@example.com", "role": "viewer", "name": "Ann"}]
    assert rows.parse_sharing([[], None], NB)["url"] is None


def artifact(code, status=3, **slots):
    return pad({0: ART, 1: "T", 2: code, 3: [[[SRC]]], 4: status, 15: [1700000000],
                **{int(k[1:]): v for k, v in slots.items()}}, 20)


def test_audio_and_video_pick_the_download_file():
    media = [["https://a.googleusercontent.com/hls", 2, "application/x-mpegURL"],
             ["https://a.googleusercontent.com/mp4", 1, "audio/mp4"]]
    audio = artifact(1, s6=[None, ["focus"], None, None, None, media, [90, 500000000]])
    parsed = rows.parse_artifact(audio)
    assert (parsed["kind"], parsed["status"], parsed["seconds"]) == ("audio", "completed", 90.5)
    assert (parsed["prompt"], parsed["source_ids"]) == ("focus", [SRC])
    assert rows.artifact_links(audio) == {"mp4": "https://a.googleusercontent.com/mp4"}
    video = artifact(3, s8=[None, None, [[], "en", "look", None, 3], None,
                            [["https://a.test/1", 1, "video/mp4"],
                             ["https://a.test/4", 4, "video/mp4"]], [61]])
    assert rows.artifact_links(video) == {"mp4": "https://a.test/4"}
    assert rows.parse_artifact(video)["format"] == "cinematic"


def test_media_without_a_file_is_not_ready_yet():
    assert rows.parse_artifact(artifact(1, s6=[]))["status"] == "in_progress"
    assert rows.parse_artifact(artifact(2))["status"] == "completed"
    assert rows.parse_artifact(artifact(1, 4))["status"] == "failed"


def test_deck_infographic_and_unsafe_links():
    deck = artifact(8, s16=[["p"], None, [], "https://a.test/pdf", "https://a.test/pptx"])
    assert rows.artifact_links(deck) == {"pdf": "https://a.test/pdf", "pptx": "https://a.test/pptx"}
    image = artifact(7, s14=[["p"], None, [["t", ["https://a.test/png", 1, 1]]]])
    assert rows.artifact_links(image) == {"png": "https://a.test/png"}
    assert rows.artifact_links(artifact(8, s16=[0, 0, 0, "http://a.test/x"])) == {}


def test_apps_are_told_apart_by_variant():
    kinds = [rows.artifact_kind(artifact(4, s9=[None, [v]])) for v in (1, 2, 4, 9)]
    assert kinds == ["flashcards", "quiz", "mind-map", "app"]


def test_app_data_from_the_slot_or_the_page():
    data = {"quiz": [{"question": "Q", "answerOptions": [{"text": "A", "isCorrect": True},
                                                         {"text": "B"}], "hint": "H"}]}
    page = '<a data-app-data="{&quot;quiz&quot;:[]}">'
    assert rows.app_data([pad({9: [page, None, None, json.dumps(data)]}, 10)]) == (page, data)
    assert rows.app_data([pad({9: [page]}, 10)])[1] == {"quiz": []}
    with pytest.raises(SchemaDriftError):
        rows.app_data([pad({9: ["<p>"]}, 10)])
    text = rows.app_markdown("quiz", "T", data)
    assert "- [x] A\n- [ ] B" in text and "**Hint:** H" in text
    cards = rows.app_markdown("flashcards", "T", {"flashcards": [{"f": "front", "b": "back"}]})
    assert "**Q:** front" in cards and "**A:** back" in cards
    block = {"flashcardContentBlock": [{"type": "text", "content": "17"}, {"type": "image"}]}
    cards = rows.app_markdown("flashcards", "T", {"flashcards": [{"f": "Q", "b": block}]})
    assert "**A:** 17\n[image]" in cards
    tree = {"name": "R", "children": [{"name": "1", "children": [{"name": "1a"}]}, {"name": "2"}]}
    assert rows.app_markdown("mind-map", "T", tree).endswith("- R\n  - 1\n    - 1a\n  - 2\n")


def test_table_rows():
    def cell(text):
        return [0, 1, [[0, 1, [text]]]]
    table = [[0, 9, [cell("Name"), cell("Age")]], [9, 12, [cell("An"), cell("7")]]]
    row = artifact(9, s18=[[[[[None, None, None, None, [2, 2, table]]]]]])
    assert rows.table_rows(row) == [["Name", "Age"], ["An", "7"]]
    with pytest.raises(SchemaDriftError):
        rows.table_rows(artifact(9))


def test_started_artifact_needs_an_id():
    assert rows.started_artifact([artifact(1, 1)], Rpc.CREATE_ARTIFACT)["status"] == "pending"
    with pytest.raises(SchemaDriftError):
        rows.started_artifact([None], Rpc.CREATE_ARTIFACT)


def test_parse_research():
    info = [NB, ["whales", 1], 5, [[[None, "Report", None, 5, None, None, ["# R", 3]],
                                    ["https://a.test", "A", "why", 1]], "Sum"], 6]
    run, = rows.parse_research([[[ART, info, [1700000001], [1700000000]]]])
    assert (run["mode"], run["status"], run["query"], run["summary"]) == (
        "deep", "completed", "whales", "Sum")
    assert [(s["kind"], s["report"]) for s in run["sources"]] == [("report", "# R"), ("web", None)]
    assert rows.parse_research(None) == []


def test_parse_discovery_books_and_choices():
    found = rows.parse_discovery([[["https://a.test", "A", "h", 1]], "Why", [ART]])
    assert (found["id"], found["sources"][0]["url"]) == (ART, "https://a.test")
    book = rows.parse_books([[["b1", None, "Book", "<p>", "c", False, None, ["Ann"], 1.5]]])[0]
    assert (book["id"], book["authors"], book["blocked"]) == ("b1", ["Ann"], False)
    choices = rows.parse_choices([[[[[1, "Deep Dive", "d"]]], [[]], [[]], [[["Doc", "d", "p"]]]]])
    assert choices["audio"] == [{"code": 1, "title": "Deep Dive", "description": "d"}]
    assert choices["report"][0]["prompt"] == "p"


def test_comics_and_sites():
    comic = pad({**dict(enumerate(artifact(12))),
                 38: [["p", "en", 6, None, None, None, 0, 3], "T", [], "https://a.test/pdf"]}, 40)
    parsed = rows.parse_artifact(comic)
    assert (parsed["kind"], parsed["length"], parsed["prompt"]) == ("comic", "long", "p")
    assert rows.artifact_links(comic) == {"pdf": "https://a.test/pdf"}
    page = ["index.html", "text/html", None, None, "PGgxPmhpPC9oMT4=", [1, "p", "en"]]
    site = pad({**dict(enumerate(artifact(10))), 24: page}, 25)
    assert rows.parse_artifact(site)["kind"] == "site"
    assert rows.site_html(site) == "<h1>hi</h1>"
    page[2:5] = ["https://a.test/viewer", "https://a.test/file", None]
    assert rows.site_html(site) is None
    assert rows.artifact_links(site) == {"html": "https://a.test/file"}
    page[:5] = ["a.docx", "application/msword", "https://a.test/x", None, None]
    assert rows.parse_artifact(site)["kind"] == "file" and rows.site_html(site) is None


def test_an_immersive_audio_remembers_its_format():
    audio = artifact(1, 4, s6=[None, [None, None, None, [], "en", None, 6, None, 5]])
    assert rows.parse_artifact(audio)["format"] == "immersive"


def test_a_price_that_is_not_a_number_is_no_price():
    quota = rows.parse_quota([None, [], None, [[1, True, 6, 3, None, False]]])
    assert quota["actions"][0]["cost_percent"] is None


def test_options_that_change_the_price_are_unknown_when_the_row_lacks_them():
    video = artifact(3, 4)
    assert rows.parse_artifact(video)["format"] == "unknown"
    video = pad({**dict(enumerate(artifact(3, 4))), 8: [None, None, [[], "en", None, None, 9]]}, 20)
    assert rows.parse_artifact(video)["format"] == "unknown"
    assert rows.parse_artifact(artifact(1, 4, s6=[None, ["p"]]))["format"] == "unknown"


@pytest.mark.parametrize("data", [
    {"quiz": None}, {"quiz": [None, {"question": None, "answerOptions": None}]},
    {"flashcards": [3, {"f": {"flashcardContentBlock": None}}]}, {"children": [None, {}]}, {},
])
def test_odd_product_data_does_not_break_the_markdown(data):
    for kind in ("quiz", "flashcards", "mind-map"):
        assert rows.app_markdown(kind, "T", data).startswith("# T")


def test_product_data_must_be_an_object():
    for raw in ("", "null", "[]"):
        with pytest.raises(SchemaDriftError):
            rows.app_json(raw)
