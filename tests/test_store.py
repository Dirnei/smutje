import json
import os

import pytest

from smutje.store import OFFER_SECONDS, Offer, Store


def test_survives_a_restart(tmp_path):
    store = Store(tmp_path)
    store.login(1, "token-1")
    store.set_vegetarian(2, True)
    store.add_offer(-100, 5, Offer(topic=42, recipe="abc"))
    again = Store(tmp_path)
    assert again.token(1) == "token-1" and again.token(2) is None
    assert again.vegetarian(2) and not again.vegetarian(1)
    offer = again.offer(-100, 5)
    assert (offer.topic, offer.recipe) == (42, "abc")
    assert again.offer(-100, 6) is None
    assert os.listdir(tmp_path) == ["state.json"]   # no temporary files left


def test_logout_removes_the_token_and_keeps_the_preference(tmp_path):
    store = Store(tmp_path)
    store.login(1, "token-1")
    store.set_vegetarian(1, True)
    assert store.logout(1) is True
    assert store.logout(1) is False and store.logout(99) is False
    assert "token-1" not in (tmp_path / "state.json").read_text()
    assert Store(tmp_path).vegetarian(1)


def test_expired_until_the_next_login(tmp_path):
    store = Store(tmp_path)
    store.login(1, "old")
    store.expire(1, "old")
    assert Store(tmp_path).valid_logins() == []
    store.login(1, "new")
    store.expire(1, "old")   # the check looked at the earlier login
    assert store.valid_logins() == [(1, "new")]


def test_offers_end_after_30_days(tmp_path):
    now = [1000.0]
    store = Store(tmp_path, now=lambda: now[0])
    store.add_offer(1, 1, Offer(recipe="old"))
    now[0] += 30 * 24 * 3600
    store.add_offer(1, 2, Offer(recipe="new"))
    assert store.offer(1, 1).recipe == "old"
    now[0] = 1000.0 + OFFER_SECONDS + 1
    store.add_offer(1, 3, Offer(recipe="newer"))
    assert store.offer(1, 1) is None and store.offer(1, 2).recipe == "new"


def test_unusable_directory_shows_at_the_start(tmp_path):
    with pytest.raises(OSError):
        Store(tmp_path / "missing")


@pytest.mark.skipif(os.name == "nt", reason="Windows has no file modes")
def test_only_smutje_can_read_it(tmp_path):
    Store(tmp_path).login(1, "t")
    assert (tmp_path / "state.json").stat().st_mode & 0o777 == 0o600


def test_file_is_json(tmp_path):
    Store(tmp_path).login(1, "t")
    assert json.loads((tmp_path / "state.json").read_text())["users"]["1"]["token"] == "t"
