"""The Telegram side: long polling, only configured chats, one message at a time."""
import logging
import os
import sys
from dataclasses import dataclass

import httpx
from telegram import Chat, LinkPreviewOptions, Update
from telegram.constants import ChatAction
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from .importer import Importer
from .kptn import Kptncook
from .links import find_links
from .mealie import Mealie

log = logging.getLogger("smutje")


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

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        missing = [name for name in ("TELEGRAM_BOT_TOKEN", "ALLOWED_CHAT_IDS", "MEALIE_URL",
                                     "MEALIE_API_TOKEN", "KPTNCOOK_API_KEY") if not env.get(name)]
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
        )


class Bot:
    def __init__(self, importer: Importer, allowed: frozenset[Place]):
        self._importer = importer
        self._allowed = allowed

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
        links = find_links(text)
        log.info("message from chat %s, topic %s, %d link(s)", chat.id, topic, len(links))
        if in_group and not links:
            return  # conversation in the recipe topic is not for the bot
        await context.bot.send_chat_action(chat.id, ChatAction.TYPING, message_thread_id=topic)
        reply = await self._importer.handle(text)
        # Quoting the message keeps the reply in its topic and shows which link it is about.
        await message.reply_text(reply, link_preview_options=LinkPreviewOptions(is_disabled=True),
                                 do_quote=in_group)


def build(config: Config) -> Application:
    mealie = Mealie(config.mealie_url, config.mealie_token, config.mealie_public_url)
    kptncook = Kptncook(config.kptncook_api_key, config.mealie_url, config.mealie_token)
    web = httpx.AsyncClient(timeout=30, headers={"User-Agent": "Mozilla/5.0 (smutje)"})
    bot = Bot(Importer(mealie, kptncook, web), config.allowed)

    async def close(_app):
        await mealie.aclose()
        await web.aclose()

    # Updates are handled one by one (no concurrent_updates): two syncs never race.
    # Every message reaches on_message, which turns strangers away.
    app = Application.builder().token(config.telegram_token).post_shutdown(close).build()
    app.add_handler(MessageHandler(filters.ALL, bot.on_message))
    return app


def main() -> None:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs every request URL, and Telegram's carry the bot token: keep them out.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = Config.from_env()
    log.info("smutje starting, serving %d chat(s) or topic(s)", len(config.allowed))
    build(config).run_polling(allowed_updates=[Update.MESSAGE])


if __name__ == "__main__":
    main()
