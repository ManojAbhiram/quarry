import httpx
import pytest
import requests

from app.services import scraper


class AsyncChunks(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.closed = False
        self.read = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


async def test_scraper_skips_redirect_body_and_stops_streaming_at_byte_limit(monkeypatch):
    redirect = AsyncChunks(b"redirect body")
    large = AsyncChunks(b"<p>Hello", b" world!</p>", b"not needed")
    monkeypatch.setattr(scraper.settings, "MAX_SCRAPE_RESPONSE_BYTES", 16, raising=False)

    async def throttle(url):
        pass

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(302, headers={"location": "/next"}, stream=redirect)
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=large)

    monkeypatch.setattr(scraper, "_wait_for_domain", throttle)
    monkeypatch.setattr(scraper, "GuardedAsyncClient", lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), **kw
    ))
    assert await scraper.scrape_url_with_discovery("https://example.com/") == ("", {})
    assert redirect.read == 0 and redirect.closed
    assert large.read == 2 and large.closed


@pytest.mark.parametrize("entrypoint, empty", [(scraper.scrape_url, ""), (scraper.scrape_directory_links, [])])
def test_sync_scrapers_stream_and_close_large_response(monkeypatch, entrypoint, empty):
    from app.core import url_guard

    reads = []
    closed = []
    monkeypatch.setattr(scraper.settings, "MAX_SCRAPE_RESPONSE_BYTES", 16, raising=False)
    monkeypatch.setattr(url_guard, "resolve_public", lambda *_: ["8.8.8.8"])

    class Response(requests.Response):
        status_code = 200

        def iter_content(self, chunk_size):
            for chunk in [b"<p>Hello", b" world!</p>", b"not needed"]:
                reads.append(chunk)
                yield chunk

        def close(self):
            closed.append(True)

    def get(session, url, **kwargs):
        response = Response()
        response.status_code = 200
        if not kwargs.get("stream"):
            response._content = b'<a href="https://elsewhere.example">Hello world!</a>'
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    assert entrypoint("https://example.com/") == empty
    assert len(reads) == 2
    assert closed == [True]
