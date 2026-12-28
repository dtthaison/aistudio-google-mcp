"""NotebookLM use cases against a scripted client: what they send and how they read replies."""

import json

import pytest

from aistudio._app import notebooklm as app
from aistudio._app import notebooklm_studio as studio
from aistudio._notebooklm import rows
from aistudio._notebooklm.wire import Rpc
from aistudio.exceptions import (
    AuthError,
    GenerationFailedError,
    NetworkError,
    NotFoundError,
    OverBudgetError,
    QuotaExceededError,
    ServerError,
    ValidationError,
    WaitTimeoutError,
)

NB = "11111111-1111-4111-8111-111111111111"
S1 = "22222222-2222-4222-8222-222222222222"
S2 = "22222222-2222-4222-8222-222222222223"
ART = "33333333-3333-4333-8333-333333333333"
NEW = "44444444-4444-4444-8444-444444444444"


def source_row(sid=S1, title="Page", status=2, url="https://a.test/", created=1700000000):
    return [[sid], title, [None, 9, [created], None, 5, None, None, [url]], [None, status]]


def notebook_row(sources=(), settings=None):
    return ["Plan", list(sources), NB, None, None, [1], None, settings]


def artifact(status=3, code=2, sid=ART, title="T"):
    row = [None] * 20
    row[:5] = [sid, title, code, [[[S1]]], status]
    if code == 2:
        row[7] = ["# Report"]
    return row


QUOTA = [None, [[0, 0, 0, 0, 1, None, 3.7, 96.3]], None, [
    [1, True, 6, 3, None, 8.68], [2, True, 6, 3, None, 9.39], [3, True, 6, 4, None, 63.8],
    [7, True, 6, 2, None, 1.7], [10, False, 6, 1, None, 0.7], [13, True, 6, 1, None, 0.5],
    [15, True, 6, 2, None, 2.26]]]


class FakeClient:
    """Answers each RPC from ``replies`` (a value, a list of turns, or a function)."""

    def __init__(self, **replies):
        self.replies = {"GET_NOTEBOOK": [notebook_row([source_row(), source_row(S2, "Two")])],
                        "LIST_QUOTA": QUOTA, "LIST_NOTES": None, **replies}
        self.sent = []
        self.files = []

    async def call(self, rpc, params, *, notebook=None, retry=False, timeout=None):
        self.sent.append((rpc.name, params, retry))
        reply = self.replies.get(rpc.name)
        if isinstance(reply, Turns):
            reply = reply.next()
        if isinstance(reply, Exception):
            raise reply
        return reply(params) if callable(reply) else reply

    async def chat(self, params):
        self.sent.append(("CHAT", params, False))
        return self.replies["CHAT"]

    async def upload(self, path, **kwargs):
        self.files.append((path.name, kwargs))

    async def download(self, url, dest, *, limit=None, page=False):
        self.files.append((url, dest))
        dest.write_bytes(b"data")
        return "x"

    def params(self, name):
        return [p for n, p, _ in self.sent if n == name]


class Turns:
    def __init__(self, *values):
        self.values = list(values)

    def next(self):
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


async def no_sleep(_seconds):
    pass


class Clock:
    now = 0.0

    def __call__(self):
        Clock.now += 10
        return Clock.now


def changes(client):
    """The RPCs sent without ``retry``: everything that can change something."""
    return [name for name, _, retry in client.sent if not retry]


# --- finding things ------------------------------------------------------------------------------


def test_pick_by_id_title_and_prefix():
    items = [{"id": S1, "title": "One"}, {"id": S2, "title": "Two"}, {"id": ART, "title": "two"}]
    assert app.pick(items, S1, "source")["title"] == "One"
    assert app.pick(items, "one", "source")["id"] == S1
    assert app.pick(items, "3333", "source")["id"] == ART
    with pytest.raises(ValidationError, match="2 items match"):
        app.pick(items, "Two", "source")
    with pytest.raises(ValidationError, match="2 items match"):
        app.pick(items, "2222", "source")
    for missing in ("nope", "33"):
        with pytest.raises(NotFoundError):
            app.pick(items, missing, "source")
    with pytest.raises(ValidationError):
        app.pick(items, " ", "source")


async def test_notebook_id_from_link_id_and_title():
    c = FakeClient(LIST_NOTEBOOKS=[[notebook_row()]])
    assert await app.notebook_id(c, f"https://notebook.google.com/notebook/{NB}?pli=1") == NB
    assert await app.notebook_id(c, f"https://notebooklm.google.com/notebook/{NB}") == NB
    assert await app.notebook_id(c, NB.upper()) == NB
    assert c.sent == []
    assert await app.notebook_id(c, "plan") == NB
    for bad in (f"https://evil.test/notebook/{NB}", "https://notebook.google.com/"):
        with pytest.raises(ValidationError):
            await app.notebook_id(c, bad)


# --- notebooks and settings ----------------------------------------------------------------------


async def test_rename_sends_only_what_changes():
    c = FakeClient()
    await app.update_notebook(c, NB, title="New", emoji=None)
    await app.update_notebook(c, NB, title=None, emoji="🧪")
    assert c.params("UPDATE_NOTEBOOK") == [[NB, [[None, None, None, [None, "New"]]]],
                                           [NB, [[None, None, None, [None, None, "🧪"]]]]]
    with pytest.raises(ValidationError):
        await app.update_notebook(c, NB, title=None, emoji=None)


async def test_configure_keeps_the_settings_not_named():
    c = FakeClient(GET_NOTEBOOK=[notebook_row(settings=[[2, "Be brief"], [5]])])
    now = await app.configure_chat(c, NB, goal=None, prompt=None, length=None)
    assert now["goal"] == "custom"
    assert changes(c) == []
    await app.configure_chat(c, NB, goal=None, prompt=None, length="longer")
    await app.configure_chat(c, NB, goal="default", prompt=None, length=None)
    assert [p[1][0][7] for p in c.params("UPDATE_NOTEBOOK")] == [[[2, "Be brief"], [4]], [[1], [5]]]
    with pytest.raises(ValidationError, match="needs --prompt"):
        await app.configure_chat(FakeClient(), NB, goal="custom", prompt=None, length=None)


async def test_set_language_checks_that_it_stuck():
    settings = [[None, None, [None, None, None, None, ["vi"]]]]
    c = FakeClient(GET_SETTINGS=settings)
    assert await app.set_language(c, "vi") == {"output_language": "vi"}
    with pytest.raises(ServerError):
        await app.set_language(c, "de")
    with pytest.raises(ValidationError):
        await app.set_language(c, "not a code")


# --- sources -------------------------------------------------------------------------------------


@pytest.mark.parametrize("url, slot", [
    ("https://a.test/x", 2), ("https://www.youtube.com/watch?v=1", 7), ("https://youtu.be/1", 7),
    ("https://www.youtube.com/shorts/1", 7), ("https://www.youtube.com/@channel", 2),
    ("https://youtube.com.evil.test/watch?v=1", 2),
])
async def test_add_url_uses_the_slot_of_its_kind(url, slot):
    c = FakeClient(ADD_SOURCE=[[source_row()]])
    assert (await app.add_url(c, NB, url))["id"] == S1
    spec = c.params("ADD_SOURCE")[0][0][0]
    assert spec[slot] == [url] and len(spec) == 11 and spec[10] == 1


async def test_add_url_refuses_other_schemes():
    for url in ("file:///etc/passwd", "ftp://a.test/", "https://"):
        with pytest.raises(ValidationError):
            await app.add_url(FakeClient(), NB, url)


async def test_add_file_registers_uploads_and_renames(tmp_path):
    c = FakeClient(ADD_SOURCE_FILE=[[[[NEW]]]])
    path = tmp_path / "a.md"
    path.write_text("hi")
    assert (await app.add_file(c, NB, path, "Nice"))["id"] == NEW
    assert c.files == [("a.md", {"notebook": NB, "source_id": NEW, "filename": "a.md",
                                 "content_type": "text/markdown"})]
    assert c.params("UPDATE_SOURCE") == [[None, [NEW], [[["Nice"]]]]]
    (tmp_path / "empty.txt").touch()
    (tmp_path / "a.html").write_text("x")
    for bad in ("empty.txt", "a.html", "gone.txt"):
        with pytest.raises(ValidationError):
            await app.add_file(c, NB, tmp_path / bad)


@pytest.mark.parametrize("ref, expected", [
    ("1AbCdEfGhIjKlMnOp", ("1AbCdEfGhIjKlMnOp", None, None)),
    ("https://docs.google.com/document/d/1AbCdEfGhIjKlMnOp/edit",
     ("1AbCdEfGhIjKlMnOp", "doc", None)),
    ("https://docs.google.com/spreadsheets/u/0/d/1AbCdEfGhIjKlMnOp/edit",
     ("1AbCdEfGhIjKlMnOp", "sheet", None)),
    ("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?resourcekey=0-k",
     ("1AbCdEfGhIjKlMnOp", None, "0-k")),
    ("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp", ("1AbCdEfGhIjKlMnOp", None, None)),
])
def test_drive_ref(ref, expected):
    assert app.drive_ref(ref) == expected


async def test_add_drive_links_docs_and_downloads_other_files():
    c = FakeClient(ADD_SOURCE=[[source_row(title="Doc")]], ADD_SOURCE_FILE=[[[[NEW]]]])
    link = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOp/edit"
    assert (await app.add_drive(c, NB, link, kind=None, title=None))["title"] == "Doc"
    assert c.params("ADD_SOURCE")[0][0][0][0][:3] == [
        "1AbCdEfGhIjKlMnOp", "application/vnd.google-apps.document", 1]
    with pytest.raises(ValidationError, match="type is unknown"):
        await app.add_drive(c, NB, "1AbCdEfGhIjKlMnOp", kind=None, title=None)
    await app.add_drive(c, NB, "1AbCdEfGhIjKlMnOp", kind=None, title="../notes.docx")
    url, dest = c.files[0]
    assert url.startswith("https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp")
    assert dest.name == c.files[1][0] == "notes.docx"
    for bad in ("https://evil.test/file/d/1AbCdEfGhIjKlMnOp", "short"):
        with pytest.raises(ValidationError):
            app.drive_ref(bad)


async def test_wait_sources_until_ready_or_failed():
    turns = Turns([notebook_row([source_row(status=1)])], [notebook_row([source_row(status=2)])])
    states = await app.wait_sources(FakeClient(GET_NOTEBOOK=turns), NB, [S1], timeout_s=1e6,
                                    sleep=no_sleep, clock=Clock())
    assert states[0]["status"] == "ready"
    c = FakeClient(GET_NOTEBOOK=[notebook_row([source_row(status=3)])])
    assert (await app.wait_sources(c, NB, [S1], timeout_s=1e6, sleep=no_sleep)
            )[0]["status"] == "error"
    c = FakeClient(GET_NOTEBOOK=[notebook_row([source_row(status=1)])])
    with pytest.raises(WaitTimeoutError):
        await app.wait_sources(c, NB, [S1], timeout_s=25, sleep=no_sleep, clock=Clock())


def test_junk_keeps_the_oldest_copy():
    def item(sid, day, status="ready", url="https://a.test"):
        return {"id": sid, "created_at": f"2026-01-0{day}", "status": status, "url": url,
                "drive_id": None}
    junk = app.junk_sources([item("new", 3), item("bad", 2, "error"), item("old", 1),
                             item("text", 4, url=None), item("text2", 5, url=None)])
    assert [(j["id"], j["reason"]) for j in junk] == [("bad", "failed to load"),
                                                      ("new", "duplicate")]


async def test_delete_search_copy_and_append_params():
    c = FakeClient(COPY_SOURCES=[[[S1, source_row(NEW)]]], SEARCH_SOURCES=[[]])
    await app.delete_sources(c, NB, [S1, S2])
    await app.search_sources(c, NB, "q", sources=("Page",), limit=5)
    await app.search_sources(c, NB, "q", sources=(), limit=5)
    copied = await app.copy_sources(c, NB, ("Two",), ART)
    await app.append_source(c, NB, "Page", "more", "Head")
    assert c.params("DELETE_SOURCE") == [[[[S1], [S2]]]]
    assert c.params("SEARCH_SOURCES") == [[NB, "q", None, [1], [[[S1]]]], [NB, "q", None, [1]]]
    assert c.params("COPY_SOURCES") == [[None, None, [[S2]], ART]]
    assert copied["copied"][0]["id"] == NEW
    assert c.params("APPEND_SOURCE") == [[None, [S1], None, [None, ["Head", "more"]]]]


async def test_add_book_refuses_a_blocked_one():
    books = [[["b1", None, "Free", "d", "c", False, None, ["Ann"], 1.5],
              ["b2", None, "Blocked", "d", "c", True, 1, [], 1.5]]]
    c = FakeClient(LIST_BOOKS=books, ADD_SOURCES_ASYNC=[None, None, [[[[NEW]], 0]]])
    assert (await app.add_book(c, NB, "free"))["id"] == NEW
    assert c.params("ADD_SOURCES_ASYNC")[0][0][0][15] == [1, "b1", "Free", "d", "c", 1.5, ["Ann"]]
    with pytest.raises(ValidationError, match="publisher"):
        await app.add_book(c, NB, "Blocked")


# --- chat ----------------------------------------------------------------------------------------


def chunk(text, kind=1, final=None, steps=None):
    answer = [text, None, ["chat1", "t", 1], None, [None, None, None, [], kind]]
    entry = ["wrb.fr", None, json.dumps([answer, None, None, None, final, steps])]
    return json.dumps([entry]) + "\n"


def test_read_answer_takes_the_final_answer_not_the_thinking():
    text = chunk("Thinking about it at length", 2) + chunk("41") + chunk("41 m", final=True) + \
        chunk("later and longer than the final one", 2)
    data = app.read_answer(text)
    assert (data["answer"], data["chat_id"], data["final"]) == ("41 m", "chat1", True)


def test_read_answer_without_an_answer_is_an_error():
    with pytest.raises(ServerError, match="no answer"):
        app.read_answer(chunk("Thinking", 2))
    refused = json.dumps([["wrb.fr", None, None, None, None, [8]]])
    with pytest.raises(Exception, match="status 8"):
        app.read_answer(refused)


async def test_ask_continues_the_chat_newest_message_first():
    turns = [[["b", [1700000001], 2, None, [["A1", None, []]]], ["a", [1700000000], 1, "Q1"]]]
    c = FakeClient(LAST_CHAT=[[["chat1"]]], CHAT_TURNS=turns, CHAT=chunk("A2", final=True))
    data = await app.ask(c, NB, "Q2", sources=("Two",))
    params = c.params("CHAT")[0]
    assert params == [[[[S2]]], "Q2", [["A1", None, 2], ["Q1", None, 1]], [2, None, [1], [1]],
                      "chat1", None, None, NB, 1]
    assert data["answer"] == "A2" and "warnings" not in data
    await app.ask(c, NB, "Q3", follow_up=False)
    assert c.params("CHAT")[1][2] is None and c.params("CHAT")[1][0] == [[[S1]], [[S2]]]


async def test_ask_a_new_notebook_and_an_unfinished_answer():
    c = FakeClient(LAST_CHAT=None, CHAT=chunk("A"), CREATE_NOTE=[NEW])
    data = await app.ask(c, NB, "Q", save_as_note="Saved")
    assert c.params("CHAT")[0][4] is None and "cut short" in data["warnings"][0]
    assert c.params("UPDATE_NOTE") == [[NB, NEW, [[["A", "Saved", [], 0]]]]]
    with pytest.raises(ValidationError, match="no source"):
        await app.ask(FakeClient(GET_NOTEBOOK=[notebook_row()]), NB, "Q")


async def test_delete_chat_without_a_chat_sends_nothing():
    c = FakeClient(LAST_CHAT=[])
    assert (await app.delete_chat(c, NB))["deleted"] is None
    assert changes(c) == []


# --- notes, labels, collections, sharing ---------------------------------------------------------


async def test_update_note_keeps_the_part_not_named():
    c = FakeClient(LIST_NOTES=[[[NEW, [NEW, "body", None, None, "Title"]]]])
    await app.update_note(c, NB, "Title", title="Other", content=None)
    await app.update_note(c, NB, NEW, title=None, content="")
    assert c.params("UPDATE_NOTE") == [[NB, NEW, [[["body", "Other", [], 0]]]],
                                       [NB, NEW, [[["", "Title", [], 0]]]]]


async def test_label_update_resends_the_emoji_and_adds_one_source_at_a_time():
    c = FakeClient(LIST_LABELS=[[["Facts", None, ART, "🌉"]]])
    await app.update_label(c, NB, "Facts", name="Hard", add=("Page", "Two"), remove=(S1,))
    assert [p[3] for p in c.params("UPDATE_LABEL")] == [
        [[["Hard", "🌉"]]], [[None, [[S1]]]], [[None, [[S2]]]], [[None, None, [[S1]]]]]
    with pytest.raises(ValidationError, match="nothing to change"):
        await app.update_label(c, NB, "Facts")


async def test_a_new_label_is_found_by_comparing_the_lists():
    before = [[["Facts", None, ART, ""]]]
    after = [[["Facts", None, ART, ""], ["Facts", None, NEW, ""]]]
    c = FakeClient(LIST_LABELS=Turns(before, after))
    assert (await app.create_label(c, NB, "Facts", ""))["id"] == NEW
    with pytest.raises(ServerError):
        await app.create_label(FakeClient(LIST_LABELS=before), NB, "Facts", "")


async def test_collection_update_params():
    c = FakeClient(LIST_LABELS=[None, [["Work", [], ART, ""]]])
    await app.update_collection(c, "Work", name="Home", add=(NB,), remove=(NB,))
    assert [p[3] for p in c.params("UPDATE_LABEL")] == [
        [[["Home"]]], [[None, None, None, [[NB]]], []], [[None, None, None, None, [[NB]]], []]]
    assert all(p[4] == 3 for p in c.params("UPDATE_LABEL"))


async def test_share_with_sends_roles_and_checks_the_result():
    state = [[["ann@example.com", 2, [], ["Ann"]]], [False]]
    c = FakeClient(GET_SHARING=state)
    await app.share_with(c, NB, ("ann@example.com",), role="editor", notify=True, message="hi")
    assert c.params("SHARE_NOTEBOOK") == [
        [[[NB, [["ann@example.com", None, 2]], None, [0, "hi"]]], 1, None, [2]]]
    with pytest.raises(ServerError, match="ann@example.com"):
        await app.share_with(c, NB, ("ann@example.com",), role=None)
    assert c.params("SHARE_NOTEBOOK")[1] == [
        [[NB, [["ann@example.com", None, 4]], None, [0, ""]]], 0, None, [2]]
    with pytest.raises(ValidationError):
        await app.share_with(c, NB, ("nobody",), role="viewer")


async def test_set_public_checks_the_result():
    c = FakeClient(GET_SHARING=[[], [True]])
    assert (await app.set_public(c, NB, True))["url"].endswith(NB)
    assert c.params("SHARE_NOTEBOOK") == [[[[NB, None, [1], [1, ""]]], 1, None, [2]]]
    with pytest.raises(ServerError):
        await app.set_public(c, NB, False)


# --- making products -----------------------------------------------------------------------------


def config(kind, slot, **options):
    prompt = options.pop("prompt", "P")
    params = studio.create_params(NB, [S1, S2], studio.Product(kind, prompt, "en", options))
    descriptor = params[2]
    assert params[1] == NB and len(descriptor) == slot + 1
    assert descriptor[3] == [[[S1]], [[S2]]] and not any(descriptor[4:slot])
    return descriptor[2], descriptor[slot]


def test_create_params_of_every_kind():
    one = [[S1], [S2]]
    assert config("audio", 6, format="debate", length="long") == (
        1, [None, ["P", 3, None, one, "en", None, 4]])
    assert config("video", 8) == (3, [None, None, [one, "en", "P", None, 1, 1]])
    assert config("video", 8, format="cinematic")[1][2] == [one, None, "P", None, 3]
    assert config("video", 8, style="custom", style_prompt="ink")[1][2][5:] == [None, "ink"]
    assert config("infographic", 14, orientation="square", style="clay") == (
        7, [["P", "en", None, 3, 2, 8]])
    assert config("slide-deck", 16, format="presenter") == (8, [["P", "en", 2, 3]])
    assert config("site", 24) == (10, [*[None] * 5, [1, "P", "en"]])
    assert config("comic", 38) == (12, [["P", "en", 6, None, None, None, 0, 2]])
    assert config("comic", 38, style="kawaii", format="portrait", length="one-page")[1] == [
        ["P", "en", 2, None, None, None, 1, 1]]
    assert config("audio", 6, format="immersive", minutes="10")[1] == [
        None, ["P", None, None, one, "en", None, 6, None, 10]]
    assert config("mind-map", 9) == (4, [None, [4, None, "P", "en"]])
    assert config("mind-map", 9, prompt=None) == (4, [None, [4, None, None, "en"]])
    assert config("interactive-report", 34) == (11, [None, ["P", "en", None, 1]])
    assert config("interactive-report", 34, format="executive-overview")[1] == [
        None, ["P", "en", None, 2]]
    assert config("audio", 6, format="immersive", show="investigative")[1][1][7:] == [
        "investigative", 5]
    assert config("audio", 6, format="immersive", voices=("low", "high"),
                  soundscape="rain")[1][1][7:] == [
        None, 5, None, [[None, "low"], [None, "high"]], "rain"]
    assert config("audio", 6, format="immersive", voices=("low",))[1][1][9:] == [
        None, [[None, "low"]]]
    assert config("quiz", 9) == (4, [None, [2, None, "P", "en", None, None, None, [2, 2]]])
    assert config("quiz", 9, question_types=("multiple-choice",), images=False)[1][1][7] == [
        2, 2, None, [1, 3, 4], [True]]
    assert config("flashcards", 9, quantity="more", difficulty="hard") == (
        4, [None, [1, None, "P", "en", None, None, [3, 3]]])
    code, report = config("report", 7, format="custom")
    assert code == 2 and report == [None, ["Custom Report", "Custom format", None, one, "en", "P",
                                           None, True]]
    assert config("report", 7)[1][1][5].endswith("\n\nP")


@pytest.mark.parametrize("product", [
    studio.Product("video", options={"format": "short", "style": "anime"}),
    studio.Product("video", options={"style": "custom"}),
    studio.Product("video", options={"style_prompt": "ink"}),
    studio.Product("report", options={"format": "custom"}),
    studio.Product("audio", options={"minutes": "5"}),
    studio.Product("audio", options={"show": "investigative"}),
    studio.Product("audio", options={"voices": ("low",)}),
    studio.Product("audio", options={"soundscape": "rain"}),
    studio.Product("video", language="vi", options={"format": "cinematic"}),
    studio.Product("audio", options={"format": "immersive", "length": "long"}),
])
async def test_options_that_do_not_fit_are_refused_before_anything_is_sent(product):
    c = FakeClient()
    with pytest.raises(ValidationError):
        await studio.generate(c, NB, product, max_quota=100)
    assert c.sent == []


async def test_without_a_budget_only_the_price_is_read():
    c = FakeClient()
    data = await studio.generate(c, NB, studio.Product("video", options={"format": "cinematic"}))
    assert data["quote_only"] and data["quota"]["estimated_percent"] == 63.8
    assert changes(c) == []


async def test_over_budget_unknown_price_and_no_quota_start_nothing():
    c = FakeClient()
    for product, budget, error in ((studio.Product("audio"), 5, OverBudgetError),
                                   (studio.Product("infographic"), 100, OverBudgetError),
                                   (studio.Product("audio", options={"format": "immersive"}),
                                    100, OverBudgetError),
                                   (studio.Product("quiz"), 100, QuotaExceededError)):
        with pytest.raises(error):
            await studio.generate(c, NB, product, max_quota=budget)
    assert changes(c) == []


async def test_generate_waits_and_saves(tmp_path):
    c = FakeClient(CREATE_ARTIFACT=[artifact(1)], GET_SETTINGS=[],
                   LIST_ARTIFACTS=Turns([[]], [[artifact(2)]], [[artifact()]]))
    started = []
    data = await studio.generate(c, NB, studio.Product("report"), max_quota=2, wait_s=1e6,
                                 output=tmp_path, on_start=started.append, sleep=no_sleep,
                                 clock=Clock())
    assert data["status"] == "completed" and started[0]["id"] == ART
    assert (tmp_path / "T.md").read_text() == "# Report" and data["file"].endswith("T.md")
    assert changes(c) == ["CREATE_ARTIFACT"]


async def test_the_budget_is_never_beaten_by_rounding_or_nan():
    quota = [None, [], None, [[1, True, 6, 3, None, 8.684], [7, 0, 6, 2, None, 1.7]]]
    c = FakeClient(LIST_QUOTA=quota)
    assert (await studio.quote(c, "audio")).percent == 8.69
    for budget in (8.68, float("nan")):
        with pytest.raises(OverBudgetError):
            await studio.generate(c, NB, studio.Product("audio"), max_quota=budget)
    with pytest.raises(QuotaExceededError):
        await studio.quote(c, "report")
    assert changes(c) == []


async def test_retry_refuses_a_product_whose_price_it_cannot_tell():
    c = FakeClient(LIST_ARTIFACTS=[[artifact(4, code=3)]])
    with pytest.raises(OverBudgetError, match="no estimate"):
        await studio.retry_product(c, NB, ART, max_quota=100)
    assert changes(c) == []


async def test_a_half_made_source_or_note_is_named(tmp_path):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"x")
    lost = NetworkError("gone")
    c = FakeClient(ADD_SOURCE_FILE=[[[[NEW], "a.pdf"]]], UPDATE_SOURCE=lost,
                   CREATE_NOTE=[[NEW]], UPDATE_NOTE=lost)
    with pytest.raises(NetworkError) as caught:
        await app.add_file(c, NB, path, "Title")
    assert NEW in caught.value.hint
    with pytest.raises(NetworkError) as caught:
        await app.create_note(c, NB, "T", "text")
    assert NEW in caught.value.hint


def test_later_and_review_sit_after_the_product():
    def rest(**flags):
        return studio.create_params(NB, [S1], studio.Product("slide-deck", "P", "en"), **flags)[3:]

    assert rest() == []
    assert rest(review=True) == [None, None, [1]]
    assert rest(later=True) == [None, None, None, [1]]
    assert rest(later=True, review=True) == [None, None, [1], [1]]


async def test_suggested_shows_carry_their_voice_and_sound():
    c = FakeClient(SUGGEST_PROMPTS=[[["Bees", "Tell it", None,
                                      ["field_tape", [None, "low voice", "rain"]]],
                                     ["Plain", "Just this"]]])
    found = await app.suggest_for(c, NB, "immersive-audio", about=None, sources=(),
                                  language="vi")
    assert found["ideas"] == [
        {"title": "Bees", "prompt": "Tell it", "show": "field_tape", "voice": "low voice",
         "soundscape": "rain"},
        {"title": "Plain", "prompt": "Just this", "show": None, "voice": None,
         "soundscape": None}]
    assert c.params("SUGGEST_PROMPTS")[0][3:] == [12, None, None, "vi"]
    plain = await app.suggest_for(c, NB, "quiz", about="bees", sources=(), language="vi")
    assert plain["ideas"][0] == {"title": "Bees", "prompt": "Tell it"}
    assert c.params("SUGGEST_PROMPTS")[1][3:] == [8, None, "bees", "vi"]


async def test_a_broken_wait_says_the_product_goes_on():
    c = FakeClient(LIST_ARTIFACTS=AuthError("signed out", hint="sign in"))
    with pytest.raises(AuthError) as caught:
        await studio.wait_product(c, NB, ART, timeout_s=60, sleep=no_sleep, clock=Clock())
    assert caught.value.hint.startswith("sign in; ")
    assert f"notebooklm product wait {NB} {ART}" in caught.value.hint


async def test_waiting_ends_when_the_thing_is_gone():
    c = FakeClient(POLL_RESEARCH=[[]])
    with pytest.raises(NotFoundError):
        await app.wait_sources(c, NB, [NEW], timeout_s=1e6, sleep=no_sleep, clock=Clock())
    with pytest.raises(NotFoundError):
        await studio.wait_research(c, NB, [NEW], timeout_s=1e6, sleep=no_sleep, clock=Clock())


def test_junk_with_equal_or_missing_times_keeps_the_older():
    def item(sid, created):
        return {"id": sid, "status": "ready", "url": "https://a.test/", "drive_id": None,
                "created_at": created}

    same = "2026-01-01T00:00:00Z"
    assert [j["id"] for j in app.junk_sources([item("new", same), item("old", same)])] == ["new"]
    assert [j["id"] for j in app.junk_sources([item("new", None), item("old", same)])] == ["new"]


def test_csv_cells_cannot_run_as_formulas():
    cells = ["=1+1", "@x", "+A1|'x'!A0", "-HYPERLINK(1)", "-5%", "+84 90", "- item", "a=b",
             "+A1", "\n=1"]
    assert [studio._plain(c) for c in cells] == [
        "'=1+1", "'@x", "'+A1|'x'!A0", "'-HYPERLINK(1)", "-5%", "+84 90", "- item", "a=b",
        "'+A1", "'\n=1"]


def test_a_link_in_the_way_is_not_followed(tmp_path):
    link = tmp_path / "a.md"
    link.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValidationError, match="already exists"):
        studio.check_target(link, overwrite=False)
    studio.write_text(link, "x")
    assert not link.is_symlink() and not (tmp_path / "elsewhere").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["a.md"]


async def test_a_failed_and_a_slow_product():
    c = FakeClient(LIST_ARTIFACTS=[[artifact(4)]])
    with pytest.raises(GenerationFailedError):
        await studio.wait_product(c, NB, ART, timeout_s=10, sleep=no_sleep)
    c = FakeClient(LIST_ARTIFACTS=[[artifact(2)]])
    with pytest.raises(WaitTimeoutError) as caught:
        await studio.wait_product(c, NB, ART, timeout_s=30, sleep=no_sleep, clock=Clock())
    assert "do not make it again" in caught.value.hint
    with pytest.raises(NotFoundError):
        await studio.wait_product(c, NB, NEW, timeout_s=1e6, sleep=no_sleep, clock=Clock())


async def test_retry_and_revise_need_a_budget_and_the_right_product():
    video = artifact(4, code=3)
    video[8] = [None, None, [[], "en", None, None, 3]]
    c = FakeClient(LIST_ARTIFACTS=[[video]], RETRY_ARTIFACT=[artifact(1, code=3)])
    quote = await studio.retry_product(c, NB, ART, max_quota=None)
    assert quote["quota"]["estimated_percent"] == 63.8 and changes(c) == []
    with pytest.raises(OverBudgetError):
        await studio.retry_product(c, NB, ART, max_quota=10)
    await studio.retry_product(c, NB, ART, max_quota=70)
    assert c.params("RETRY_ARTIFACT") == [[studio.CREATE_OPTIONS, ART]]
    with pytest.raises(ValidationError, match="not a slide deck"):
        await studio.revise_pages(c, NB, ART, studio.Revision(((1, "x"),)), max_quota=1)
    done = FakeClient(LIST_ARTIFACTS=[[artifact(code=8)]], REVISE_SLIDE=[artifact(1, 8, NEW)])
    done.replies["LIST_ARTIFACTS"][0][0][16] = [0, 0, PAGES, "https://a.test/pdf"]
    with pytest.raises(ValidationError, match="only a failed"):
        await studio.retry_product(done, NB, ART, max_quota=70)
    blue = studio.Revision(((2, "blue"),))
    assert (await studio.revise_pages(done, NB, ART, blue, max_quota=1))["id"] == NEW
    assert done.params("REVISE_SLIDE") == [[studio.CREATE_OPTIONS, ART, [[[1, "blue"]]]]]
    with pytest.raises(OverBudgetError):  # two pages to draw cost twice
        await studio.revise_pages(done, NB, ART, studio.Revision(((1, "a"), (2, "b"))),
                                  max_quota=0.9)


PAGES = [[["https://a.test/1", 9, 9], "A bridge", "ONE"], [None, "A tower", "TWO"],
         [None, "A map", "THREE"]]


@pytest.mark.parametrize("revision, sent", [
    (studio.Revision(((1, "big"),)), [[[0, "big"]]]),
    (studio.Revision(deletes=(1,)), [None, None, [1, 2]]),
    (studio.Revision(adds=((2, "new"),)), [None, [["new"]], [0, 1, -1, 2]]),
    (studio.Revision(adds=((3, "end"), (0, "start"))), [None, [["start"], ["end"]],
                                                        [-1, 0, 1, 2, -1]]),
    (studio.Revision(((3, "x"),), ((3, "new"),), (1,), (3, 2)), [
        [[2, "x"]], [["new"]], [2, -1, 1]]),
])
def test_revision_params(revision, sent):
    assert studio.revision_params(revision, 3) == sent


@pytest.mark.parametrize("revision", [
    studio.Revision(), studio.Revision(((4, "x"),)), studio.Revision(((0, "x"),)),
    studio.Revision(((1, " "),)), studio.Revision(adds=((-1, "x"),)),
    studio.Revision(((1, "x"),), deletes=(0,)), studio.Revision(((1, "a"), (1, "b"))),
    studio.Revision(((1, "a"),), deletes=(1,)), studio.Revision(adds=((1, "a"),), deletes=(1,)),
    studio.Revision(deletes=(1, 2, 3)), studio.Revision(order=(1, 2)),
    studio.Revision(order=(1, 2, 3)), studio.Revision(order=(1, 1, 2)),
])
def test_a_revision_that_makes_no_sense_is_refused(revision):
    with pytest.raises(ValidationError):
        studio.revision_params(revision, 3)


async def test_a_draft_is_shown_and_approved_once():
    draft = artifact(6, code=8)
    draft += [None] * 12
    draft[30] = [[["**One**: a bridge"], ["**Two**: a tower"]]]
    c = FakeClient(LIST_ARTIFACTS=[[draft]], UPDATE_DRAFT=artifact(2, code=8), LIST_QUOTA=[
        None, QUOTA[1], None, [[6, True, 6, 2, None, 6.925]]])
    seen = await studio.wait_product(c, NB, ART, timeout_s=60, sleep=no_sleep, clock=Clock())
    assert seen["status"] == "pending_review" and len(seen["draft"]) == 2
    quote = await studio.approve_draft(c, NB, ART, max_quota=None)
    assert quote["draft"][0].startswith("**One**") and changes(c) == []
    with pytest.raises(OverBudgetError):
        await studio.approve_draft(c, NB, ART, max_quota=5)
    assert (await studio.approve_draft(c, NB, ART, max_quota=7))["status"] == "in_progress"
    await studio.approve_draft(c, NB, ART, change="add radio", max_quota=7)
    assert c.params("UPDATE_DRAFT") == [[studio.CREATE_OPTIONS, ART],
                                        [studio.CREATE_OPTIONS, ART, None, [["add radio"]]]]
    deck = artifact(3, code=8)
    deck[16] = [0, 0, PAGES, "https://a.test/pdf"]
    c.replies["LIST_ARTIFACTS"] = Turns([[draft]], [[draft]], [[deck]])  # a list that lags
    finished = await studio.approve_draft(c, NB, ART, max_quota=7, wait_s=600, sleep=no_sleep,
                                          clock=Clock())
    assert finished["status"] == "completed"
    done = FakeClient(LIST_ARTIFACTS=[[artifact(code=2)]])
    with pytest.raises(ValidationError, match="no draft"):
        await studio.approve_draft(done, NB, ART, max_quota=7)


async def test_a_comic_is_revised_at_its_own_price():
    comic = [*artifact(3, code=12), *[None] * 20]
    comic[38] = [["P", "en", 6, None, None, None, 0, 1], "T", PAGES, "https://a.test/pdf"]
    c = FakeClient(LIST_ARTIFACTS=[[comic]], REVISE_SLIDE=[artifact(1, 12, NEW)], LIST_QUOTA=[
        None, QUOTA[1], None, [[29, True, 6, 2, None, 0.6]]])
    quote = await studio.revise_pages(c, NB, ART, studio.Revision(deletes=(1,)), max_quota=None)
    assert quote["quota"]["action"] == "revise-comic" and changes(c) == []
    assert quote["quota"]["estimated_percent"] == 0.6
    new = await studio.revise_pages(c, NB, ART, studio.Revision(order=(3, 2, 1)), max_quota=1)
    assert new["kind"] == "comic" and new["revised_from"] == ART
    assert c.params("REVISE_SLIDE")[0][2] == [None, None, [2, 1, 0]]


def test_report_blocks_of_an_unknown_shape_keep_their_words():
    def text(*blocks):
        return rows.interactive_markdown([*[None] * 34, [[[list(blocks)]]]], {})

    assert text([0, 9, [[], [None, 5], "Section"]]) == "## Section\n"
    assert text([0, 9, [[[0, 9, ["a ** b ", [True, True]]], [0, 9, ["c"]]], [None, 6]]]
                ) == "### a ** b c\n"
    assert text([0, 9, [[[0, 1, [None]]], None, None, None, "kept"]]) == "kept\n"
    assert text([0, 9, [[[0, 1, ["plain"]]], None, None, []]]) == "plain\n"
    assert text([0, 9, [[[0, 1, ["b"]]], None, None, [None, None, 0, {"x": 1}, {"101": "2."}]]]
                ) == "2. b\n"
    assert text([0, 9, [[], None, None, [None, None, 0, {"102": 1}]]]) is None


def text_block(*spans, level=None, bullet=None):
    style = [None, level] if level else None
    return [0, 9, [[[0, 9, list(s)] for s in spans], style, None, bullet]]


async def test_an_interactive_report_becomes_markdown(tmp_path):
    report = artifact(3, code=11, title="Lights")
    report += [None] * 20
    report[34] = [[[[
        text_block(["Intro"], level=5), text_block(["Old "], ["towers ", [True]], ["burn"]),
        text_block(["wood"], bullet=[None, None, 0, {"101": "•"}]),
        text_block(["oil", [None, True]], bullet=[None, None, 1, {"101": "2."}]),
        [*[None] * 12, [NEW, 1]], text_block(["C_2", [*[None] * 9, 1]]),
    ]]], ["P", "en", None, 2]]
    inner = artifact(5, code=8, sid=NEW, title="More towers")
    c = FakeClient(LIST_ARTIFACTS=[[report]], GET_ARTIFACT_HTML=[inner])
    saved = await studio.download(c, NB, ART, output=tmp_path / "r.md")
    assert (tmp_path / "r.md").read_text() == (
        "# Lights\n\n## Intro\n\nOld **towers** burn\n\n- wood\n  2. *oil*\n\n"
        "> Slide deck: More towers\n\n$C_2$\n")
    assert saved["format"] == "md"
    item = (await studio.list_products(c, NB))[0]
    assert item["format"] == "executive-overview" and item["prompt"] == "P"


async def test_a_deck_can_be_saved_as_its_words(tmp_path):
    deck = artifact(3, code=8, title="Deck")
    deck[16] = [None, None, PAGES[:2], "https://a.test/pdf"]
    c = FakeClient(LIST_ARTIFACTS=[[deck]])
    await studio.download(c, NB, ART, output=tmp_path / "d.md", fmt="md")
    assert (tmp_path / "d.md").read_text() == (
        "# Deck\n\n## 1\n\nONE\n\n> A bridge\n\n## 2\n\nTWO\n\n> A tower\n")
    assert c.files == []


# --- products and downloads ----------------------------------------------------------------------


MAP = json.dumps({"name": "Root", "children": [{"name": "Leaf"}]})


async def test_old_mind_maps_are_products_too(tmp_path):
    c = FakeClient(LIST_ARTIFACTS=[[artifact()]],
                   LIST_NOTES=[[[NEW, [NEW, MAP, None, None, "Map"]]]])
    items = await studio.list_products(c, NB)
    assert [i["kind"] for i in items] == ["report", "mind-map"]
    data = await studio.download(c, NB, "Map", output=tmp_path / "m.md", fmt="md")
    assert (tmp_path / "m.md").read_text() == "# Map\n\n- Root\n  - Leaf\n"
    assert data["format"] == "md"
    with pytest.raises(ValidationError, match="no web page"):
        await studio.download(c, NB, "Map", output=tmp_path / "m.html", fmt="html")
    await studio.delete_product(c, NB, items[1])
    await studio.delete_product(c, NB, items[0])
    assert c.params("DELETE_NOTE") == [[NB, None, [NEW]]]
    assert c.params("DELETE_ARTIFACT") == [[[2], ART]]
    with pytest.raises(ValidationError, match="is a note"):
        await studio.copy_products(c, NB, ("Map",), ART)


async def test_download_refuses_a_wrong_format_an_existing_file_and_an_unfinished_product(tmp_path):
    c = FakeClient(LIST_ARTIFACTS=[[artifact()]])
    with pytest.raises(ValidationError, match="cannot be saved as pdf"):
        await studio.download(c, NB, ART, fmt="pdf")
    (tmp_path / "r.md").write_text("mine")
    with pytest.raises(ValidationError, match="already exists"):
        await studio.download(c, NB, ART, output=tmp_path / "r.md")
    assert (tmp_path / "r.md").read_text() == "mine"
    with pytest.raises(ValidationError, match="not ready"):
        await studio.download(FakeClient(LIST_ARTIFACTS=[[artifact(2)]]), NB, ART)


async def test_download_all_reports_a_failure_and_keeps_going(tmp_path):
    empty = artifact(sid=NEW, title="Empty")
    empty[7] = []
    twin = artifact(sid=S1)
    c = FakeClient(LIST_ARTIFACTS=[[empty, artifact(), twin, artifact(2, sid=S2)]])
    data = await studio.download_all(c, NB, kind=None, folder=tmp_path / "out")
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["T (22222222).md", "T.md"]
    assert [f["title"] for f in data["failed"]] == ["Empty"]


def test_file_name_is_safe():
    assert studio.file_name('a/b: "c"\n', ".md") == "a b c.md"
    assert studio.file_name("../..", ".md") == "notebooklm.md"
    assert len(studio.file_name("é" * 300, ".md").encode()) <= 183


async def test_export_returns_the_link():
    c = FakeClient(LIST_ARTIFACTS=[[artifact(), artifact(code=1, sid=NEW, title="A")]],
                   EXPORT_ARTIFACT=[["x", "https://docs.google.com/document/d/1"]])
    assert (await studio.export_product(c, NB, ART, None, None))["url"].startswith("https://docs")
    assert c.params("EXPORT_ARTIFACT") == [[None, ART, None, "T", 1]]
    with pytest.raises(ValidationError):
        await studio.export_product(c, NB, NEW, "docs", None)


# --- research ------------------------------------------------------------------------------------


def run_row(status=2, task=ART, mode=1):
    found = [["https://a.test/", "Have", "h", 1], ["https://b.test/", "New", "h", 1]]
    if mode == 5:
        found.insert(0, [None, "Report", None, 5, None, None, ["# R", 3]])
    return [task, [NB, ["q", 1], mode, [found, "Sum"], status], [1], [1700000000]]


async def test_fast_research_runs_and_deep_research_needs_a_budget():
    c = FakeClient(START_FAST_RESEARCH=[ART], START_DEEP_RESEARCH=[ART, NEW])
    assert (await studio.start_research(c, NB, "q", deep=False, drive=True, max_quota=None)
            )["id"] == ART
    assert c.params("START_FAST_RESEARCH") == [[["q", 2], None, 1, NB]]
    quote = await studio.start_research(c, NB, "q", deep=True, drive=False, max_quota=None)
    assert quote["quote_only"] and c.params("START_DEEP_RESEARCH") == []
    with pytest.raises(OverBudgetError):
        await studio.start_research(c, NB, "q", deep=True, drive=False, max_quota=1)
    begun = await studio.start_research(c, NB, "q", deep=True, drive=False, max_quota=3)
    assert begun["ids"] == [ART, NEW]
    with pytest.raises(ValidationError):
        await studio.start_research(c, NB, "q", deep=True, drive=True, max_quota=3)


async def test_wait_research_follows_either_id():
    c = FakeClient(POLL_RESEARCH=Turns(None, [[run_row(1, NEW)]], [[run_row(6, NEW)]]))
    data = await studio.wait_research(c, NB, [ART, NEW], timeout_s=1e6, sleep=no_sleep,
                                      clock=Clock())
    assert (data["id"], data["status"]) == (NEW, "completed")


async def test_import_skips_what_is_there_and_adds_the_report():
    c = FakeClient(POLL_RESEARCH=[[run_row(6, mode=5)]], IMPORT_RESEARCH=[[[[NEW], "New"]]])
    data = await studio.import_research(c, NB, None, urls=(), limit=None, report=True)
    entries = c.params("IMPORT_RESEARCH")[0][4]
    assert entries == [[None, ["Report", "# R"], None, 3, *[None] * 6, 3],
                       [None, None, ["https://b.test/", "New"], *[None] * 7, 2]]
    assert (data["count"], data["already_there"]) == (1, 1)
    with pytest.raises(ValidationError, match="not in this research"):
        await studio.import_research(c, NB, None, urls=("https://c.test/",), limit=None,
                                     report=False)
    c.sent.clear()
    await studio.import_research(c, NB, None, urls=("https://b.test/",), limit=None, report=None)
    assert [e[2] for e in c.params("IMPORT_RESEARCH")[0][4]] == [["https://b.test/", "New"]]
    nothing = await studio.import_research(c, NB, None, urls=("https://a.test/",), limit=None,
                                           report=False)
    assert nothing["count"] == 0 and len(c.params("IMPORT_RESEARCH")) == 1


def test_every_rpc_id_is_unique():
    assert len({r.value for r in Rpc}) == len(list(Rpc))
