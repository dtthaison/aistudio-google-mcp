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
