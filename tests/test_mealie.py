import asyncio

import pytest

from smutje.mealie import Mealie, MealieError
from tests.fakes import API, PUBLIC, TOKEN, FakeMealie

URL = "https://www.chefkoch.de/rezepte/1/Auflauf.html"


def run(fake, action):
    async def go():
        mealie = Mealie(API, TOKEN, PUBLIC, transport=fake.transport())
        try:
            return await action(mealie)
        finally:
            await mealie.aclose()
    return asyncio.run(go())


def test_find_by_url():
    fake = FakeMealie()
    fake.add("auflauf", "Auflauf", org_url=URL)
    recipe = run(fake, lambda m: m.find_by_url(URL))
    assert recipe.slug == "auflauf"
    assert recipe.link == f"{PUBLIC}/g/home/r/auflauf"


def test_find_by_url_none():
    assert run(FakeMealie(), lambda m: m.find_by_url(URL)) is None


def test_find_by_kptncook_id():
    fake = FakeMealie()
    fake.add("gnocchi", "Gnocchi", extras={"kptncook_id": "abc123", "source": "kptncook"})
    assert run(fake, lambda m: m.find_by_kptncook_id("abc123")).slug == "gnocchi"
    assert run(fake, lambda m: m.find_by_kptncook_id("other")) is None


def test_import_complete():
    recipe = run(FakeMealie(), lambda m: m.import_url(URL))
    assert recipe.complete


def test_import_without_ingredients_is_incomplete():
    fake = FakeMealie()
    fake.scrape[URL] = ((), ("Kochen.",))
    recipe = run(fake, lambda m: m.import_url(URL))
    assert not recipe.has_ingredients and recipe.has_steps and not recipe.complete


def test_update_patches_fields():
    fake = FakeMealie()
    fake.add("gnocchi", "Gnocchi")
    run(fake, lambda m: m.update("gnocchi", {"prepTime": "30 Minuten"}))
    assert fake.recipes["gnocchi"]["prepTime"] == "30 Minuten"


def test_unreachable_error_has_no_token():
    fake = FakeMealie()
    fake.down = True
    with pytest.raises(MealieError) as e:
        run(fake, lambda m: m.find_by_url(URL))
    assert "not reachable" in str(e.value)
    assert TOKEN not in str(e.value)


def test_http_error_has_no_token():
    fake = FakeMealie()
    with pytest.raises(MealieError) as e:
        run(fake, lambda m: m.get("missing"))
    assert "404" in str(e.value)
    assert TOKEN not in str(e.value)
