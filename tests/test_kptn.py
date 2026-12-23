import asyncio
import os
import sys

import pytest

from smutje.kptn import Kptncook, KptnError, run_cli
from tests.kptn_fake import EMAIL, PASSWORD, TOKEN, FakeCli


def answering(code, output):
    async def runner(args, env, timeout):
        return code, output
    return Kptncook("api-key", "http://m/api", "mealie-token", runner=runner)


def test_login_returns_the_token():
    kptncook = Kptncook("api-key", "http://m/api", "mealie-token", runner=FakeCli())
    assert asyncio.run(kptncook.login(EMAIL, PASSWORD)) == TOKEN


def test_errors_show_no_secrets():
    output = f"boom api-key mealie-token {EMAIL} {PASSWORD}"
    with pytest.raises(KptnError) as e:
        asyncio.run(answering(1, output).login(EMAIL, PASSWORD))
    assert str(e.value) == "kptncook kptncook-access-token failed: boom *** *** *** ***"

    async def favorites():
        async with answering(1, f"boom {TOKEN}").session(TOKEN) as session:
            await session.favorite_ids()
    with pytest.raises(KptnError) as e:
        asyncio.run(favorites())
    assert TOKEN not in str(e.value)


def test_login_without_a_token():
    with pytest.raises(KptnError, match="no login"):
        asyncio.run(answering(0, "").login(EMAIL, PASSWORD))


@pytest.mark.parametrize("email, password", [(EMAIL, "wrong"), ("nobody@example.com", PASSWORD)])
def test_rejected_login(email, password):
    kptncook = Kptncook("api-key", "http://m/api", "mealie-token", runner=FakeCli())
    with pytest.raises(KptnError, match="does not accept this email and password"):
        asyncio.run(kptncook.login(email, password))


def test_unreachable_mealie_is_not_blamed_on_kptncook():
    async def sync():
        async with answering(1, "Request failed: connection error").session() as session:
            return await session.sync_all()
    assert asyncio.run(sync()).reason("x") == "Mealie is not reachable"


@pytest.mark.skipif(sys.platform == "win32", reason="signals")
def test_a_killed_kptncook_is_explained(tmp_path, monkeypatch):
    fake = tmp_path / "kptncook"
    fake.write_text("#!/bin/sh\nkill -9 $$\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    code, output = asyncio.run(run_cli(["dailies"], dict(os.environ), 10))
    assert code != 0 and "out of memory" in output
