"""A fake kptncook CLI (and batch_cli) with accounts, favourites and recipes of the day. Its messages are the
ones kptncook 0.0.44 prints."""
import json
from pathlib import Path

TOKEN = "kptn-user-token"
PASSWORD = "geh 'eim\" $HOME %PATH%"
EMAIL = "ich@example.com"


def oid(n: int) -> str:
    return f"{n:024x}"


def entry(n: int, title: str | None = None, cover="https://images.kptncook.com/x.jpg") -> dict:
    return {"date": "2026-12-23", "data": {
        "_id": {"$oid": oid(n)}, "title": title or f"Gericht {n}", "preparationTime": 20, "cookingTime": 10,
        "imageList": [{"type": "favorite", "url": "https://images.kptncook.com/f.jpg"},
                      {"type": "cover", "url": cover}]}}


class FakeCli:
    def __init__(self, mealie=None, favorites=(), today=(), vegetarian=()):
        self.mealie = mealie
        self.favorites, self.today, self.vegetarian = list(favorites), list(today), list(vegetarian)
        self.valid = {TOKEN}
        self.offline = False
        self.unsyncable = {}      # recipe number -> reason
        self.sync_dies = False    # the sync stops after its first recipe
        self.half = {}            # recipe number -> what went wrong after it was created
        self.broken = set()       # recipe numbers whose batch cannot be read
        self.during_sync = None   # awaited after the first recipe of a sync
        self.loaded = []          # how many recipes each batch read
        self.calls = []

    async def __call__(self, args, env, timeout):
        self.calls.append(args[0])
        home = Path(env["KPTNCOOK_HOME"])
        assert PASSWORD not in " ".join(args)
        if self.offline and args[0] not in ("sync-with-mealie", "create-recipes"):
            return 1, "Request failed: connection error\n"
        if args[0] == "create-recipes" and self.during_sync:
            self.sync_dies = True
            self.sync_with_mealie(home, env, args[1:])
            self.sync_dies = False
            await self.during_sync()
        return getattr(self, args[0].replace("-", "_"))(home, env, args[1:])

    def kptncook_access_token(self, home, env, _):
        assert env["KPTNCOOK_PASSWORD_COMMAND"] == "printenv SMUTJE_KPTN_PASSWORD"
        if env["SMUTJE_KPTN_EMAIL"] != EMAIL:
            return 1, "HTTP 404 while getting access token\n"
        if (env["SMUTJE_KPTN_EMAIL"], env["SMUTJE_KPTN_PASSWORD"]) != (EMAIL, PASSWORD):
            return 1, "Login failed (HTTP 401). Check your email/password and make sure ...\n"
        (home / ".env").write_text(f"KPTNCOOK_ACCESS_TOKEN='{TOKEN}'\n")
        return 0, "Access token retrieved successfully.\n"

    def favorite_ids(self, home, env, _):
        if env.get("KPTNCOOK_ACCESS_TOKEN") not in self.valid:
            return 1, "HTTP 401 while fetching favorites\n"
        ids = [e["data"]["_id"]["$oid"] for e in self.favorites]
        (home / "favorites.json").write_text(json.dumps(ids), encoding="utf-8")
        return 0, ""

    def save_recipes(self, home, env, oids):
        self.loaded.append(len(oids))
        if self.broken & {int(o, 16) for o in oids}:
            return 1, "HTTP 500 while resolving recipes\n"
        found = [e for e in self.favorites if e["data"]["_id"]["$oid"] in oids]
        if found:
            self._save(home, found)
        return 0, ""

    def dailies(self, home, env, args):
        assert args == ["--save"]
        recipes = self.vegetarian if env.get("KPTNCOOK_PREFERENCES") == "rt:diet_vegetarian," else self.today
        if not recipes:
            return 0, "No recipes found.\n"
        self._save(home, recipes)
        return 0, "Saved\n"

    def search_by_id(self, home, env, args):
        everything = [*self.favorites, *self.today, *self.vegetarian]
        self._save(home, [e for e in everything if e["data"]["_id"]["$oid"] == args[0]][:1])
        return 0, "Added\n"

    def sync_with_mealie(self, home, env, _):
        failed = []
        for e in json.loads((home / "kptncook.json").read_text(encoding="utf-8")):
            data = e["data"]
            number = int(data["_id"]["$oid"], 16)
            if number in self.unsyncable:
                failed.append(f"- {data['title']} ({data['_id']['$oid']}): {self.unsyncable[number]}")
                continue
            if data["_id"]["$oid"] in [r["extras"].get("kptncook_id") for r in self.mealie.recipes.values()]:
                continue
            self.mealie.add(f"gericht-{number}", data["title"], extras={"kptncook_id": data["_id"]["$oid"]})
            self.mealie.recipes[f"gericht-{number}"]["recipeYield"] = "2 Portionen"
            if number in self.half:
                failed.append(f"- {data['title']} ({data['_id']['$oid']}): {self.half[number]}")
            if self.sync_dies:
                return -1, "timed out"
        if failed:
            return 1, "\n".join([f"Failed to sync {len(failed)} recipes:", *failed])
        return 0, "Created recipes\n"

    create_recipes = sync_with_mealie

    @staticmethod
    def _save(home, recipes):
        (home / "kptncook.json").write_text(json.dumps(recipes), encoding="utf-8")
