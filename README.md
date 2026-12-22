# smutje

A Telegram bot that puts recipes into [Mealie](https://mealie.io). Share a recipe link with it,
and it replies with the recipe's Mealie link.

- KptnCook links are imported complete through [kptncook](https://github.com/ephes/kptncook),
  which uses KptnCook's unofficial app API. Meant for personal use.
- Every other link goes to Mealie's own URL import. When Mealie finds no ingredients or steps
  on the page, the bot says so.
- A link whose recipe is already in Mealie is not imported again.
- Only the chats in `ALLOWED_CHAT_IDS` are answered. Messages from other chats are ignored,
  and their chat ID is logged: to find yours, send the bot a message and read its log.

## Configuration

| variable | |
|---|---|
| `TELEGRAM_BOT_TOKEN` | from @BotFather |
| `ALLOWED_CHAT_IDS` | comma-separated Telegram chat IDs |
| `MEALIE_URL` | Mealie's API, e.g. `https://mealie.example.com/api` |
| `MEALIE_PUBLIC_URL` | Mealie in a browser, for the links in replies; default: `MEALIE_URL` without `/api` |
| `MEALIE_API_TOKEN` | a Mealie API token (profile, API Tokens) |
| `KPTNCOOK_API_KEY` | the key from kptncook's README |

## Run

```shell
docker run --env-file .env --read-only --tmpfs /tmp ghcr.io/dirnei/smutje:<version>
```

Locally:

```shell
python -m venv .venv
.venv/bin/pip install -e ".[test]"   # .venv\Scripts\pip on Windows
.venv/bin/pytest
.venv/bin/smutje                     # reads the variables above from the environment
```
