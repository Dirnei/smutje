"""KptnCook recipes through the kptncook CLI (github.com/ephes/kptncook).

Every link gets its own empty KPTNCOOK_HOME: `search-by-id` saves the one recipe there, and
`sync-with-mealie` then sees only that recipe. A shared home would make every sync create all
recipes ever saved again, including ones deleted in Mealie since.
"""
import asyncio
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


class KptnError(Exception):
    """kptncook failed. The message is safe to show."""


@dataclass
class KptnRecipe:
    oid: str
    title: str
    prep_minutes: int
    cook_minutes: int


async def run_cli(args: list[str], env: dict[str, str]) -> tuple[int, str]:
    """Runs `kptncook <args>`; returns its exit code and combined output."""
    process = await asyncio.create_subprocess_exec(
        "kptncook", *args, env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=300)
    except TimeoutError:
        process.kill()
        await process.wait()
        return -1, "timed out"
    return process.returncode, out.decode("utf-8", "replace")


class Kptncook:
    def __init__(self, api_key: str, mealie_url: str, mealie_token: str, runner=run_cli):
        self._settings = {"KPTNCOOK_API_KEY": api_key, "MEALIE_URL": mealie_url,
                          "MEALIE_API_TOKEN": mealie_token}
        self._secrets = [api_key, mealie_token]
        self._runner = runner

    def session(self) -> "KptnSession":
        return KptnSession(self)


class KptnSession:
    """One link's empty kptncook home: `async with kptncook.session() as s:`."""

    def __init__(self, owner: Kptncook):
        self._owner = owner
        self._dir: tempfile.TemporaryDirectory | None = None

    async def __aenter__(self):
        self._dir = tempfile.TemporaryDirectory(prefix="kptncook-")
        return self

    async def __aexit__(self, *exc):
        self._dir.cleanup()

    @property
    def home(self) -> Path:
        return Path(self._dir.name)

    async def _run(self, *args: str) -> str:
        env = {
            # The full environment: Windows needs SYSTEMROOT and friends for sockets.
            **os.environ,
            # kptncook keeps sync locks under ~/.cache: give each run its own.
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "KPTNCOOK_HOME": str(self.home),
            **self._owner._settings,
        }
        code, output = await self._owner._runner(list(args), env)
        if code != 0:
            raise KptnError(f"kptncook {args[0]} failed: {self._last_line(output)}")
        return output

    def _last_line(self, output: str) -> str:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        text = lines[-1] if lines else "no output"
        for secret in self._owner._secrets:
            text = text.replace(secret, "***")
        return text[:300]

    async def fetch(self, link: str) -> KptnRecipe:
        """Saves the link's recipe in this session's home and returns its ID and times."""
        await self._run("search-by-id", link)
        try:
            saved = json.loads((self.home / "kptncook.json").read_text(encoding="utf-8"))
            data = saved[-1]["data"]
            return KptnRecipe(
                oid=data["_id"]["$oid"],
                title=data.get("title", ""),
                prep_minutes=int(data.get("preparationTime") or 0),
                cook_minutes=int(data.get("cookingTime") or 0),
            )
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            raise KptnError("KptnCook returned no recipe for this link") from None

    async def sync(self) -> None:
        """Creates this session's recipe in Mealie."""
        await self._run("sync-with-mealie")
