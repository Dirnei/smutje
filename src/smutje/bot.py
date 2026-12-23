"""The Telegram side: long polling, only configured chats, one message at a time. Imports run
beside that, so the bot keeps answering."""
import asyncio
import contextlib
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import time as time_of_day
from zoneinfo import ZoneInfo

import httpx
from telegram import (Chat, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions,
                      ReplyParameters, Update)
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import (Application, CallbackQueryHandler, ContextTypes, MessageHandler,
                          MessageReactionHandler, filters)
from telegram.request import HTTPXRequest

from .importer import Importer, clip
from .kptn import Kptncook, KptnError, LoginExpired
from .links import find_links
from .mealie import Mealie, MealieError
from .store import Offer, Store

log = logging.getLogger("smutje")


COMMANDS = {
    "today": "KptnCook's recipes of the day; react to one to import it",
    "preferences": "All or only vegetarian recipes of the day",
    "favorites": "Import your KptnCook favourites",
    "login": "Connect your KptnCook account, for your favourites",
    "logout": "Disconnect your KptnCook account",
    "help": "What I can do",
}
HELP = "\n".join(["Send me a recipe link, and I'll put the recipe into Mealie.", "",
                  *(f"/{name} - {text}" for name, text in COMMANDS.items())])
EXPIRED = "Your KptnCook login has expired. Send /login in our direct chat to connect again."
NOT_CONNECTED = "Your KptnCook account is not connected. Send /login in our direct chat first."

LOGIN_SECONDS = 600
CHECK_TIME = time_of_day(10, 0, tzinfo=ZoneInfo("Europe/Berlin"))

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


# Where smutje may act: (chat ID, None) for a whole chat, (group ID, topic ID) for one topic.
Place = tuple[int, int | None]


def parse_places(value: str) -> frozenset[Place]:
    """`ALLOWED_CHAT_IDS`: comma-separated `<chat>` or `<group>:<topic>` entries."""
    places = set()
    for entry in value.replace(" ", "").split(","):
        if not entry:
            continue
        chat, _, topic = entry.partition(":")
        places.add((int(chat), int(topic) if topic else None))
    return frozenset(places)


@dataclass
class Config:
    telegram_token: str
    allowed: frozenset[Place]
    mealie_url: str          # the API, e.g. http://mealie.mealie:9000/api
    mealie_public_url: str   # Mealie in a browser, for the links in replies
    mealie_token: str
    kptncook_api_key: str
    state_dir: str

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        missing = [name for name in ("TELEGRAM_BOT_TOKEN", "ALLOWED_CHAT_IDS", "MEALIE_URL",
                                     "MEALIE_API_TOKEN", "KPTNCOOK_API_KEY", "STATE_DIR") if not env.get(name)]
        if missing:
            raise SystemExit(f"missing environment variables: {', '.join(missing)}")
        mealie_url = env["MEALIE_URL"].rstrip("/")
        return cls(
            telegram_token=env["TELEGRAM_BOT_TOKEN"].strip(),
            allowed=parse_places(env["ALLOWED_CHAT_IDS"]),
            mealie_url=mealie_url,
            mealie_public_url=env.get("MEALIE_PUBLIC_URL") or mealie_url.removesuffix("/api"),
            mealie_token=env["MEALIE_API_TOKEN"].strip(),
            kptncook_api_key=env["KPTNCOOK_API_KEY"].strip(),
            state_dir=env["STATE_DIR"],
        )


@dataclass
class PendingLogin:
    deadline: float
    email: str | None = None   # None: the email is asked for, otherwise the password


@dataclass
class RunningImport:
    user: int
    stopped: bool = False


class Bot:
    def __init__(self, importer: Importer, allowed: frozenset[Place], store: Store,
                 clock=time.monotonic):
        self._importer = importer
        self._allowed = allowed
        self._store = store
        self._clock = clock
        self._logins: dict[int, PendingLogin] = {}   # by user
        self._import: RunningImport | None = None    # of favourites
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("an import ended unexpectedly", exc_info=task.exception())

    async def idle(self) -> None:
        """Waits for the imports that are running."""
        while self._tasks:
            await asyncio.wait(self._tasks)

    async def finish(self) -> None:
        """Before smutje ends: does not begin another batch, and cuts the running one short."""
        if self._import:
            self._import.stopped = True
        self._importer.abort()
        await self.idle()

    def _admits(self, chat_id: int, topic: int | None) -> bool:
        return (chat_id, None) in self._allowed or (topic is not None and (chat_id, topic) in self._allowed)

    async def on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        # Messages in a topic carry its ID; the General topic and plain groups have none.
        topic = message.message_thread_id if message.is_topic_message else None
        if not self._admits(chat.id, topic):
            # Strangers and other topics get nothing: no import, no reply. The IDs are logged
            # so the owner can find theirs when setting up.
            log.info("ignored a message from chat %s, topic %s", chat.id, topic)
            return
        text = message.text or message.caption or ""
        in_group = chat.type in (Chat.GROUP, Chat.SUPERGROUP)
        command = _command(text, getattr(context.bot, "username", None))
        login = self._logins.get(chat.id)
        if command not in COMMANDS and login is not None and login.email is not None:
            command = None   # a password may start with a slash
        if command is not None:
            await self._on_command(command, update, context, topic, in_group)
            return
        if not in_group and await self._on_login_answer(message, chat.id, text):
            return
        links = find_links(text)
        log.info("message from chat %s, topic %s, %d link(s)", chat.id, topic, len(links))
        if in_group and not links:
            return  # conversation in the recipe topic is not for the bot
        await context.bot.send_chat_action(chat.id, ChatAction.TYPING, message_thread_id=topic)
        self._spawn(self._import_links(message, text, in_group))

    async def _import_links(self, message, text: str, in_group: bool) -> None:
        reply = await self._importer.handle(text)
        # Quoting the message keeps the reply in its topic and shows which link it is about.
        await message.reply_text(reply, link_preview_options=NO_PREVIEW, do_quote=in_group)

    async def _on_command(self, command: str, update: Update, context, topic, in_group) -> None:
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        if user is None:
            return
        self._logins.pop(user.id, None)   # any command ends a login that was not finished
        if command == "start":
            command = "help"
        if command not in COMMANDS:
            if in_group:
                return  # probably for another bot
            command = "help"
        log.info("/%s from chat %s, topic %s", command, chat.id, topic)

        async def reply(text: str, **kwargs):
            return await message.reply_text(text, link_preview_options=NO_PREVIEW,
                                            do_quote=in_group, **kwargs)

        if command == "help":
            await reply(HELP)
        elif command == "login":
            if in_group:
                await reply("Send me /login in our direct chat.")
                return
            self._logins[user.id] = PendingLogin(self._clock() + LOGIN_SECONDS)
            await reply("What is the email address of your KptnCook account?")
        elif command == "logout":
            await reply("Your KptnCook account is disconnected." if self._store.logout(user.id)
                        else "No KptnCook account was connected.")
        elif command == "preferences":
            now = "vegetarian ones" if self._store.vegetarian(user.id) else "all recipes"
            await reply(f"Which recipes should /today show you? Now: {now}.",
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("All", callback_data=f"all:{user.id}"),
                            InlineKeyboardButton("Vegetarian", callback_data=f"vegetarian:{user.id}"),
                        ]]))
        elif command == "favorites":
            self._spawn(self._favorites(context.bot, chat.id, topic, user.id, reply))
        else:
            await context.bot.send_chat_action(chat.id, ChatAction.TYPING, message_thread_id=topic)
            try:
                await self._today(message, chat.id, topic, user.id, reply)
            except (KptnError, MealieError) as e:
                log.warning("/%s failed: %s", command, e)
                await reply(f"That did not work: {e}.")

    async def _on_login_answer(self, message, user: int, text: str) -> bool:
        """Takes the message as the email or password `/login` asked for, if it did.
        Only in direct chats, where the chat's ID is the person's."""
        login = self._logins.get(user)
        if login is None:
            return False
        if self._clock() > login.deadline:
            del self._logins[user]
            return False
        if login.email is None:
            if "@" not in text:
                await message.reply_text("That is not an email address. Send it again, or /help to stop.")
                return True
            login.email = text.strip()
            login.deadline = self._clock() + LOGIN_SECONDS
            await message.reply_text("And the password? I use it once and delete your message.")
            return True

        del self._logins[user]
        try:
            await message.delete()
        except TelegramError:
            await message.reply_text("I could not delete your message with the password. "
                                     "Please delete it yourself.")
        if not text:
            await message.reply_text("That was no password. Send /login to try again.")
            return True
        # From here on the message may be gone, so replies must not quote it.
        try:
            token = await self._importer.login(login.email, text)
        except KptnError as e:
            log.warning("login of %s failed: %s", user, e)
            await message.reply_text(f"Login failed: {e}. Send /login to try again.", do_quote=False)
            return True
        self._store.login(user, token)
        log.info("%s connected a KptnCook account", user)
        try:
            count = len(await self._importer.favorite_ids(token))
            found = f"I found {count} favourites. Send /favorites to import them."
        except KptnError as e:
            found = f"I could not read your favourites yet, though: {e}."
        await message.reply_text(f"Your KptnCook account is connected. {found}", do_quote=False)
        return True

    async def _favorites(self, telegram, chat: int, topic, user: int, reply) -> None:
        token = self._store.token(user)
        if token is None:
            await reply(NOT_CONNECTED)
            return
        # Looking up several hundred takes a while: answer first, then turn that into the list.
        sent = await reply("Looking up your favourites. This can take a minute.")

        async def show(text: str, markup=None) -> int:
            """The ID of the message that shows it."""
            try:
                await telegram.edit_message_text(text, chat_id=chat, message_id=sent.message_id,
                                                 link_preview_options=NO_PREVIEW, reply_markup=markup)
                return sent.message_id
            except TelegramError:   # deleted meanwhile, for example
                return (await reply(text, reply_markup=markup)).message_id

        try:
            preview = await self._importer.preview(token)
        except LoginExpired:
            await show(EXPIRED)
            self._store.expire(user, token)
            return
        except (KptnError, MealieError) as e:
            log.warning("/favorites failed: %s", e)
            await show(f"That did not work: {e}.")
            return
        new = preview.new
        head = f"{preview.total} favourites, {preview.total - len(new)} already in Mealie, {len(new)} new"
        if not new:
            await show(f"{head}. Nothing to import.")
            return
        shown = await show(clip([f"{head}:", *preview.titles]), InlineKeyboardMarkup([[
            InlineKeyboardButton(f"Import {len(new)}", callback_data="favorites")]]))
        self._store.add_offer(chat, shown, Offer(topic=topic, user=user, favorites=new))

    async def _today(self, message, chat: int, topic, user: int, reply) -> None:
        dailies = await self._importer.dailies(self._store.vegetarian(user))
        if not dailies:
            await reply("KptnCook has no recipes for today.")
            return
        for daily in dailies:
            recipe = daily.recipe
            lines = [recipe.title]
            if minutes := recipe.prep_minutes + recipe.cook_minutes:
                lines.append(f"{minutes} min")
            if daily.existing:
                lines.append(f"Already in Mealie: {daily.existing.link}")
            caption = "\n".join(lines)
            sent = None
            if photo := await self._importer.cover(recipe):
                try:
                    sent = await message.reply_photo(photo, caption=caption, do_quote=False,
                                                     message_thread_id=topic)
                except TelegramError as e:
                    log.warning("photo of KptnCook %s not sent (%s)", recipe.oid, type(e).__name__)
            if sent is None:
                sent = await message.reply_text(caption, link_preview_options=NO_PREVIEW,
                                                do_quote=False, message_thread_id=topic)
            self._store.add_offer(chat, sent.message_id, Offer(topic=topic, recipe=recipe.oid))
        await reply("React to a recipe with any emoji, and I'll put it into Mealie.")

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        message = query.message
        if message is None or not any(chat == message.chat.id for chat, _ in self._allowed):
            return
        if query.data == "favorites":
            await self._on_import(query, message, context)
            return
        if query.data == "stop":
            await self._on_stop(query)
            return
        choice, _, owner = (query.data or "").partition(":")
        if owner != str(query.from_user.id):
            await _answer(query, "These buttons are not yours. Send /preferences yourself.")
            return
        self._store.set_vegetarian(query.from_user.id, choice == "vegetarian")
        await _answer(query)
        with contextlib.suppress(TelegramError):   # too old to edit, or tapped twice
            await query.edit_message_text(
                "/today shows you " + ("vegetarian recipes." if choice == "vegetarian" else "all recipes."))

    async def _on_import(self, query, message, context) -> None:
        chat, user = message.chat.id, query.from_user.id
        offer = self._store.offer(chat, message.message_id)
        if offer is None:
            await _answer(query, "This list is used up. Send /favorites for a new one.")
            return
        if not self._admits(chat, offer.topic):
            return
        if offer.user != user:
            await _answer(query, "These are someone else's favourites. Send /favorites yourself.")
            return

        if self._import:
            await _answer(query, "An import is already running. Tap again when it is done.")
            return

        async def say(text: str, **kwargs):
            return await context.bot.send_message(chat, text, message_thread_id=offer.topic,
                                                  link_preview_options=NO_PREVIEW, **kwargs)

        token = self._store.token(user)
        self._store.drop_offer(chat, message.message_id)   # a second tap finds nothing to do
        await _answer(query)
        with contextlib.suppress(TelegramError):
            await query.edit_message_reply_markup(None)
        if token is None:
            await say(NOT_CONNECTED)
            return
        self._import = RunningImport(user)   # before anything else can run
        self._spawn(self._import_favorites(self._import, token, offer.favorites, say, context.bot))

    async def _on_stop(self, query) -> None:
        if self._import is None:
            await _answer(query, "No import is running.")
            with contextlib.suppress(TelegramError):
                await query.edit_message_reply_markup(None)
        elif self._import.user != query.from_user.id:
            await _answer(query, "This is someone else's import.")
        else:
            self._import.stopped = True
            await _answer(query, "I'll stop after the current batch.")

    async def _import_favorites(self, running: RunningImport, token: str, oids: list[str],
                                say, telegram) -> None:
        done = imported = existing = 0
        problems: list[str] = []
        end = ""
        stop = InlineKeyboardMarkup([[InlineKeyboardButton("Stop", callback_data="stop")]])
        progress = None

        async def show(text: str, markup=None) -> None:
            with contextlib.suppress(TelegramError):   # only a hint; the result is its own message
                await telegram.edit_message_text(text, chat_id=progress.chat_id,
                                                 message_id=progress.message_id, reply_markup=markup)
        try:
            with contextlib.suppress(TelegramError):
                progress = await say(f"Importing {len(oids)} favourites, a few at a time. "
                                     "Links you send meanwhile go in between.", reply_markup=stop)
            async for batch in self._importer.import_favorites(token, oids):
                done += batch.size
                imported += batch.imported
                existing += batch.existing
                problems += batch.problems
                if running.stopped:
                    break
                if progress and done < len(oids):
                    await show(f"{done} of {len(oids)} favourites done, {imported} imported.", stop)
        except LoginExpired:
            end = EXPIRED
            self._store.expire(running.user, token)
        except (KptnError, MealieError) as e:
            log.warning("import of favourites failed: %s", e)
            end = f"Import failed: {e}. Send /favorites to see what is still missing."
        finally:
            self._import = None
        if not end and done < len(oids):
            end = f"{len(oids) - done} are left. Send /favorites to go on."
        if progress:
            await show("Import stopped." if done < len(oids) else "Import finished.")
        lines = [f"Imported {imported} favourites." if imported == len(oids)
                 else f"Imported {imported} of {len(oids)} favourites."]
        if existing:
            lines.append(f"{existing} were in Mealie already.")
        if end:
            lines.append(end)
        await say(clip(lines + problems))

    async def on_reaction(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        reaction = update.message_reaction
        if not any(r not in reaction.old_reaction for r in reaction.new_reaction):
            return  # removed
        chat = reaction.chat.id
        # Telegram names only the message; the stored offer knows its recipe and topic.
        offer = self._store.offer(chat, reaction.message_id)
        if offer is None or offer.recipe is None or not self._admits(chat, offer.topic):
            return
        log.info("reaction in chat %s, topic %s", chat, offer.topic)
        await context.bot.send_chat_action(chat, ChatAction.TYPING, message_thread_id=offer.topic)
        self._spawn(self._import_reacted(context.bot, chat, reaction.message_id, offer))

    async def _import_reacted(self, telegram, chat: int, message: int, offer: Offer) -> None:
        reply = await self._importer.import_recipe(offer.recipe)
        await telegram.send_message(
            chat, reply, message_thread_id=offer.topic, link_preview_options=NO_PREVIEW,
            reply_parameters=ReplyParameters(message, allow_sending_without_reply=True))

    async def check_logins(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Tells everyone whose KptnCook login has expired, once."""
        for user, token in self._store.valid_logins():
            if not self._admits(user, None):
                continue
            try:
                await self._importer.favorite_ids(token)
            except LoginExpired:
                if self._store.token(user) != token:
                    continue   # logged in again during the check
                try:
                    await context.bot.send_message(user, EXPIRED)
                except TelegramError as e:
                    log.warning("could not tell %s about the expired login (%s)", user, type(e).__name__)
                    continue   # tomorrow again
                self._store.expire(user, token)
            except KptnError as e:
                log.warning("could not check the login of %s: %s", user, e)


def _command(text: str, username: str | None) -> str | None:
    """`today` for "/today" and "/today@<this bot>"; None for anything else."""
    if not text.startswith("/"):
        return None
    name, _, bot = text.split()[0][1:].partition("@")
    if bot and bot.lower() != (username or "").lower():
        return None
    return name.lower()


async def _answer(query, text: str | None = None) -> None:
    # Telegram takes the answer only for a short time after the tap, and it is only a hint.
    with contextlib.suppress(TelegramError):
        await query.answer(text)


def telegram_request(pool_size: int) -> HTTPXRequest:
    """Tries again when no connection to Telegram comes about. Nothing was sent then, so no
    message can arrive twice; later failures are not repeated."""
    limits = httpx.Limits(max_connections=pool_size)
    return HTTPXRequest(httpx_kwargs={"transport": httpx.AsyncHTTPTransport(retries=3, limits=limits)})


def build(config: Config) -> Application:
    mealie = Mealie(config.mealie_url, config.mealie_token, config.mealie_public_url)
    kptncook = Kptncook(config.kptncook_api_key, config.mealie_url, config.mealie_token)
    web = httpx.AsyncClient(timeout=30, headers={"User-Agent": "Mozilla/5.0 (smutje)"})
    bot = Bot(Importer(mealie, kptncook, web), config.allowed, Store(config.state_dir))

    async def start(app):
        await app.bot.set_my_commands(list(COMMANDS.items()))

    async def finish(_app):   # Telegram can still be reached here
        await bot.finish()

    async def close(_app):
        await mealie.aclose()
        await web.aclose()

    # Updates are handled one by one (no concurrent_updates), so the steps of a login stay in order.
    # Every message reaches on_message, which turns strangers away.
    app = (Application.builder().token(config.telegram_token)
           .request(telegram_request(256)).get_updates_request(telegram_request(1))
           .post_init(start).post_stop(finish).post_shutdown(close).build())
    app.add_handler(MessageHandler(filters.ALL, bot.on_message))
    app.add_handler(CallbackQueryHandler(bot.on_button))
    app.add_handler(MessageReactionHandler(
        bot.on_reaction, message_reaction_types=MessageReactionHandler.MESSAGE_REACTION_UPDATED))
    app.job_queue.run_daily(bot.check_logins, CHECK_TIME)
    return app


def main() -> None:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs every request URL, and Telegram's carry the bot token: keep them out.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    config = Config.from_env()
    log.info("smutje starting, serving %d chat(s) or topic(s)", len(config.allowed))
    build(config).run_polling(
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY, Update.MESSAGE_REACTION])


if __name__ == "__main__":
    main()
