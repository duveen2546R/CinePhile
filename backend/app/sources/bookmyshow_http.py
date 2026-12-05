"""Browser-compatible HTTPS for BookMyShow's public pages and JSON APIs."""

from __future__ import annotations

import httpx
from curl_cffi.requests import AsyncSession, RequestsError
from urllib.parse import urlsplit


class BookMyShowTransport(httpx.AsyncBaseTransport):
    """Keep httpx's interface while using curl's Chrome TLS/HTTP2 profile.

    A session retains public visitor cookies across requests. Challenges and rate
    limits are still returned to the adapter and handled by its normal backoff.
    """

    def __init__(self, proxy_url: str | None = None):
        self._proxy_url = (proxy_url or "").strip() or None
        if self._proxy_url:
            try:
                parsed = urlsplit(self._proxy_url)
                valid = parsed.scheme in {"http", "https", "socks5", "socks5h"} and bool(parsed.hostname)
                parsed.port  # validate any supplied port
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("BOOKMYSHOW_PROXY_URL must be a valid HTTP, HTTPS or SOCKS5 proxy URL")
        self._session: AsyncSession | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._session is None:
            self._session = AsyncSession(impersonate="chrome", timeout=(10, 20), proxy=self._proxy_url)
        # curl supplies the User-Agent and compression headers matching its profile.
        headers = {k: v for k, v in request.headers.items()
                   if k not in {"user-agent", "accept-encoding", "host", "connection"}}
        try:
            response = await self._session.request(
                request.method, str(request.url), headers=headers, allow_redirects=False,
            )
        except RequestsError as exc:
            if self._proxy_url:
                # curl errors can contain the proxy URL and its credentials.
                raise httpx.RequestError("BookMyShow proxy connection failed", request=request) from None
            raise httpx.RequestError(str(exc), request=request) from exc
        return httpx.Response(
            # curl already decompresses the body; don't ask httpx to decode it again.
            response.status_code, headers=[(k, v) for k, v in response.headers.multi_items()
                                           if k.lower() not in {"content-encoding", "content-length"}],
            content=response.content, request=request,
        )

    async def aclose(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
