"""Browser-compatible HTTPS for BookMyShow's public pages and JSON APIs."""

from __future__ import annotations

import httpx
from curl_cffi.requests import AsyncSession, RequestsError


class BookMyShowTransport(httpx.AsyncBaseTransport):
    """Keep httpx's interface while using curl's Chrome TLS/HTTP2 profile.

    A session retains public visitor cookies across requests. Challenges and rate
    limits are still returned to the adapter and handled by its normal backoff.
    """

    def __init__(self, proxy: str | None = None):
        self._session: AsyncSession | None = None
        self.proxy = (proxy or "").strip() or None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._session is None:
            kwargs = {"proxy": self.proxy} if self.proxy else {}
            self._session = AsyncSession(impersonate="chrome", timeout=(10, 20), **kwargs)
        # curl supplies the User-Agent and compression headers matching its profile.
        headers = {k: v for k, v in request.headers.items()
                   if k not in {"user-agent", "accept-encoding", "host", "connection", "content-length"}}
        body = await request.aread()  # POST bodies (the seat map's form) must reach curl too
        try:
            response = await self._session.request(
                request.method, str(request.url), headers=headers, allow_redirects=False,
                **({"data": body} if body else {}),
            )
        except RequestsError as exc:
            # curl's message can quote the proxy URL, password included: never pass it on.
            msg = str(exc).replace(self.proxy, "<proxy>") if self.proxy else str(exc)
            raise httpx.RequestError(msg, request=request) from None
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
