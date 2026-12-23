import asyncio
import tempfile
from types import SimpleNamespace

import pytest

from smutje.bot import Bot, Config, parse_places
from smutje.store import Store

OWNER = 1111
WIFE = 3333
STRANGER = 2222
GROUP = -1001234567890
RECIPES = 42   # the recipe topic
OTHER = 7      # another topic of the same group
LINK = "https://www.chefkoch.de/rezepte/1/x.html"
ALLOWED = parse_places(f"{OWNER},{WIFE},{GROUP}:{RECIPES}")


class FakeImporter:
    def __init__(self):
        self.texts = []

    async def handle(self, text):
        self.texts.append(text)
        return "Imported: X"


class FakeMessage:
    def __init__(self, text=None, caption=None, topic=None):
        self.text, self.caption = text, caption
        self.is_topic_message = topic is not None
        self.message_thread_id = topic
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs))


class FakeTelegram:
    def __init__(self):
        self.actions = []

    async def send_chat_action(self, chat_id, action, message_thread_id=None):
        self.actions.append((chat_id, message_thread_id))


def send(chat_id, message, chat_type="private"):
    importer = FakeImporter()
    telegram = FakeTelegram()
    update = SimpleNamespace(effective_message=message,
                             effective_chat=SimpleNamespace(id=chat_id, type=chat_type))
    with tempfile.TemporaryDirectory() as state:
        bot = Bot(importer, ALLOWED, Store(state))
        asyncio.run(bot.on_message(update, SimpleNamespace(bot=telegram)))
    return importer, telegram


def test_stranger_gets_nothing():
    message = FakeMessage(LINK)
    importer, telegram = send(STRANGER, message)
    assert importer.texts == []        # neither Mealie nor kptncook is called
    assert message.replies == [] and telegram.actions == []


def test_owner_gets_a_reply():
    message = FakeMessage(LINK)
    importer, _ = send(OWNER, message)
    assert importer.texts == [LINK]
    assert message.replies[0][0] == "Imported: X"
    assert message.replies[0][1]["do_quote"] is False


def test_second_person_gets_a_reply():
    message = FakeMessage(LINK)
    importer, _ = send(WIFE, message)
    assert importer.texts == [LINK] and len(message.replies) == 1


def test_link_in_a_caption():
    message = FakeMessage(caption="https://share.kptncook.com/a/b")
    importer, _ = send(OWNER, message)
    assert importer.texts == ["https://share.kptncook.com/a/b"]


def test_text_without_link_in_direct_chat_is_answered():
    message = FakeMessage("hallo")
    importer, _ = send(OWNER, message)
    assert importer.texts == ["hallo"]      # the importer answers "send me a recipe link"
    assert len(message.replies) == 1


def test_link_in_recipe_topic_is_answered_in_that_topic():
    message = FakeMessage(LINK, topic=RECIPES)
    importer, telegram = send(GROUP, message, "supergroup")
    assert importer.texts == [LINK]
    assert telegram.actions == [(GROUP, RECIPES)]
    assert message.replies[0][1]["do_quote"] is True   # the quoted reply stays in the topic


def test_link_in_other_topic_is_ignored():
    message = FakeMessage(LINK, topic=OTHER)
    importer, telegram = send(GROUP, message, "supergroup")
    assert importer.texts == [] and message.replies == [] and telegram.actions == []


def test_link_in_general_topic_is_ignored():
    message = FakeMessage(LINK)   # General topic: no thread ID
    importer, _ = send(GROUP, message, "supergroup")
    assert importer.texts == [] and message.replies == []


def test_chatting_in_recipe_topic_gets_no_reply():
    message = FakeMessage("Das koche ich morgen!", topic=RECIPES)
    importer, telegram = send(GROUP, message, "supergroup")
    assert importer.texts == [] and message.replies == [] and telegram.actions == []


def test_parse_places():
    assert parse_places(f" {OWNER}, {GROUP}:{RECIPES} ,") == {(OWNER, None), (GROUP, RECIPES)}


ENV = {"TELEGRAM_BOT_TOKEN": "t", "ALLOWED_CHAT_IDS": "1111, -100555:42", "MEALIE_URL": "http://mealie.mealie:9000/api/",
       "MEALIE_API_TOKEN": "m", "KPTNCOOK_API_KEY": "k", "STATE_DIR": "/data"}


def test_config_from_env():
    config = Config.from_env(ENV)
    assert config.allowed == {(1111, None), (-100555, 42)}
    assert config.mealie_url == "http://mealie.mealie:9000/api"
    assert config.mealie_public_url == "http://mealie.mealie:9000"


def test_config_public_url():
    config = Config.from_env({**ENV, "MEALIE_PUBLIC_URL": "https://mealie.leberkas.stream"})
    assert config.mealie_public_url == "https://mealie.leberkas.stream"


def test_config_missing():
    with pytest.raises(SystemExit) as e:
        Config.from_env({k: v for k, v in ENV.items() if k != "MEALIE_API_TOKEN"})
    assert "MEALIE_API_TOKEN" in str(e.value)
