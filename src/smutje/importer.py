"""From a message to a reply: import every link in it and say where the recipes are."""
import logging
import re

import httpx

from .kptn import Kptncook, KptnError, KptnRecipe
from .links import find_links, is_kptncook, resolve
from .mealie import Mealie, MealieError, Recipe

log = logging.getLogger(__name__)

NO_LINK = "Send me a recipe link, and I'll put the recipe into Mealie."


def _minutes(n: int) -> str:
    return f"{n} Minuten"


class Importer:
    def __init__(self, mealie: Mealie, kptncook: Kptncook, web: httpx.AsyncClient):
        self._mealie = mealie
        self._kptncook = kptncook
        self._web = web  # for following redirects of recipe links

    async def handle(self, text: str) -> str:
        links = find_links(text)
        if not links:
            return NO_LINK
        replies = []
        for link in links:
            try:
                replies.append(await self._one(link))
            except (MealieError, KptnError) as e:
                log.warning("import of %s failed: %s", link, e)
                replies.append(f"Import failed: {e}.\n{link}")
        return "\n\n".join(replies)

    async def _one(self, link: str) -> str:
        if is_kptncook(link):
            return await self._kptncook_link(link)
        return await self._web_link(link)

    async def _web_link(self, link: str) -> str:
        url = await resolve(link, self._web)
        existing = await self._mealie.find_by_url(url)
        if existing:
            return _already(existing)
        recipe = await self._mealie.import_url(url)
        log.info("imported %s as %s", url, recipe.slug)
        if recipe.complete:
            return f"Imported: {recipe.name}\n{recipe.link}"
        missing = " and ".join(
            what for what, ok in (("ingredients", recipe.has_ingredients),
                                  ("steps", recipe.has_steps)) if not ok)
        return (f"Imported, but Mealie found no {missing} on that page. "
                f"Fill them in by hand:\n{recipe.link}")

    async def _kptncook_link(self, link: str) -> str:
        async with self._kptncook.session() as session:
            found = await session.fetch(link)
            existing = await self._mealie.find_by_kptncook_id(found.oid)
            if existing:
                return _already(existing)
            await session.sync()
        recipe = await self._mealie.find_by_kptncook_id(found.oid)
        if recipe is None:
            raise KptnError("kptncook finished, but the recipe is not in Mealie")
        await self._mealie.update(recipe.slug, {**_times(found), **_servings(recipe)})
        log.info("imported KptnCook %s as %s", found.oid, recipe.slug)
        return f"Imported from KptnCook: {recipe.name}\n{recipe.link}"


def _already(recipe: Recipe) -> str:
    return f"Already in Mealie: {recipe.name}\n{recipe.link}"


def _servings(recipe: Recipe) -> dict:
    # kptncook scales the amounts to N servings and says so only as text ("2 Portionen");
    # Mealie's servings stay 0, which it shows as 1 and scales from.
    match = re.match(r"\s*(\d+)", recipe.yield_text)
    return {"recipeServings": int(match.group(1))} if match else {}


def _times(found: KptnRecipe) -> dict:
    # kptncook writes prepTime as a bare number and leaves the others empty.
    fields = {}
    if found.prep_minutes:
        fields["prepTime"] = _minutes(found.prep_minutes)
    if found.cook_minutes:
        fields["performTime"] = _minutes(found.cook_minutes)
    total = found.prep_minutes + found.cook_minutes
    if total:
        fields["totalTime"] = _minutes(total)
    return fields
