"""A fake Mealie API for the tests, modelled on Mealie v3.33.0's responses."""
import json

import httpx

TOKEN = "secret-mealie-token"
API = "http://mealie.test/api"
PUBLIC = "https://mealie.example"


class FakeMealie:
    def __init__(self):
        self.recipes = {}      # slug -> recipe JSON
        self.calls = []        # (method, path)
        self.down = False
        self.scrape = {}       # url -> (ingredients, steps) Mealie finds on that page

    def add(self, slug, name, ingredients=("1 Ei",), steps=("Kochen.",), org_url=None, extras=None):
        self.recipes[slug] = {
            "slug": slug, "name": name, "orgURL": org_url, "extras": extras or {},
            "recipeIngredient": [{"display": i, "note": i} for i in ingredients],
            "recipeInstructions": [{"text": s} for s in steps],
        }

    def transport(self):
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        path = request.url.path.removeprefix("/api")
        self.calls.append((request.method, path))
        if path == "/groups/self":
            return httpx.Response(200, json={"name": "Home", "slug": "home"})
        if request.method == "GET" and path == "/recipes":
            return httpx.Response(200, json={"items": self._filter(request.url.params["queryFilter"])})
        if request.method == "POST" and path == "/recipes/create/url":
            url = json.loads(request.content)["url"]
            ingredients, steps = self.scrape.get(url, (("1 Ei",), ("Kochen.",)))
            slug = f"recipe-{len(self.recipes) + 1}"
            self.add(slug, f"Rezept {len(self.recipes) + 1}",
                     ingredients or ("Could not detect ingredients",),
                     steps or ("Could not detect instructions",), org_url=url)
            return httpx.Response(201, json=slug)
        if path.startswith("/recipes/"):
            slug = path.removeprefix("/recipes/")
            if slug not in self.recipes:
                return httpx.Response(404, json={"detail": "not found"})
            if request.method == "PATCH":
                self.recipes[slug].update(json.loads(request.content))
            return httpx.Response(200, json=self.recipes[slug])
        return httpx.Response(404)

    def _filter(self, query):
        found = []
        for r in self.recipes.values():
            if query.startswith("orgURL"):
                if query == f'orgURL = "{r["orgURL"]}"':
                    found.append(r)
            elif query.startswith("extras.key_name"):
                oid = query.rsplit('"', 2)[-2]
                if r["extras"].get("kptncook_id") == oid:
                    found.append(r)
            else:
                raise AssertionError(f"unexpected filter {query}")
        return [{"slug": r["slug"]} for r in found]
