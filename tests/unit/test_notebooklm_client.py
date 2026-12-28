import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from aistudio._auth.session import Session
from aistudio._notebooklm import client as module
from aistudio._notebooklm.client import NotebookClient
from aistudio._notebooklm.wire import Rpc
from aistudio.exceptions import (
    AuthError,
    NetworkError,
    SchemaDriftError,
    ServerError,
    ValidationError,
)

PAGE = '<script>{"SNlM0e":"tok","FdrFJe":"-12","cfb2h":"boq"}</script>'


async def no_sleep(_seconds):
    pass


def reply(rpc, payload):
    return ")]}'\n\n9\n" + json.dumps([["wrb.fr", rpc.value, json.dumps(payload)]]) + "\n"


def connect(logged_in_profile, handler, **kwargs):
    session = Session.load(logged_in_profile())
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), cookies=module._jar(session),
                             event_hooks={"request": [module._check_redirect]})
    return NotebookClient(session, client=http, sleep=no_sleep, **kwargs)


async def test_a_call_carries_the_page_token_and_cookies(logged_in_profile):
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        posts.append(request)
        return httpx.Response(200, text=reply(Rpc.GET_NOTEBOOK, [["ok"]]))

    c = connect(logged_in_profile, handler)
    assert await c.call(Rpc.GET_NOTEBOOK, ["é", None], notebook="nb1") == [["ok"]]
    query = parse_qs(urlparse(str(posts[0].url)).query)
    assert query["source-path"] == ["/notebook/nb1"] and query["f.sid"] == ["-12"]
    assert query["authuser"] == ["1"] and query["rpcids"] == [Rpc.GET_NOTEBOOK.value]
    body = parse_qs(posts[0].content.decode())
    assert body["at"] == ["tok"]
    assert json.loads(json.loads(body["f.req"][0])[0][0][1]) == ["é", None]
    assert "SID=sid" in posts[0].headers["cookie"]


async def test_a_stale_token_is_read_again_once(logged_in_profile):
    seen = []

    def handler(request):
        seen.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        if seen.count("POST") == 2:
            return httpx.Response(400)
        return httpx.Response(200, text=reply(Rpc.LIST_NOTES, []))

    c = connect(logged_in_profile, handler)
    await c.call(Rpc.LIST_NOTES, [])
    await c.call(Rpc.LIST_NOTES, [])
    assert seen == ["GET", "POST", "POST", "GET", "POST"]


async def test_an_unclear_reply_to_a_change_says_to_look_first(logged_in_profile):
    answers = [httpx.Response(502), httpx.Response(200, text="nothing")]

    def handler(request):
        return httpx.Response(200, text=PAGE) if request.method == "GET" else answers.pop(0)

    c = connect(logged_in_profile, handler)
    for error in (ServerError, SchemaDriftError):
        with pytest.raises(error) as caught:
            await c.call(Rpc.CREATE_ARTIFACT, [])
        assert "may have been made" in caught.value.hint
    assert answers == []


async def test_a_page_that_does_not_open_is_not_a_lost_reply(logged_in_profile):
    c = connect(logged_in_profile, lambda request: httpx.Response(503))
    for work in (c.call(Rpc.CREATE_ARTIFACT, []), c.chat([])):
        with pytest.raises(ServerError) as caught:
            await work
        assert "may have been" not in (caught.value.hint or "")


async def test_a_lost_answer_points_to_the_history(logged_in_profile):
    def handler(request):
        return httpx.Response(200, text=PAGE) if request.method == "GET" else httpx.Response(502)

    with pytest.raises(ServerError) as caught:
        await connect(logged_in_profile, handler).chat([])
    assert "notebooklm history" in caught.value.hint


async def test_a_page_is_saved_only_when_one_was_asked_for(logged_in_profile, tmp_path):
    def handler(request):
        return httpx.Response(200, text="<h1>x", headers={"content-type": "text/html"})

    c = connect(logged_in_profile, handler)
    with pytest.raises(ServerError, match="web page"):
        await c.download("https://drive.google.com/x", tmp_path / "out" / "a.pdf")
    await c.download("https://drive.google.com/x", tmp_path / "out" / "a.html", page=True)
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["a.html"]


async def test_the_clients_own_connection_keeps_cookies_and_redirects_in_check(logged_in_profile):
    session = Session.load(logged_in_profile())
    session.cookies.append({"name": "OLD", "value": "x", "domain": ".google.com", "expires": 5})
    async with NotebookClient(session) as c:
        assert c._http.follow_redirects is False
        assert c._http.event_hooks["request"] == [module._check_redirect]
        jar = list(c._http.cookies.jar)
        assert jar and "OLD" not in {k.name for k in jar}
        assert {k.domain for k in jar} <= {k["domain"] for k in session.cookies}


async def test_only_reads_are_sent_again(logged_in_profile):
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        posts.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    c = connect(logged_in_profile, handler)
    with pytest.raises(NetworkError):
        await c.call(Rpc.LIST_NOTES, [], retry=True)
    assert len(posts) == 3
    posts.clear()
    with pytest.raises(NetworkError) as caught:
        await c.call(Rpc.CREATE_ARTIFACT, [])
    assert len(posts) == 1 and "may have been made" in caught.value.hint


@pytest.mark.parametrize("location, words", [
    ("https://accounts.google.com/v3/signin", "sign in again"),
    ("https://policies.google.com/region", "policies.google.com"),
])
async def test_a_redirect_away_from_the_app_is_an_auth_error(logged_in_profile, location, words):
    def handler(request):
        if request.url.host == "notebook.google.com":
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, text="<html>")

    with pytest.raises(AuthError, match=words):
        await connect(logged_in_profile, handler).call(Rpc.LIST_NOTES, [])


async def test_a_signed_out_page_is_an_auth_error(logged_in_profile):
    c = connect(logged_in_profile, lambda r: httpx.Response(200, text="<html>hi"))
    with pytest.raises(AuthError, match="signed out"):
        await c.call(Rpc.LIST_NOTES, [])


async def test_download_writes_the_whole_file_or_nothing(logged_in_profile, tmp_path):
    def handler(request):
        kind = {"/ok": "video/mp4", "/html": "text/html"}.get(request.url.path, "")
        return httpx.Response(404 if request.url.path == "/gone" else 200,
                              content=b"" if request.url.path == "/empty" else b"x" * 100,
                              headers={"content-type": kind})

    c = connect(logged_in_profile, handler)
    base = "https://lh3.googleusercontent.com"
    out = tmp_path / "new" / "a.mp4"
    assert await c.download(f"{base}/ok", out) == "video/mp4"
    assert out.read_bytes() == b"x" * 100
    for path, error in (("/html", ServerError), ("/empty", ServerError)):
        with pytest.raises(error):
            await c.download(base + path, tmp_path / "b")
    with pytest.raises(Exception, match="404"):
        await c.download(f"{base}/gone", tmp_path / "b")
    with pytest.raises(ValidationError, match="over 0 MB"):
        await c.download(f"{base}/ok", tmp_path / "b", limit=50)
    with pytest.raises(ValidationError):
        await c.download("http://lh3.googleusercontent.com/ok", tmp_path / "b")
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file() and "home" not in p.parts
                  ) == ["a.mp4"]


async def test_download_never_follows_a_link_to_another_site(logged_in_profile, tmp_path):
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://evil.test/x"})

    with pytest.raises(ValidationError, match="evil.test"):
        await connect(logged_in_profile, handler).download(
            "https://lh3.googleusercontent.com/a", tmp_path / "a")
    assert hosts == ["lh3.googleusercontent.com"]


async def test_upload_registers_then_sends_the_bytes(logged_in_profile, tmp_path):
    seen = []
    target = "https://notebook.google.com/upload/_/?upload_id=1"

    def handler(request):
        seen.append((request.headers["x-goog-upload-command"], request.read()))
        return httpx.Response(200, headers={"x-goog-upload-url": target})

    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")
    c = connect(logged_in_profile, handler)
    await c.upload(path, notebook="nb", source_id="s", filename="a.pdf",
                   content_type="application/pdf")
    assert seen[0][0] == "start" and json.loads(seen[0][1]) == {
        "PROJECT_ID": "nb", "SOURCE_NAME": "a.pdf", "SOURCE_ID": "s"}
    assert seen[1] == ("upload, finalize", b"%PDF")
    target = "https://evil.test/"
    with pytest.raises(SchemaDriftError):
        await c.upload(path, notebook="nb", source_id="s", filename="a", content_type="x")


def refused(request, status):
    rpc = parse_qs(urlparse(str(request.url)).query)["rpcids"][0]
    return ")]}'\n\n9\n" + json.dumps([["wrb.fr", rpc, None, None, None, [status]]]) + "\n"


def signed_out(request):
    return httpx.Response(200, text=refused(request, 16))


async def test_a_session_that_google_renewed_is_opened_again(logged_in_profile):
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        posts.append(request)
        return signed_out(request) if len(posts) == 1 else httpx.Response(
            200, text=reply(Rpc.LIST_NOTES, ["ok"]))

    c = connect(logged_in_profile, handler)
    assert await c.call(Rpc.LIST_NOTES, []) == ["ok"]
    assert len(posts) == 2


async def test_cookies_saved_since_are_used_and_the_retries_end(logged_in_profile):
    posts, loads = [], []
    profile = logged_in_profile()

    def reload():
        loads.append(1)
        return Session.load(profile)

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        posts.append(request)
        return signed_out(request)

    c = connect(logged_in_profile, handler, reload=reload)
    with pytest.raises(AuthError):
        await c.call(Rpc.LIST_NOTES, [])
    assert len(posts) == 3 and loads == [1]


async def test_only_a_lost_sign_in_is_tried_again(logged_in_profile):
    """Status 7 and HTTP 403 mean "not allowed": a paid change is not sent over and over."""
    profile = logged_in_profile()
    for answer, sends in (
            (lambda r: httpx.Response(200, text=refused(r, 7)), 1),
            (lambda r: httpx.Response(403), 2)):  # the second with a fresh page token
        posts = []

        def handler(request, answer=answer, posts=posts):
            if request.method == "GET":
                return httpx.Response(200, text=PAGE)
            posts.append(request)
            return answer(request)

        c = connect(logged_in_profile, handler, reload=lambda: Session.load(profile))
        with pytest.raises(AuthError):
            await c.call(Rpc.CREATE_ARTIFACT, [])
        assert len(posts) == sends


async def test_a_page_that_opens_signed_out_goes_straight_to_the_saved_cookies(logged_in_profile):
    pages, posts, loads = [], [], []
    profile = logged_in_profile()

    def reload():
        loads.append(1)
        return Session.load(profile)

    def handler(request):
        if request.method == "GET":
            pages.append(request)
            return httpx.Response(200, text="<html></html>" if len(pages) == 1 else PAGE)
        posts.append(request)
        return signed_out(request)

    c = connect(logged_in_profile, handler, reload=reload)
    with pytest.raises(AuthError):
        await c.call(Rpc.CREATE_ARTIFACT, [])
    assert (len(pages), len(posts), loads) == (2, 1, [1])
