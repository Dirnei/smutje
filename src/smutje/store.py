"""What smutje remembers: KptnCook logins, preferences, and which of its messages offers what.

One small JSON file. Only one smutje runs at a time, so nothing else writes it.
"""
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

OFFER_SECONDS = 31 * 24 * 3600   # offers work for at least 30 days


@dataclass
class Offer:
    """What a message of the bot offers: one recipe, or a person's new favourites."""
    topic: int | None = None
    recipe: str | None = None                          # KptnCook ID
    user: int | None = None                            # whose favourites
    favorites: list[str] = field(default_factory=list)  # KptnCook IDs
    made: float = 0.0


class Store:
    def __init__(self, directory: str | Path, now=time.time):
        self._path = Path(directory) / "state.json"
        self._now = now
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        self._users: dict[str, dict] = data.get("users", {})
        self._offers: dict[str, dict] = data.get("offers", {})
        self._save()   # an unwritable directory shows at the start, not at the first login

    def _save(self) -> None:
        oldest = self._now() - OFFER_SECONDS
        self._offers = {k: o for k, o in self._offers.items() if o["made"] >= oldest}
        # mkstemp creates the file with mode 0600; the rename keeps it.
        handle, name = tempfile.mkstemp(dir=self._path.parent, prefix=".state-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                json.dump({"users": self._users, "offers": self._offers}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self._path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    def _user(self, user: int) -> dict:
        return self._users.get(str(user), {})

    def token(self, user: int) -> str | None:
        return self._user(user).get("token")

    def login(self, user: int, token: str) -> None:
        self._users.setdefault(str(user), {}).update(token=token, expired=False)
        self._save()

    def logout(self, user: int) -> bool:
        entry = self._user(user)
        entry.pop("expired", None)
        had_token = entry.pop("token", None) is not None
        self._save()
        return had_token

    def expire(self, user: int, token: str) -> None:
        """Notes that the person was told about it. Not when they have logged in again since."""
        if self.token(user) == token:
            self._users[str(user)]["expired"] = True
            self._save()

    def valid_logins(self) -> list[tuple[int, str]]:
        """Every login not known to be expired."""
        return [(int(user), entry["token"]) for user, entry in self._users.items()
                if entry.get("token") and not entry.get("expired")]

    def vegetarian(self, user: int) -> bool:
        return self._user(user).get("vegetarian", False)

    def set_vegetarian(self, user: int, value: bool) -> None:
        self._users.setdefault(str(user), {})["vegetarian"] = value
        self._save()

    def offer(self, chat: int, message: int) -> Offer | None:
        entry = self._offers.get(f"{chat}:{message}")
        return Offer(**entry) if entry else None

    def add_offer(self, chat: int, message: int, offer: Offer) -> None:
        self._offers[f"{chat}:{message}"] = {**asdict(offer), "made": self._now()}
        self._save()

    def drop_offer(self, chat: int, message: int) -> None:
        if self._offers.pop(f"{chat}:{message}", None):
            self._save()
