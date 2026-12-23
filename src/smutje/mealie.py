"""The parts of Mealie's API smutje needs."""
from dataclasses import dataclass

import httpx

# What Mealie writes into a recipe when its URL import found nothing.
_NOT_FOUND = ("Could not detect ingredients", "Could not detect instructions")


class MealieError(Exception):
    """A failed call to Mealie. The message is safe to show: it never holds the token."""


@dataclass
class Recipe:
    slug: str
    name: str
    link: str
    has_ingredients: bool
    has_steps: bool
    yield_text: str = ""

    @property
    def complete(self) -> bool:
        return self.has_ingredients and self.has_steps


def _texts(items, *keys):
    return [next((i.get(k) for k in keys if i.get(k)), "") or "" for i in items or []]


class Mealie:
    def __init__(self, api_url: str, token: str, public_url: str,
                 transport: httpx.AsyncBaseTransport | None = None):
        # api_url: how smutje reaches the API (in the cluster: the Service).
        # public_url: Mealie's address in a browser, for the links in replies.
        self._client = httpx.AsyncClient(
            base_url=api_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0, read=180.0),  # a URL import fetches the page first
            transport=transport,
        )
        self._public_url = public_url.rstrip("/")
        self._group_slug: str | None = None

    async def aclose(self):
        await self._client.aclose()

    async def _call(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise MealieError(f"Mealie is not reachable ({type(e).__name__})") from None
        if response.status_code >= 400:
            raise MealieError(f"Mealie answered HTTP {response.status_code} to {method} {path}")
        return response

    async def _find(self, query_filter: str) -> Recipe | None:
        response = await self._call("GET", "/recipes",
                                    params={"queryFilter": query_filter, "perPage": 1})
        items = response.json().get("items") or []
        return await self.get(items[0]["slug"]) if items else None

    async def find_by_url(self, url: str) -> Recipe | None:
        return await self._find(f'orgURL = "{_quote(url)}"')

    async def find_by_kptncook_id(self, oid: str) -> Recipe | None:
        # extras.kptncook_id is not a filterable attribute; the extras table's columns are.
        return await self._find(
            f'extras.key_name = "kptncook_id" AND extras.value = "{_quote(oid)}"')

    async def import_url(self, url: str) -> Recipe:
        response = await self._call("POST", "/recipes/create/url",
                                    json={"url": url, "includeTags": True})
        return await self.get(response.json())

    async def get(self, slug: str) -> Recipe:
        data = (await self._call("GET", f"/recipes/{slug}")).json()
        ingredients = _texts(data.get("recipeIngredient"), "display", "note", "originalText")
        steps = _texts(data.get("recipeInstructions"), "text")
        return Recipe(
            slug=data["slug"],
            name=data["name"],
            link=f"{self._public_url}/g/{await self._group()}/r/{data['slug']}",
            has_ingredients=any(t and t not in _NOT_FOUND for t in ingredients),
            has_steps=any(t and t not in _NOT_FOUND for t in steps),
            yield_text=data.get("recipeYield") or "",
        )

    async def update(self, slug: str, fields: dict) -> None:
        await self._call("PATCH", f"/recipes/{slug}", json=fields)

    async def _group(self) -> str:
        if self._group_slug is None:
            self._group_slug = (await self._call("GET", "/groups/self")).json()["slug"]
        return self._group_slug


def _quote(value: str) -> str:
    # Mealie's query filter takes double-quoted strings.
    return value.replace("\\", "\\\\").replace('"', '\\"')
