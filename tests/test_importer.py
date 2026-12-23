import asyncio
import json
from pathlib import Path

import httpx

from smutje.importer import NO_LINK, Importer
from smutje.kptn import Kptncook
from smutje.mealie import Mealie
from tests.fakes import API, PUBLIC, TOKEN, FakeMealie

SHARE = "https://share.kptncook.com/Dh4a/9j33jf5f"
CHEFKOCH = "https://www.chefkoch.de/rezepte/1/Auflauf.html"
OID = "5f7c828f4b00007c3bb3d255"
API_KEY = "kptn-api-key"


class FakeKptncook:
    """Stands in for the kptncook CLI: search-by-id writes kptncook.json, sync-with-mealie
    creates every saved recipe in the fake Mealie that is not there yet."""

    def __init__(self, mealie: FakeMealie, prep=30, cook=0, fail=None):
        self.mealie, self.prep, self.cook, self.fail = mealie, prep, cook, fail
        self.calls = []
        self.homes = []

    async def __call__(self, args, env, timeout):
        self.calls.append(args[0])
        home = Path(env["KPTNCOOK_HOME"])
        self.homes.append(home)
        assert env["MEALIE_API_TOKEN"] == TOKEN and env["KPTNCOOK_API_KEY"] == API_KEY
        if self.fail == args[0]:
            return 1, f"Error: invalid api key {API_KEY}"
        repo = home / "kptncook.json"
        if args[0] == "search-by-id":
            saved = json.loads(repo.read_text()) if repo.exists() else []
            saved.append({"date": "2026-12-22", "data": {
                "_id": {"$oid": OID}, "title": "Crunchy Gnocchi",
                "preparationTime": self.prep, "cookingTime": self.cook}})
            repo.write_text(json.dumps(saved))
        elif args[0] == "sync-with-mealie":
            for entry in json.loads(repo.read_text()):
                oid = entry["data"]["_id"]["$oid"]
                if not any(r["extras"].get("kptncook_id") == oid for r in self.mealie.recipes.values()):
                    self.mealie.add("crunchy-gnocchi", entry["data"]["title"],
                                    steps=[f"Schritt {n}" for n in range(16)],
                                    extras={"kptncook_id": oid, "source": "kptncook"})
                    self.mealie.recipes["crunchy-gnocchi"].update(
                        prepTime=str(entry["data"]["preparationTime"]),
                        recipeYield="2 Portionen", recipeServings=0.0)
        return 0, "Created 1 recipes"


def handle(fake, text, kptn=None):
    kptn = kptn or FakeKptncook(fake)

    async def go():
        mealie = Mealie(API, TOKEN, PUBLIC, transport=fake.transport())
        web = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        try:
            importer = Importer(mealie, Kptncook(API_KEY, API, TOKEN, runner=kptn), web)
            return await importer.handle(text)
        finally:
            await mealie.aclose()
            await web.aclose()
    return asyncio.run(go())


def test_no_link():
    fake = FakeMealie()
    assert handle(fake, "Mach das mal") == NO_LINK
    assert fake.calls == []


def test_web_link_imported():
    fake = FakeMealie()
    reply = handle(fake, CHEFKOCH)
    assert reply.startswith("Imported: Rezept 1")
    assert f"{PUBLIC}/g/home/r/recipe-1" in reply


def test_web_link_without_ingredients():
    fake = FakeMealie()
    fake.scrape[CHEFKOCH] = ((), ("Kochen.",))
    reply = handle(fake, CHEFKOCH)
    assert "no ingredients on that page" in reply
    assert f"{PUBLIC}/g/home/r/recipe-1" in reply


def test_web_link_without_anything():
    fake = FakeMealie()
    fake.scrape[CHEFKOCH] = ((), ())
    assert "no ingredients and steps" in handle(fake, CHEFKOCH)


def test_web_link_already_there():
    fake = FakeMealie()
    fake.add("auflauf", "Auflauf", org_url=CHEFKOCH)
    reply = handle(fake, CHEFKOCH)
    assert reply == f"Already in Mealie: Auflauf\n{PUBLIC}/g/home/r/auflauf"
    assert ("POST", "/recipes/create/url") not in fake.calls


def test_kptncook_link_imported_with_times():
    fake = FakeMealie()
    kptn = FakeKptncook(fake, prep=25, cook=30)
    reply = handle(fake, f"Crunchy Gnocchi\n{SHARE}", kptn)
    assert reply == f"Imported from KptnCook: Crunchy Gnocchi\n{PUBLIC}/g/home/r/crunchy-gnocchi"
    recipe = fake.recipes["crunchy-gnocchi"]
    assert len(recipe["recipeInstructions"]) == 16
    assert (recipe["prepTime"], recipe["performTime"], recipe["totalTime"]) == (
        "25 Minuten", "30 Minuten", "55 Minuten")
    assert recipe["recipeServings"] == 2   # the amounts are for kptncook's "2 Portionen"


def test_kptncook_without_cooking_time():
    fake = FakeMealie()
    handle(fake, SHARE, FakeKptncook(fake, prep=30, cook=0))
    recipe = fake.recipes["crunchy-gnocchi"]
    assert recipe["prepTime"] == "30 Minuten" and recipe["totalTime"] == "30 Minuten"
    assert "performTime" not in recipe


def test_kptncook_already_there_does_not_sync():
    fake = FakeMealie()
    fake.add("gnocchi", "Gnocchi", extras={"kptncook_id": OID, "source": "kptncook"})
    kptn = FakeKptncook(fake)
    reply = handle(fake, SHARE, kptn)
    assert reply.startswith("Already in Mealie: Gnocchi")
    assert kptn.calls == ["search-by-id"]


def test_kptncook_each_link_gets_its_own_empty_home():
    fake = FakeMealie()
    kptn = FakeKptncook(fake)
    handle(fake, SHARE, kptn)
    assert all(not home.exists() for home in kptn.homes), "home is removed afterwards"
    fake.recipes.clear()  # the recipe was deleted in Mealie
    kptn2 = FakeKptncook(fake)
    handle(fake, SHARE, kptn2)
    assert kptn.homes[0] != kptn2.homes[0]


def test_kptncook_failure_hides_secrets():
    fake = FakeMealie()
    reply = handle(fake, SHARE, FakeKptncook(fake, fail="search-by-id"))
    assert reply.startswith("Import failed: kptncook search-by-id failed")
    assert API_KEY not in reply and TOKEN not in reply


def test_mealie_down():
    fake = FakeMealie()
    fake.down = True
    reply = handle(fake, CHEFKOCH)
    assert reply.startswith("Import failed: Mealie is not reachable")
    assert TOKEN not in reply


def test_two_links_two_replies():
    fake = FakeMealie()
    fake.add("auflauf", "Auflauf", org_url=CHEFKOCH)
    reply = handle(fake, f"{CHEFKOCH} {SHARE}")
    assert reply.count("\n\n") == 1
    assert "Already in Mealie: Auflauf" in reply and "Imported from KptnCook" in reply
