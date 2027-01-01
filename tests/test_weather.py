import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from president_bot import pets as p
from president_bot import weather as w
from president_bot.catalog import catalog
from president_bot.cogs import lobby
from president_bot.wallet import Wallet

HOMES, NOW = catalog().properties, 1_800_000_000 // 3600 * 3600
KENTING = HOMES["kenting"]


@pytest.fixture
def live():
    wallet = Wallet(":memory:")
    p.LIVE.attach(wallet.db)
    yield p.LIVE
    p.LIVE.__init__()
    wallet.close()


def series(degree, damp=60.0, code=0, start=-72, end=72):
    return {NOW + h * 3600: (degree(h) if callable(degree) else degree, damp, code) for h in range(start, end)}


def answer(degrees):
    hours = list(range(NOW - 3600, NOW + 7200, 3600))
    return {"hourly": {"time": hours, "temperature_2m": degrees, "relative_humidity_2m": [80] * 3, "weather_code": [0, 61, None]}}


def test_every_bundled_home_has_real_coordinates():
    for home in HOMES.values():
        assert 21.8 < home.spot[0] < 25.4 and 119.9 < home.spot[1] < 122.1, home.name


def test_places_use_their_own_weather(live):
    taipei, kenting = w.key(w.TAIPEI_CITY), w.key(KENTING.spot)
    live.save({taipei: series(15.0, 90.0, 61), kenting: series(26.0, 70.0)}, NOW)
    assert p.climate(NOW) == pytest.approx((15, 90)) and p.climate(NOW, KENTING) == pytest.approx((26, 70))
    assert live.describe(None, NOW) == "🌧️ 下雨" and live.describe(KENTING, NOW) == "☀️ 晴天"
    far = HOMES["taitung_forest"]  # 沒有當地資料時從台北推算
    assert p.climate(NOW, far)[0] == pytest.approx(15 + far.winter)
    later = NOW + 30 * 86_400
    assert p.climate(later) == p._simulated(later, None, 100) and live.describe(None, later) is None


def test_values_are_continuous_and_buildings_are_steadier(live):
    live.save({w.key(w.TAIPEI_CITY): series(lambda h: 20.0 + h % 24)}, NOW)
    a, b = live.at(w.TAIPEI_CITY, NOW)[0], live.at(w.TAIPEI_CITY, NOW + 3600)[0]
    assert live.at(w.TAIPEI_CITY, NOW + 900)[0] == pytest.approx(a + (b - a) / 4)

    def spread(swing):
        values = [live.at(w.TAIPEI_CITY, NOW + h * 3600, swing)[0] for h in range(24)]
        return max(values) - min(values)

    assert spread(50) < spread(100) * 0.7


def test_past_weather_is_never_rewritten_and_survives_restart(live):
    place = w.key(w.TAIPEI_CITY)
    live.save({place: series(20.0)}, NOW)
    live.save({place: series(30.0)}, NOW)
    assert live.hours[place][NOW - 3600][0] == live.hours[place][NOW][0] == 20 and live.hours[place][NOW + 3600][0] == 30
    db = live.db
    live.attach(db)
    assert live.hours[place][NOW][0] == 20 and len(live.hours[place]) == 144
    live.save({}, NOW + w.KEEP)
    assert min(live.hours[place]) >= NOW and db.execute("SELECT MIN(hour) FROM weather").fetchone()[0] >= NOW


def test_parse_skips_missing_hours_and_rejects_nonsense():
    rows = w.parse([w.TAIPEI_CITY], answer([20, None, 22]))[w.key(w.TAIPEI_CITY)]
    assert list(rows) == [NOW - 3600, NOW + 3600] and rows[NOW + 3600] == (22, 80, 0)
    for bad in ([], {"error": True}, {"hourly": {"time": None}}):
        with pytest.raises(w.WeatherError):
            w.parse([w.TAIPEI_CITY], bad)


class FakeSession:
    def __init__(self, status=200, error=None):
        self.status, self.error, self.calls = status, error, []

    def __call__(self, **_):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def get(self, url, params):
        self.calls.append(params)
        if self.error:
            raise self.error
        n = len(params["latitude"].split(","))
        return Reply(self.status, [answer([20, 21, 22])] * n)


class Reply:
    def __init__(self, status, data):
        self.status, self.json = status, AsyncMock(return_value=data)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


def test_refresh_sends_only_coordinates_and_failures_are_retried(live, monkeypatch):
    cog = lobby.LobbyCog(MagicMock(wallet=NS(db=live.db)))

    async def run():
        for broken in (FakeSession(error=aiohttp.ClientError("斷線")), FakeSession(error=TimeoutError()), FakeSession(status=429)):
            monkeypatch.setattr(w.aiohttp, "ClientSession", broken)
            await cog.update_weather(NOW)
            assert live.updated == 0 and len(broken.calls) == 1
        good = FakeSession()
        monkeypatch.setattr(w.aiohttp, "ClientSession", good)
        await cog.update_weather(NOW), await cog.update_weather(NOW + 600), await cog.update_weather(NOW + 1_800)
        assert len(good.calls) == 2
        assert set(good.calls[0]) == {"latitude", "longitude", "hourly", "past_days", "forecast_days", "timeformat", "timezone"}
        assert p.climate(NOW, KENTING) == pytest.approx((21, 80), abs=0.6)

    asyncio.run(run())
