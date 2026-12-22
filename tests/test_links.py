import asyncio

import httpx

from smutje.links import find_links, is_kptncook, resolve

SHARE = "https://share.kptncook.com/Dh4a/9j33jf5f"
PAGE = "https://app.kptncook.com/de/recipes/crunchy-gnocchi-mit-cremigem-kuerbis-spinat/738d8f04"
CHEFKOCH = "https://www.chefkoch.de/rezepte/2365691375701643/Kartoffel-Brokkoli-Auflauf.html"


def test_share_link_is_kptncook():
    assert is_kptncook(SHARE)


def test_recipe_page_is_kptncook():
    assert is_kptncook(PAGE)


def test_kptncook_home_page_is_not_a_recipe():
    assert not is_kptncook("https://www.kptncook.com/")


def test_chefkoch_is_not_kptncook():
    assert not is_kptncook(CHEFKOCH)


def test_text_without_link():
    assert find_links("Lecker, mach das mal!") == []


def test_link_inside_text():
    # How apps share: a title, the link, sometimes a sentence after it.
    text = f"Crunchy Gnocchi mit cremigem Kürbis & Spinat\n{SHARE}\nSchau mal."
    assert find_links(text) == [SHARE]


def test_trailing_punctuation_is_not_part_of_the_link():
    assert find_links(f"Das hier: {CHEFKOCH}.") == [CHEFKOCH]
    assert find_links(f"(siehe {CHEFKOCH})") == [CHEFKOCH]


def test_several_links_once_each():
    assert find_links(f"{SHARE} {CHEFKOCH} {SHARE}") == [SHARE, CHEFKOCH]


def _resolve(link, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await resolve(link, client)
    return asyncio.run(run())


def test_resolve_follows_redirects():
    def handler(request):
        if request.url.host == "short.example":
            return httpx.Response(301, headers={"Location": CHEFKOCH})
        return httpx.Response(200, text="<html></html>")
    assert _resolve("https://short.example/abc", handler) == CHEFKOCH


def test_resolve_keeps_link_when_site_is_down():
    def handler(request):
        raise httpx.ConnectError("down", request=request)
    assert _resolve(CHEFKOCH, handler) == CHEFKOCH
