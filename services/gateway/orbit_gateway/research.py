"""Read short, query-matched passages from exact host-configured HTTPS pages."""

import json
import re
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path
from typing import Annotated

from bs4 import BeautifulSoup
from httpx2 import AsyncBaseTransport, AsyncClient
from pydantic import Field, HttpUrl

from .manifest import ReadGrants
from .server import Gateway, RiskTier, ToolArguments, ToolBinding


class PageQuery(ToolArguments):
    source: str
    query: Annotated[str, Field(min_length=1, max_length=4096)]


def excerpt(html: bytes, query: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup.select(
        "script,style,nav,footer,header,template,noscript,[hidden]"
    ):
        element.decompose()
    root = soup.find("main") or soup
    wanted = set(re.findall(r"\w+", query.casefold())) - {
        "a",
        "an",
        "and",
        "are",
        "for",
        "from",
        "in",
        "of",
        "on",
        "the",
        "to",
        "what",
        "when",
        "which",
        "is",
    }
    best = ""
    score = 0
    for block in root.select("p,li,dt,dd,tr,h1,h2,h3,h4"):
        words = block.get_text(" ", strip=True).split()
        for offset in range(0, len(words), 12):
            passage = " ".join(words[offset : offset + 24])
            matches = len(wanted.intersection(re.findall(r"\w+", passage.casefold())))
            if matches > score:
                best, score = passage, matches
    return best or None


def source_gateway(
    sources: Mapping[str, str],
    *,
    manifest: Path | None = None,
    transport: AsyncBaseTransport | None = None,
) -> Gateway:
    pages = {key: HttpUrl(value) for key, value in sources.items()}
    if not pages or any(
        not key.strip()
        or url.scheme != "https"
        or url.username
        or url.password
        or url.fragment
        for key, url in pages.items()
    ):
        raise ValueError("Expected named, host-selected HTTPS pages")

    async def read(arguments: ToolArguments) -> str:
        assert isinstance(arguments, PageQuery)
        url = pages[arguments.source]
        async with (
            AsyncClient(transport=transport, trust_env=False, timeout=8) as http,
            http.stream(
                "GET",
                str(url),
                follow_redirects=False,
                headers={"Accept": "text/html", "Accept-Encoding": "identity"},
            ) as response,
        ):
            response.raise_for_status()
            if (
                response.headers.get("content-type", "").split(";")[0].strip().lower()
                != "text/html"
                or response.headers.get("content-encoding", "identity").lower()
                != "identity"
            ):
                raise ValueError("Expected uncompressed HTML")
            content = bytearray()
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > 2_000_000:
                    raise ValueError("Page exceeds size limit")
                content.extend(chunk)
        return json.dumps(
            {"source": str(url), "excerpt": excerpt(bytes(content), arguments.query)}
        )

    tool = ToolBinding("research.page_excerpt", PageQuery, read, RiskTier.READ)
    grants = ReadGrants(
        manifest or files(__package__).joinpath("agents", "research", "agent.yaml"),
        agent="research",
        tool=tool.name,
    )
    return Gateway(
        [tool], {"research": frozenset({tool.name})}, manifest_permits=grants.permits
    )
