from __future__ import annotations

import pytest

from weyvox_phone_agent import texts

from .fake_telnyx import FakeTelnyx, Phone, certificate


@pytest.fixture(autouse=True)
def in_english():
    texts.choose("en")


@pytest.fixture(scope="session")
def tls(tmp_path_factory):
    return certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
async def telnyx(tls):
    server = FakeTelnyx()
    await server.start(tls[0])
    yield server
    await server.stop()


@pytest.fixture
async def phone():
    device = await Phone.create()
    yield device
    device.transport.close()
