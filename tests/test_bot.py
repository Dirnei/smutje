import asyncio
from types import SimpleNamespace

import pytest

from smutje.bot import Bot, Config

OWNER = 1111
STRANGER = 2222


class FakeImporter:
    def __init__(self):
        self.texts = []

    async def handle(self, text):
        self.texts.append(text)
        return "Imported: X"


class FakeMessage:
    def __init__(self, text=None, caption=None):
        self.text, self.caption, self.replies = text, caption, []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)


class FakeTelegram:
    def __init__(self):
        self.actions = []

    async def send_chat_action(self, chat_id, action):
        self.actions.append(chat_id)


def send(chat_id, message):
    importer = FakeImporter()
    telegram = FakeTelegram()
    update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=chat_id))
    asyncio.run(Bot(importer, frozenset({OWNER})).on_message(update, SimpleNamespace(bot=telegram)))
    return importer, telegram


def test_stranger_gets_nothing():
    message = FakeMessage("https://www.chefkoch.de/rezepte/1/x.html")
    importer, telegram = send(STRANGER, message)
    assert importer.texts == []        # neither Mealie nor kptncook is called
    assert message.replies == [] and telegram.actions == []


def test_owner_gets_a_reply():
    message = FakeMessage("https://www.chefkoch.de/rezepte/1/x.html")
    importer, _ = send(OWNER, message)
    assert importer.texts == ["https://www.chefkoch.de/rezepte/1/x.html"]
    assert message.replies == ["Imported: X"]


def test_link_in_a_caption():
    message = FakeMessage(caption="https://share.kptncook.com/a/b")
    importer, _ = send(OWNER, message)
    assert importer.texts == ["https://share.kptncook.com/a/b"]


ENV = {"TELEGRAM_BOT_TOKEN": "t", "ALLOWED_CHAT_IDS": "1111, 3333", "MEALIE_URL": "http://mealie.mealie:9000/api/",
       "MEALIE_API_TOKEN": "m", "KPTNCOOK_API_KEY": "k"}


def test_config_from_env():
    config = Config.from_env(ENV)
    assert config.allowed_chats == {1111, 3333}
    assert config.mealie_url == "http://mealie.mealie:9000/api"
    assert config.mealie_public_url == "http://mealie.mealie:9000"


def test_config_public_url():
    config = Config.from_env({**ENV, "MEALIE_PUBLIC_URL": "https://mealie.leberkas.stream"})
    assert config.mealie_public_url == "https://mealie.leberkas.stream"


def test_config_missing():
    with pytest.raises(SystemExit) as e:
        Config.from_env({k: v for k, v in ENV.items() if k != "MEALIE_API_TOKEN"})
    assert "MEALIE_API_TOKEN" in str(e.value)
