"""Commands, buttons and reactions, from Telegram's updates down to the fake kptncook and Mealie."""
import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest
from telegram import ReactionTypeEmoji
from telegram.error import BadRequest

from smutje.bot import COMMANDS, EXPIRED, HELP, NOT_CONNECTED, Bot
from smutje.importer import Importer
from smutje.kptn import Kptncook
from smutje.mealie import Mealie
from smutje.store import Store
from tests.fakes import API, TOKEN as MEALIE_TOKEN, PUBLIC, FakeMealie
from tests.kptn_fake import EMAIL, PASSWORD, TOKEN, FakeCli, entry, oid
from tests.test_bot import ALLOWED, GROUP, OTHER, OWNER, RECIPES, STRANGER, WIFE

API_KEY = "kptn-api-key"
THUMB, FIRE = ReactionTypeEmoji("👍"), ReactionTypeEmoji("🔥")


class World:
    """The bot with everything around it faked. `out` is what it sent, in order."""

    def __init__(self, state, **cli):
        self.state = state
        self.mealie = FakeMealie()
        self.cli = FakeCli(self.mealie, **cli)
        self.out = []
        self.deleted = []
        self.answers = []
        self.now = 0.0
        self.can_delete = self.can_send = self.can_edit = True
        self.photos = True
        self.username = "smutje_bot"
        self.last_id = 100
        self.restart()

    def restart(self, allowed=ALLOWED):
        self.store = Store(self.state)
        self.web = httpx.MockTransport(self._photo)
        self.allowed = allowed
        self.logins = {}

    def _photo(self, request):
        if request.url.host == "example.com":
            return httpx.Response(200)
        assert request.url.host == "images.kptncook.com" and request.url.params["kptnkey"] == API_KEY
        return httpx.Response(200 if self.photos else 404, content=b"jpg")

    def run(self, method, *args):
        async def go():
            mealie = Mealie(API, MEALIE_TOKEN, PUBLIC, transport=self.mealie.transport())
            async with httpx.AsyncClient(transport=self.web) as web:
                kptncook = Kptncook(API_KEY, API, MEALIE_TOKEN, runner=self.cli)
                bot = Bot(Importer(mealie, kptncook, web), self.allowed, self.store, clock=lambda: self.now)
                bot._logins = self.logins
                self.bot = bot
                await getattr(bot, method)(*args, SimpleNamespace(bot=self))
                await bot.idle()
            await mealie.aclose()
        before = len(self.out)
        asyncio.run(go())
        return self.out[before:]

    def _sent(self, text, chat, topic, markup=None, photo=None):
        self.last_id += 1
        sent = SimpleNamespace(text=text, chat=chat, chat_id=chat, topic=topic, markup=markup, photo=photo,
                               message_id=self.last_id)
        self.out.append(sent)
        return sent

    # What the bot calls on Telegram.
    async def send_chat_action(self, *args, **kwargs):
        pass

    async def send_message(self, chat, text, message_thread_id=None, reply_parameters=None,
                           reply_markup=None, **kwargs):
        if not self.can_send:
            raise BadRequest("nope")
        sent = self._sent(text, chat, message_thread_id, reply_markup)
        sent.reply_to = reply_parameters and reply_parameters.message_id
        return sent

    async def edit_message_text(self, text, chat_id, message_id, reply_markup=None, **kwargs):
        if not self.can_edit:
            raise BadRequest("message to edit not found")
        [sent] = [s for s in self.out if (s.chat, s.message_id) == (chat_id, message_id)]
        sent.history = [*getattr(sent, "history", []), sent.text]
        sent.text, sent.markup = text, reply_markup

    # What people do.
    def say(self, text, user=OWNER, chat=None, topic=None):
        chat = chat or user

        async def reply_text(text, reply_markup=None, **kwargs):
            return self._sent(text, chat, topic, reply_markup)

        async def reply_photo(photo, caption=None, **kwargs):
            return self._sent(caption, chat, topic, photo=photo)

        async def delete():
            if not self.can_delete:
                raise BadRequest("message can't be deleted")
            self.deleted.append(text)

        message = SimpleNamespace(text=text, caption=None, is_topic_message=topic is not None,
                                  message_thread_id=topic, reply_text=reply_text,
                                  reply_photo=reply_photo, delete=delete)
        return self.run("on_message", SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=user),
            effective_chat=SimpleNamespace(id=chat, type="private" if chat > 0 else "supergroup")))

    def tap(self, sent, button=0, user=OWNER):
        return self.run("on_button", self.tapped(sent, button, user))

    def tapped(self, sent, button=0, user=OWNER):
        data = sent.markup.inline_keyboard[0][button].callback_data

        async def answer(text=None):
            self.answers.append(text)

        async def edit_message_text(text):
            sent.text = text

        async def edit_message_reply_markup(markup):
            pass

        return SimpleNamespace(callback_query=SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=user), answer=answer,
            message=SimpleNamespace(chat=SimpleNamespace(id=sent.chat), message_id=sent.message_id),
            edit_message_text=edit_message_text, edit_message_reply_markup=edit_message_reply_markup))

    def react(self, message_id, chat=OWNER, old=(), new=(THUMB,)):
        return self.run("on_reaction", SimpleNamespace(message_reaction=SimpleNamespace(
            chat=SimpleNamespace(id=chat), message_id=message_id, old_reaction=old, new_reaction=new)))

    def login(self, user=OWNER, password=PASSWORD):
        self.say("/login", user)
        self.say(EMAIL, user)
        return self.say(password, user)

    def check(self):
        return self.run("check_logins")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path, favorites=[entry(1), entry(2), entry(3)],
                 today=[entry(4), entry(5)], vegetarian=[entry(6)])


# Commands

def test_help_lists_every_command(world):
    for text in ("/help", "/start", "/help@smutje_bot", "/unbekannt"):
        [reply] = world.say(text)
        assert reply.text == HELP
    assert all(f"/{name}" in HELP for name in COMMANDS)


@pytest.mark.parametrize("command", ["/start", *(f"/{name}" for name in COMMANDS)])
def test_strangers_and_other_topics_get_no_answer(world, command):
    assert world.say(command, STRANGER) == []
    assert world.say(command, OWNER, chat=GROUP, topic=OTHER) == []
    assert world.cli.calls == []


def test_commands_for_other_bots_are_ignored_in_the_group(world):
    assert world.say("/today@other_bot", chat=GROUP, topic=RECIPES) == []
    assert world.say("/roll", chat=GROUP, topic=RECIPES) == []


# Login

def test_login(world, caplog):
    caplog.set_level(logging.DEBUG)
    [reply] = world.login()
    assert "connected" in reply.text and "3 favourites" in reply.text
    assert world.deleted == [PASSWORD]
    assert world.store.token(OWNER) == TOKEN and world.store.token(WIFE) is None
    assert PASSWORD not in (world.state / "state.json").read_text() + caplog.text
    assert TOKEN not in caplog.text and EMAIL not in caplog.text


def test_wrong_password_keeps_the_earlier_login(world, caplog):
    world.login()
    [reply] = world.login(password="falsch")
    assert f"login of {OWNER} failed: " in caplog.text   # with the reason, without the secrets
    assert "falsch" not in caplog.text and EMAIL not in caplog.text
    assert reply.text.startswith("Login failed") and "falsch" not in reply.text
    assert world.deleted == [PASSWORD, "falsch"]
    assert world.store.token(OWNER) == TOKEN


def test_password_that_cannot_be_deleted(world):
    world.can_delete = False
    replies = world.login()
    assert "Please delete it yourself" in replies[0].text and "connected" in replies[1].text


def test_password_starting_with_a_slash(world):
    world.login(password="/geheim")
    assert world.deleted == ["/geheim"]


def test_login_in_the_group_asks_for_nothing(world):
    [reply] = world.say("/login", chat=GROUP, topic=RECIPES)
    assert "direct chat" in reply.text
    assert world.say(EMAIL, chat=GROUP, topic=RECIPES) == []
    assert "need" not in world.say(EMAIL)[0].text and world.cli.calls == []


def test_abandoned_login(world):
    world.say("/login")
    world.say(EMAIL)
    world.now = 601
    [reply] = world.say("hallo")
    assert reply.text.startswith("Send me a recipe link") and world.deleted == [] and world.cli.calls == []


def test_another_command_ends_the_login(world):
    world.say("/login")
    world.say("/help")
    world.say(EMAIL)
    assert world.say(PASSWORD)[0].text.startswith("Send me a recipe link")


def test_not_an_email_address(world):
    world.say("/login")
    assert "not an email" in world.say("hallo")[0].text
    assert "password" in world.say(EMAIL)[0].text


def test_logout(world):
    world.login()
    world.say("/logout")
    assert TOKEN not in (world.state / "state.json").read_text()
    assert world.say("/favorites")[0].text == NOT_CONNECTED


# Favourites

def test_favorites_preview_imports_nothing(world):
    world.login()
    world.mealie.add("da", "Schon da", extras={"kptncook_id": oid(1)})
    [preview] = world.say("/favorites")
    assert preview.text == "3 favourites, 1 already in Mealie, 2 new:\n• Gericht 2\n• Gericht 3"
    assert preview.markup and list(world.mealie.recipes) == ["da"]


def test_favorites_answers_at_once_and_does_not_block(world):
    world.login()
    original = world.cli.favorite_ids

    def look(*args):
        assert world.out[-1].text.startswith("Looking up your favourites")
        assert world.bot._tasks   # in the background
        return original(*args)
    world.cli.favorite_ids = look
    [preview] = world.say("/favorites")
    assert "3 new" in preview.text and preview.markup


def test_favorites_when_the_first_answer_is_gone(world):
    world.login()
    world.can_edit = False
    _, preview = world.say("/favorites")
    world.can_edit = True
    assert world.tap(preview)[-1].text == "Imported 3 favourites."


def test_favorites_uses_the_senders_login(world):
    world.login()
    assert world.say("/favorites", WIFE, chat=GROUP, topic=RECIPES)[0].text == NOT_CONNECTED
    [preview] = world.say("/favorites", OWNER, chat=GROUP, topic=RECIPES)
    assert preview.topic == RECIPES and "3 new" in preview.text


def test_favorites_nothing_new(world):
    world.login()
    for n in (1, 2, 3):
        world.mealie.add(f"r{n}", "x", extras={"kptncook_id": oid(n)})
    [reply] = world.say("/favorites")
    assert "Nothing to import" in reply.text and reply.markup is None


def test_no_favorites_at_all(world):
    world.cli.favorites = []
    assert "0 favourites" in world.login()[0].text
    assert "Nothing to import" in world.say("/favorites")[0].text


def test_long_preview_fits_a_message(world):
    world.login()
    world.cli.favorites = [entry(n, "Ein ziemlich langer Rezeptname " * 2) for n in range(1, 200)]
    [preview] = world.say("/favorites")
    assert len(preview.text) < 4096 and "more" in preview.text.splitlines()[-1]
    assert len(world.store.offer(OWNER, preview.message_id).favorites) == 199


def test_import(world):
    world.login()
    [preview] = world.say("/favorites")
    replies = world.tap(preview)
    assert replies[-1].text == "Imported 3 favourites."
    recipe = world.mealie.recipes["gericht-1"]
    assert recipe["recipeServings"] == 2 and recipe["totalTime"] == "30 Minuten"
    assert world.cli.calls.count("create-recipes") == 1


def test_import_after_a_restart_in_the_topic(world):
    world.login()
    [preview] = world.say("/favorites", chat=GROUP, topic=RECIPES)
    world.restart()
    assert [r.topic for r in world.tap(preview)] == [RECIPES, RECIPES]
    assert len(world.mealie.recipes) == 3


def test_some_fail(world):
    world.login()
    world.cli.unsyncable = {2: "HTTP 500"}
    [preview] = world.say("/favorites")
    assert world.tap(preview)[-1].text == "Imported 2 of 3 favourites.\nFailed: Gericht 2 (HTTP 500)"


def test_a_half_finished_recipe_is_named(world):
    world.login()
    world.cli.half = {2: "HTTP 500"}
    [preview] = world.say("/favorites")
    assert world.tap(preview)[-1].text == (
        "Imported 3 favourites.\nImported, but maybe without photos: Gericht 2 (HTTP 500)")


def test_a_sync_that_dies_reports_what_is_in_mealie(world):
    world.login()
    world.cli.sync_dies = True
    [preview] = world.say("/favorites")
    text = world.tap(preview)[-1].text
    assert text.startswith("Imported 1 of 3 favourites.") and text.count("timed out") == 2
    assert world.mealie.recipes["gericht-1"]["recipeServings"] == 2


def test_only_previewed_recipes_are_imported(world):
    world.login()
    [preview] = world.say("/favorites")
    world.cli.favorites = [entry(1), entry(2), entry(9)]
    text = world.tap(preview)[-1].text
    assert set(world.mealie.recipes) == {"gericht-1", "gericht-2"}
    assert "1 are no longer favourites" in text


def many(world, count=45):
    world.login()
    world.cli.favorites = [entry(n) for n in range(1, count + 1)]
    [preview] = world.say("/favorites")
    world.cli.loaded.clear()
    return preview


def test_import_in_batches_with_progress(world):
    progress, result = world.tap(many(world))
    assert world.cli.loaded == [20, 20, 5] and world.cli.calls.count("create-recipes") == 3
    assert progress.history[1:] == ["20 of 45 favourites done, 20 imported.",
                                    "40 of 45 favourites done, 40 imported."]
    assert progress.text == "Import finished." and progress.markup is None
    assert result.text == "Imported 45 favourites."
    assert all(r["recipeServings"] == 2 for r in world.mealie.recipes.values())


def test_a_failed_batch_does_not_stop_the_others(world):
    preview = many(world)
    world.cli.broken = {25}
    text = world.tap(preview)[-1].text
    assert text.startswith("Imported 25 of 45 favourites.") and "A batch of 20 failed" in text
    assert "HTTP 500" in text and "gericht-45" in world.mealie.recipes


def test_it_gives_up_when_every_batch_fails(world):
    preview = many(world, 200)
    world.cli.broken = set(range(1, 201))
    text = world.tap(preview)[-1].text
    assert len(world.cli.loaded) == 3 and "gave up" in text and "140 are left" in text


def test_stop_and_go_on(world):
    preview = many(world)

    async def stop():
        await world.bot.on_button(world.tapped(world.out[-1], user=WIFE), None)
        assert "someone else" in world.answers[-1]
        await world.bot.on_button(world.tapped(world.out[-1]), None)
    world.cli.during_sync = stop
    progress, result = world.tap(preview)
    assert result.text == "Imported 20 of 45 favourites.\n25 are left. Send /favorites to go on."
    assert progress.text == "Import stopped." and world.cli.loaded == [20]
    world.cli.during_sync = None
    [rest] = world.say("/favorites")
    assert rest.text.startswith("45 favourites, 20 already in Mealie, 25 new")
    assert world.tap(rest)[-1].text == "Imported 25 favourites."


def test_the_bot_answers_and_links_go_in_between(world):
    preview = many(world)
    order = []

    async def meanwhile():
        order.append("batch")
        if len(order) > 1:
            return
        message = SimpleNamespace(
            text="https://example.com/r", caption=None, is_topic_message=False,
            message_thread_id=None, reply_text=lambda text, **_: replied(text))
        chat = SimpleNamespace(id=OWNER, type="private")
        await asyncio.wait_for(world.bot.on_message(SimpleNamespace(
            effective_message=message, effective_chat=chat, effective_user=SimpleNamespace(id=OWNER)),
            SimpleNamespace(bot=world)), timeout=1)
        await world.bot.on_button(world.tapped(preview_again), None)
        assert "already running" in world.answers[-1]

    async def replied(text):
        order.append(text.split(":")[0])
    [preview_again] = world.say("/favorites")
    world.cli.during_sync = meanwhile
    world.tap(preview)
    assert order == ["batch", "Imported", "batch", "batch"]


def test_the_end_of_smutje_cuts_the_batch_short(world):
    preview = many(world)
    never = asyncio.Event

    async def end():
        asyncio.get_running_loop().call_soon(world.bot._importer.abort)
        world.bot._import.stopped = True
        await never().wait()
    world.cli.during_sync = end
    result = world.tap(preview)[-1]
    assert result.text == "Imported 1 of 45 favourites.\n44 are left. Send /favorites to go on."
    assert world.mealie.recipes["gericht-1"]["recipeServings"] == 2


def test_stop_after_a_restart(world):
    preview = many(world)
    progress = world.tap(preview)[0]
    progress.markup = SimpleNamespace(inline_keyboard=[[SimpleNamespace(callback_data="stop")]])
    world.restart()
    world.tap(progress)
    assert world.answers[-1] == "No import is running."


def test_second_tap_and_someone_else(world):
    world.login()
    [preview] = world.say("/favorites", chat=GROUP, topic=RECIPES)
    assert world.tap(preview, user=WIFE) == [] and world.mealie.recipes == {}
    assert "someone else" in world.answers[-1]
    world.tap(preview)
    world.mealie.recipes.clear()
    assert world.tap(preview) == [] and world.mealie.recipes == {}


def test_tap_in_a_chat_no_longer_configured(world):
    world.login()
    [preview] = world.say("/favorites")
    world.restart(allowed=frozenset({(WIFE, None)}))
    assert world.tap(preview) == [] and world.answers == [] and world.mealie.recipes == {}


def test_mealie_down(world):
    world.login()
    [preview] = world.say("/favorites")
    world.mealie.down = True
    assert "Mealie is not reachable" in world.say("/favorites")[0].text
    assert "Mealie is not reachable" in world.tap(preview)[-1].text


# Expired logins

def test_expired_login_is_announced_once(world):
    world.login()
    assert world.check() == []
    world.cli.valid = set()
    [notice] = world.check()
    assert (notice.chat, notice.text) == (OWNER, EXPIRED)
    world.restart()
    assert world.check() == []
    world.cli.valid = {TOKEN}
    world.login()
    world.cli.valid = set()
    assert len(world.check()) == 1


def test_expired_login_on_favorites(world):
    world.login()
    world.cli.valid = set()
    assert world.say("/favorites")[0].text == EXPIRED
    assert world.check() == []


def test_check_while_kptncook_is_down_or_without_favorites(world):
    world.login()
    world.cli.offline = True
    assert world.check() == []
    world.cli.offline, world.cli.favorites = False, []
    assert world.check() == []
    assert world.store.valid_logins() == [(OWNER, TOKEN)]


def test_undelivered_notice_is_tried_again(world):
    world.login()
    world.cli.valid = set()
    world.can_send = False
    world.check()
    world.can_send = True
    assert len(world.check()) == 1


def test_new_login_during_the_check(world):
    world.login()
    world.cli.valid = set()
    original = world.cli.favorite_ids

    def login_meanwhile(*args):
        world.store.login(OWNER, "newer")
        return original(*args)
    world.cli.favorite_ids = login_meanwhile
    assert world.check() == [] and world.store.valid_logins() == [(OWNER, "newer")]


# Recipes of the day

def test_today_needs_no_login_and_imports_nothing(world):
    world.mealie.add("da", "Schon da", extras={"kptncook_id": oid(5)})
    first, second, hint = world.say("/today")
    assert first.text == "Gericht 4\n30 min" and first.photo == b"jpg"
    assert "Already in Mealie" in second.text and "React" in hint.text
    assert list(world.mealie.recipes) == ["da"]


def test_today_without_photo(world):
    world.photos = False
    first, *_ = world.say("/today")
    assert first.photo is None and first.text.startswith("Gericht 4")
    assert world.store.offer(OWNER, first.message_id).recipe == oid(4)


def test_cover_from_elsewhere_is_not_fetched(world):
    world.cli.today = [entry(4, cover="https://kptncook.com.evil.example/x.jpg")]
    assert world.say("/today")[0].photo is None


def test_today_errors(world):
    world.cli.today = []
    assert "no recipes" in world.say("/today")[0].text
    world.cli.offline = True
    assert world.say("/today")[0].text == "That did not work: KptnCook is not reachable."


def test_preferences_are_per_person(world):
    [question] = world.say("/preferences", chat=GROUP, topic=RECIPES)
    world.tap(question, button=1, user=WIFE)
    assert not world.store.vegetarian(OWNER) and not world.store.vegetarian(WIFE)
    world.tap(question, button=1)
    world.restart()
    assert world.say("/today", chat=GROUP, topic=RECIPES)[0].text.startswith("Gericht 6")
    assert world.say("/today", WIFE, chat=GROUP, topic=RECIPES)[0].text.startswith("Gericht 4")
    world.tap(question, button=0)
    assert not world.store.vegetarian(OWNER)


# Reactions

def test_reaction_imports_the_recipe(world):
    first, *_ = world.say("/today", chat=GROUP, topic=RECIPES)
    world.restart()
    [reply] = world.react(first.message_id, GROUP)
    assert reply.text == f"Imported from KptnCook: Gericht 4\n{PUBLIC}/g/home/r/gericht-4"
    assert (reply.topic, reply.reply_to) == (RECIPES, first.message_id)
    [again] = world.react(first.message_id, GROUP, new=(FIRE,))
    assert again.text.startswith("Already in Mealie") and len(world.mealie.recipes) == 1


def test_reactions_that_import_nothing(world):
    first, _, hint = world.say("/today")
    assert world.react(first.message_id, old=(THUMB,), new=()) == []           # removed
    assert world.react(first.message_id, old=(THUMB, FIRE), new=(FIRE,)) == []
    assert world.react(hint.message_id) == [] and world.react(9999) == []      # no recipe
    world.restart(allowed=frozenset({(WIFE, None)}))
    assert world.react(first.message_id) == []                                 # not configured
    assert world.mealie.recipes == {}


def test_reaction_reports_a_failure(world):
    first, *_ = world.say("/today")
    world.mealie.down = True
    [reply] = world.react(first.message_id)
    assert "Mealie is not reachable" in reply.text and MEALIE_TOKEN not in reply.text
