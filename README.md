# smutje

<img src="docs/logo.svg" alt="smutje logo" width="160">

A Telegram bot that puts recipes into [Mealie](https://mealie.io). Share a recipe link with it,
and it replies with the recipe's Mealie link.

- KptnCook links are imported complete through [kptncook](https://github.com/ephes/kptncook),
  which uses KptnCook's unofficial app API. Meant for personal use.
- Every other link goes to Mealie's own URL import. When Mealie finds no ingredients or steps
  on the page, the bot says so.
- A link whose recipe is already in Mealie is not imported again.
- Only the chats and topics in `ALLOWED_CHAT_IDS` are answered. Messages from elsewhere are
  ignored, and their chat and topic ID are logged: to find yours, send the bot a message and
  read its log.
- In a group it acts in one topic and answers only links, its commands and reactions.

| command | |
|---|---|
| `/today` | KptnCook's recipes of the day; react to one to import it |
| `/preferences` | all or only vegetarian recipes of the day |
| `/favorites` | import your KptnCook favourites |
| `/login`, `/logout` | connect your KptnCook account, for `/favorites` |

## In a group with topics

1. With @BotFather, turn group privacy off: `/setprivacy`, pick the bot, Disable. Otherwise
   Telegram hands the bot only messages addressed to it. If the bot is in the group already,
   remove it and add it again.
2. Add the bot to the group and post something in the recipe topic.
3. The log shows `ignored a message from chat -100…, topic …`: add `<chat>:<topic>` to
   `ALLOWED_CHAT_IDS`.
4. Make the bot an administrator, without any extra rights. Otherwise it gets no reactions.

## Configuration

| variable | |
|---|---|
| `TELEGRAM_BOT_TOKEN` | from @BotFather |
| `ALLOWED_CHAT_IDS` | comma-separated: `<chat>` for a direct chat, `<group>:<topic>` for one topic of a group |
| `MEALIE_URL` | Mealie's API, e.g. `https://mealie.example.com/api` |
| `MEALIE_PUBLIC_URL` | Mealie in a browser, for the links in replies; default: `MEALIE_URL` without `/api` |
| `MEALIE_API_TOKEN` | a Mealie API token (profile, API Tokens) |
| `KPTNCOOK_API_KEY` | the key from kptncook's README |
| `STATE_DIR` | a writable directory that is kept; holds the KptnCook logins |

## Run

```shell
docker run --env-file .env -e STATE_DIR=/data -v <directory>:/data --read-only --tmpfs /tmp ghcr.io/dirnei/smutje:<version>
```

Locally:

```shell
python -m venv .venv
.venv/bin/pip install -e ".[test]"   # .venv\Scripts\pip on Windows
.venv/bin/pytest
.venv/bin/smutje                     # reads the variables above from the environment
```
