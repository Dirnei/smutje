"""From a message to a reply: import every link in it and say where the recipes are."""
import asyncio
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from .kptn import VEGETARIAN, Kptncook, KptnError, KptnRecipe, LoginExpired, SyncReport
from .links import find_links, is_kptncook, resolve
from .mealie import Mealie, MealieError, Recipe

log = logging.getLogger(__name__)

MESSAGE = 3500    # characters; Telegram takes 4096
BATCH = 20        # favourites read and imported at a time: more need more memory
MAX_FAILURES = 3  # batches in a row, then KptnCook or Mealie is taken to be down

NO_LINK = "Send me a recipe link, and I'll put the recipe into Mealie."


def _minutes(n: int) -> str:
    return f"{n} Minuten"


@dataclass
class DailyRecipe:
    recipe: KptnRecipe
    existing: Recipe | None   # the same recipe in Mealie


@dataclass
class Preview:
    total: int
    new: list[str]      # KptnCook IDs
    titles: list[str]   # one line for each of `new`; those that no message has room for are empty


@dataclass
class Batch:
    """What became of some favourites."""
    size: int
    existing: int = 0
    imported: int = 0
    failed: bool = False   # the batch as a whole
    problems: list[str] = field(default_factory=list)


class Importer:
    def __init__(self, mealie: Mealie, kptncook: Kptncook, web: httpx.AsyncClient):
        self._mealie = mealie
        self._kptncook = kptncook
        self._web = web  # for following redirects of recipe links
        # Whoever creates recipes holds it: two syncs would race and create a recipe twice.
        # It is fair, so links get their turn between two batches of favourites.
        self._turn = asyncio.Lock()
        self._sync: asyncio.Task | None = None
        self._aborted = False

    async def handle(self, text: str) -> str:
        links = find_links(text)
        if not links:
            return NO_LINK
        replies = []
        for link in links:
            try:
                async with self._turn:
                    replies.append(await self._one(link))
            except (MealieError, KptnError) as e:
                log.warning("import of %s failed: %s", link, e)
                replies.append(f"Import failed: {e}.\n{link}")
        return "\n\n".join(replies)

    async def import_recipe(self, oid: str) -> str:
        """Imports one KptnCook recipe by its ID."""
        try:
            async with self._turn:
                return await self._kptncook_link(oid)
        except (MealieError, KptnError) as e:
            log.warning("import of KptnCook %s failed: %s", oid, e)
            return f"Import failed: {e}."

    async def login(self, email: str, password: str) -> str:
        return await self._kptncook.login(email, password)

    async def favorite_ids(self, token: str) -> list[str]:
        async with self._kptncook.session(token) as session:
            return await session.favorite_ids()

    async def _missing(self, oids: list[str]) -> list[str]:
        """Those that are not in Mealie."""
        return [oid for oid in oids if not await self._mealie.find_by_kptncook_id(oid)]

    async def preview(self, token: str) -> Preview:
        """Which favourites are new. Reads no more recipes than a message can name."""
        oids = await self.favorite_ids(token)
        new = await self._missing(oids)
        titles: list[str] = []
        for part in _parts(new):
            if sum(map(len, titles)) > MESSAGE:
                titles += [""] * len(part)
                continue
            async with self._kptncook.session(token) as session:
                known = {r.oid: r.title for r in await session.load(part)}
            titles += [f"• {known.get(oid, 'a recipe KptnCook no longer has')}" for oid in part]
        return Preview(len(oids), new, titles)

    async def import_favorites(self, token: str, oids: list[str]) -> AsyncIterator[Batch]:
        """Imports these favourites in batches. The next batch is read only when the caller
        asks for it, so stopping is not asking."""
        current = set(await self.favorite_ids(token))
        wanted = [oid for oid in oids if oid in current]
        if gone := len(oids) - len(wanted):
            yield Batch(gone, problems=[f"{gone} are no longer favourites in KptnCook."])
        failures = 0
        for part in _parts(wanted):
            batch = Batch(len(part))
            try:
                async with self._turn:
                    await self._import_batch(token, part, batch)
            except LoginExpired:
                raise
            except (KptnError, MealieError) as e:
                log.warning("a batch of favourites failed: %s", e)
                batch.failed = True
                batch.problems.append(f"A batch of {len(part)} failed: {e}.")
            failures = failures + 1 if batch.failed else 0
            if failures == MAX_FAILURES:
                batch.problems.append(f"I gave up after {failures} failed batches in a row.")
            yield batch
            if failures == MAX_FAILURES:
                return

    async def _import_batch(self, token: str, oids: list[str], batch: Batch) -> None:
        todo = await self._missing(oids)
        batch.existing = len(oids) - len(todo)
        if not todo:
            return
        async with self._kptncook.session(token) as session:
            recipes = await session.load(todo)
            if gone := len(todo) - len(recipes):
                batch.problems.append(f"KptnCook no longer has {gone} of them.")
            if not recipes or self._aborted:
                batch.size = batch.existing + gone
                return
            self._sync = asyncio.create_task(session.sync_all())
            try:
                report = await self._sync
            except asyncio.CancelledError:
                if not self._sync.cancelled():
                    raise   # not abort(), but this task itself
                report = SyncReport({}, None)
            finally:
                self._sync = None
        # The result is read from Mealie: right even when the sync ended early.
        for found in recipes:
            recipe = await self._mealie.find_by_kptncook_id(found.oid)
            if recipe is None and self._aborted:
                batch.size -= 1   # still to do
                continue
            if recipe is None:
                batch.problems.append(f"Failed: {found.title} ({report.reason(found.oid)})")
                continue
            batch.imported += 1
            if found.oid in report.reasons:   # created, then something went wrong
                batch.problems.append(
                    f"Imported, but maybe without photos: {found.title} ({report.reasons[found.oid]})")
            try:
                await self._mealie.update(recipe.slug, {**_times(found), **_servings(recipe)})
            except MealieError as e:
                batch.problems.append(f"Imported without times and servings: {found.title} ({e})")
        log.info("imported %d of %d favourites", batch.imported, len(todo))

    def abort(self) -> None:
        """For the end of smutje: cuts the running batch short. What it has created still gets
        its times and servings."""
        self._aborted = True
        if self._sync:
            self._sync.cancel()

    async def dailies(self, vegetarian: bool) -> list[DailyRecipe]:
        async with self._kptncook.session(preferences=VEGETARIAN if vegetarian else None) as session:
            recipes = await session.dailies()
        return [DailyRecipe(r, await self._mealie.find_by_kptncook_id(r.oid)) for r in recipes]

    async def cover(self, recipe: KptnRecipe) -> bytes | None:
        if not recipe.cover_url:
            return None
        try:
            response = await self._web.get(recipe.cover_url, params={"kptnkey": self._kptncook.api_key})
            response.raise_for_status()
        except httpx.HTTPError as e:
            log.warning("no photo for KptnCook %s (%s)", recipe.oid, type(e).__name__)
            return None
        return response.content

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


def _parts(oids: list[str]) -> list[list[str]]:
    return [oids[i:i + BATCH] for i in range(0, len(oids), BATCH)]


def clip(lines: list[str], limit: int = MESSAGE) -> str:
    """The lines as one message, cut where Telegram's limit of 4096 characters comes near."""
    kept, size = [], 0
    for i, line in enumerate(lines):
        size += len(line) + 1
        if size > limit:
            kept.append(f"… and {len(lines) - i} more")
            break
        kept.append(line)
    return "\n".join(kept)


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
