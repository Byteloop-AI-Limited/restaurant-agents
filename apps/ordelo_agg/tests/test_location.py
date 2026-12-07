"""S6 pin -> postcode via postcodes.io, with a fake HTTP client."""

from types import SimpleNamespace

import pytest

from ordelo_wa_agent.location import postcode_for


def fake(result=None, error=None):
    calls = []

    class Client:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def get(self, url, params):
            calls.append(params)
            if error:
                raise error
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"result": result})

    return Client, calls


async def test_found():
    client, calls = fake([{"postcode": "sp1 1aa"}])
    assert await postcode_for(51.07, -1.79, client_factory=client) == "SP1 1AA"
    assert calls == [{"lon": -1.79, "lat": 51.07, "limit": 1, "radius": 300}]


@pytest.mark.parametrize("lat,lon,result,error", [
    (51.07, -1.79, None, None), (51.07, -1.79, [{"postcode": "nonsense"}], None),
    (51.07, -1.79, None, TimeoutError()), (40.0, -1.79, [{"postcode": "SP1 1AA"}], None), ("x", 1, None, None)])
async def test_nothing_usable_is_none(lat, lon, result, error):
    client, _ = fake(result, error)
    assert await postcode_for(lat, lon, client_factory=client) is None
