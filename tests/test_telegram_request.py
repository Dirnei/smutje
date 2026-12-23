"""Replies survive a connection to Telegram that fails for a moment."""
import asyncio

import httpcore
import pytest
from telegram.error import NetworkError

from smutje.bot import telegram_request


class Network(httpcore.AsyncNetworkBackend):
    def __init__(self, failures, answer):
        self.failures, self.answer, self.attempts = failures, answer, 0

    async def connect_tcp(self, *args, **kwargs):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise httpcore.ConnectError()
        return httpcore.AsyncMockStream(self.answer)

    async def sleep(self, seconds):
        pass


def send(network):
    async def run():
        request = telegram_request(1)
        request._client._transport._pool._network_backend = network
        try:
            return await request.do_request("http://telegram.test/sendMessage", "POST")
        finally:
            await request.shutdown()
    return asyncio.run(run())


def test_a_failed_connection_is_tried_again():
    network = Network(2, [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"])
    assert send(network) == (200, b"{}")
    assert network.attempts == 3


def test_it_gives_up_when_telegram_stays_away():
    network = Network(99, [])
    with pytest.raises(NetworkError):
        send(network)
    assert network.attempts == 4


def test_a_request_that_was_sent_is_not_repeated():
    network = Network(0, [b""])   # connected, then closed without an answer
    with pytest.raises(NetworkError):
        send(network)
    assert network.attempts == 1
