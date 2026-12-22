"""Finding recipe links in a message and telling KptnCook links from others."""
import re
from urllib.parse import urlsplit

import httpx

_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
# Punctuation that ends a sentence rather than a URL ("see https://x.y/z.").
_TRAILING = ".,;:!?)]}»"


def find_links(text: str) -> list[str]:
    """Every http(s) link in the text, in order, without duplicates."""
    links = []
    for match in _URL.finditer(text or ""):
        link = match.group(0).rstrip(_TRAILING)
        if link not in links:
            links.append(link)
    return links


def is_kptncook(link: str) -> bool:
    """Share links (share.kptncook.com/...) and recipe pages (app.kptncook.com/.../recipes/...)."""
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    if host == "share.kptncook.com":
        return True
    return host.endswith("kptncook.com") and "/recipes/" in parts.path


async def resolve(link: str, client: httpx.AsyncClient) -> str:
    """The address a link finally leads to, so short links and their targets count as one
    recipe. The link itself when the site cannot be reached; Mealie's import reports that."""
    try:
        response = await client.get(link, follow_redirects=True)
        return str(response.url)
    except httpx.HTTPError:
        return link
