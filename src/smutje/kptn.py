"""KptnCook recipes through the kptncook CLI (github.com/ephes/kptncook).

Every import gets its own empty KPTNCOOK_HOME: kptncook saves the wanted recipes there, and
`sync-with-mealie` then sees only those. A shared home would make every sync create all
recipes ever saved again, including ones deleted in Mealie since.
"""
import asyncio
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

VEGETARIAN = "rt:diet_vegetarian,"

_TIMEOUT = 300
_BATCH_TIMEOUT = 600   # a stuck batch must not hold up the others for long
_OWN_COMMANDS = ("favorite-ids", "save-recipes", "create-recipes")   # see batch_cli


class KptnError(Exception):
    """kptncook failed. The message is safe to show."""


class LoginExpired(KptnError):
    """KptnCook does not accept the person's token any more."""


@dataclass
class KptnRecipe:
    oid: str
    title: str
    prep_minutes: int
    cook_minutes: int
    cover_url: str | None = None


async def run_cli(args: list[str], env: dict[str, str], timeout: float) -> tuple[int, str]:
    """Runs `kptncook <args>`; returns its exit code and combined output."""
    program = [sys.executable, "-m", "smutje.batch_cli"] if args[0] in _OWN_COMMANDS else ["kptncook"]
    process = await asyncio.create_subprocess_exec(
        *program, *args, env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        return -1, "timed out"
    except asyncio.CancelledError:
        process.kill()
        await process.wait()
        raise
    if process.returncode < 0:
        # It could say nothing itself. 9 without us is Linux ending it for lack of memory.
        return process.returncode, f"stopped by signal {-process.returncode}" + (
            ", probably out of memory" if process.returncode == -9 else "")
    return process.returncode, out.decode("utf-8", "replace")


class Kptncook:
    def __init__(self, api_key: str, mealie_url: str, mealie_token: str, runner=run_cli):
        self.api_key = api_key
        self._settings = {"KPTNCOOK_API_KEY": api_key, "MEALIE_URL": mealie_url,
                          "MEALIE_API_TOKEN": mealie_token}
        self._secrets = [api_key, mealie_token]
        self._runner = runner

    def session(self, token: str | None = None, preferences: str | None = None) -> "KptnSession":
        """token: a person's KptnCook login, for their favourites."""
        env = {}
        if token:
            env["KPTNCOOK_ACCESS_TOKEN"] = token
        if preferences:
            env["KPTNCOOK_PREFERENCES"] = preferences
        return KptnSession(self, env, [token] if token else [])

    async def login(self, email: str, password: str) -> str:
        """A token for this KptnCook account. The password reaches kptncook only through the
        environment of this one process: not its arguments, not a file."""
        env = {"SMUTJE_KPTN_EMAIL": email, "SMUTJE_KPTN_PASSWORD": password,
               "KPTNCOOK_USERNAME_COMMAND": "printenv SMUTJE_KPTN_EMAIL",
               "KPTNCOOK_PASSWORD_COMMAND": "printenv SMUTJE_KPTN_PASSWORD"}
        async with KptnSession(self, env, [password, email]) as session:
            code, output = await session.call("kptncook-access-token")
            # 401: wrong password. 404: KptnCook knows no such account.
            if "Login failed (HTTP 401)" in output or "HTTP 404 while getting access token" in output:
                raise KptnError("KptnCook does not accept this email and password")
            if code != 0:
                raise session.error("kptncook-access-token", output)
            token = dotenv_values(session.home / ".env", interpolate=False).get(
                "KPTNCOOK_ACCESS_TOKEN")
        if not token:
            raise KptnError("KptnCook returned no login")
        return token


class KptnSession:
    """An empty kptncook home: `async with kptncook.session() as s:`."""

    def __init__(self, owner: Kptncook, env: dict[str, str], secrets: list[str]):
        self._owner = owner
        self._env = env
        self._secrets = [*owner._secrets, *secrets]
        self._dir: tempfile.TemporaryDirectory | None = None

    async def __aenter__(self):
        self._dir = tempfile.TemporaryDirectory(prefix="kptncook-")
        return self

    async def __aexit__(self, *exc):
        self._dir.cleanup()

    @property
    def home(self) -> Path:
        return Path(self._dir.name)

    async def call(self, *args: str, timeout: float = _TIMEOUT) -> tuple[int, str]:
        env = {
            # The full environment: Windows needs SYSTEMROOT and friends for sockets.
            **os.environ,
            # kptncook keeps sync locks under ~/.cache: give each run its own.
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "KPTNCOOK_HOME": str(self.home),
            "COLUMNS": "1000",   # keeps messages on one line
            **self._owner._settings,
            **self._env,
        }
        return await self._owner._runner(list(args), env, timeout)

    async def _run(self, *args: str) -> str:
        code, output = await self.call(*args)
        if code != 0:
            raise self.error(args[0], output)
        return output

    def error(self, command: str, output: str) -> KptnError:
        if "Request failed: " in output:
            return KptnError(("Mealie" if command in ("sync-with-mealie", "create-recipes") else "KptnCook") + " is not reachable")
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        return KptnError(f"kptncook {command} failed: {self._mask(lines[-1] if lines else 'no output')}")

    def _mask(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text[:300]

    @property
    def _repository(self) -> Path:
        return self.home / "kptncook.json"

    def _saved(self) -> list[KptnRecipe]:
        entries = json.loads(self._repository.read_text(encoding="utf-8"))
        return [_recipe(entry["data"]) for entry in entries]

    async def fetch(self, link: str) -> KptnRecipe:
        """Saves the recipe of a link or KptnCook ID in this session's home."""
        await self._run("search-by-id", link)
        try:
            return self._saved()[-1]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            raise KptnError("KptnCook returned no recipe for this link") from None

    async def favorite_ids(self) -> list[str]:
        """The KptnCook IDs of all favourites of the session's login."""
        code, output = await self.call("favorite-ids")
        if code != 0:
            if "HTTP 401 while" in output:
                raise LoginExpired("the KptnCook login has expired")
            raise self.error("favorite-ids", output)
        try:
            return json.loads((self.home / "favorites.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise KptnError("KptnCook returned favourites smutje cannot read") from None

    async def load(self, oids: list[str]) -> list[KptnRecipe]:
        """Saves these recipes in this session's home. KptnCook leaves out those it no longer has."""
        await self._run("save-recipes", *oids)
        return self._list() if self._repository.exists() else []

    async def dailies(self) -> list[KptnRecipe]:
        """KptnCook's recipes of the day, for the session's preferences."""
        await self._run("dailies", "--save")
        return self._list() if self._repository.exists() else []

    def _list(self) -> list[KptnRecipe]:
        try:
            return self._saved()
        except (OSError, ValueError, KeyError, TypeError):
            raise KptnError("KptnCook returned recipes smutje cannot read") from None

    async def sync(self) -> None:
        """Creates this session's recipe in Mealie."""
        await self._run("sync-with-mealie")

    async def sync_all(self) -> "SyncReport":
        """Creates this session's recipes in Mealie, without looking for duplicates. A failed one
        does not stop the others, so the caller has to look in Mealie which of them are there."""
        code, output = await self.call("create-recipes", timeout=_BATCH_TIMEOUT)
        reasons = {oid: self._mask(reason.strip())
                   for oid, reason in re.findall(r"^- .*\(([0-9a-fA-F]{24})\): (.*)$", output, re.M)}
        return SyncReport(reasons, None if code == 0 else str(self.error("create-recipes", output)))


@dataclass
class SyncReport:
    reasons: dict[str, str]   # KptnCook ID -> why it failed
    error: str | None         # why the sync as a whole did not end well

    def reason(self, oid: str) -> str:
        return self.reasons.get(oid) or self.error or "kptncook gave no reason"


def _recipe(data: dict) -> KptnRecipe:
    covers = [i.get("url") for i in data.get("imageList") or [] if i.get("type") == "cover"]
    return KptnRecipe(
        oid=data["_id"]["$oid"],
        title=data.get("title") or "",
        prep_minutes=int(data.get("preparationTime") or 0),
        cook_minutes=int(data.get("cookingTime") or 0),
        cover_url=next((url for url in covers if url and _is_kptncook_https(url)), None),
    )


def _is_kptncook_https(url: str) -> bool:
    # Covers are fetched with the API key, which only KptnCook may see.
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").endswith(".kptncook.com")
