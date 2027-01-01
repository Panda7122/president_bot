"""各地點的即時天氣，資料來自 Open-Meteo（https://open-meteo.com，CC BY 4.0）。

每小時的資料存進資料庫，寵物的狀態才能依照真正經過的天氣計算。查詢時只送出座標。
"""

import logging
import math
import time

import aiohttp

from .catalog import Catalog, Property

log = logging.getLogger(__name__)
URL = "https://api.open-meteo.com/v1/forecast"
SCHEMA = """
CREATE TABLE IF NOT EXISTS weather (
    place TEXT NOT NULL, hour INTEGER NOT NULL, degree REAL NOT NULL, damp REAL NOT NULL, code INTEGER NOT NULL,
    PRIMARY KEY (place, hour)
);
"""
HOUR = 3_600
REFRESH_SECONDS = 1_800
KEEP = 30 * 86_400
BATCH = 50  # 一次查詢的地點數
TAIPEI_CITY = (25.0478, 121.5170)  # 沒有房子，或房子沒有填座標時使用


class WeatherError(Exception):
    pass


def key(place: tuple[float, float]) -> str:
    return f"{place[0]:.4f},{place[1]:.4f}"


def condition(code: int) -> str:
    """WMO 天氣代碼的圖示與名稱。"""
    for limit, text in ((0, "☀️ 晴天"), (2, "🌤️ 晴時多雲"), (3, "☁️ 陰天"), (48, "🌫️ 有霧"), (57, "🌦️ 毛毛雨"), (67, "🌧️ 下雨"), (77, "🌨️ 下雪"), (82, "🌧️ 陣雨"), (86, "🌨️ 陣雪")):
        if code <= limit:
            return text
    return "⛈️ 雷雨"


class Weather:
    def __init__(self):
        self.db = None
        self.hours: dict[str, dict[int, tuple[float, float, int]]] = {}
        self.averages: dict[tuple[str, int], tuple[float, float]] = {}
        self.updated = 0.0

    def attach(self, db) -> None:
        """使用資料庫裡已經存下的天氣。"""
        self.__init__()
        self.db = db
        db.executescript(SCHEMA)
        for place, hour, *values in db.execute("SELECT place, hour, degree, damp, code FROM weather"):
            self.hours.setdefault(place, {})[hour] = tuple(values)

    def save(self, rows: dict[str, dict[int, tuple[float, float, int]]], now: float) -> None:
        """已經過去的時間只補缺少的，不改掉舊資料，寵物過去的狀態才不會變來變去。"""
        current = int(now) // HOUR * HOUR
        with self.db:
            for place, series in rows.items():
                known = self.hours.setdefault(place, {})
                for hour, values in series.items():
                    if hour > current or hour not in known:
                        known[hour] = values
                        self.db.execute("INSERT OR REPLACE INTO weather VALUES (?, ?, ?, ?, ?)", (place, hour, *values))
            self.db.execute("DELETE FROM weather WHERE hour < ?", (current - KEEP,))
        for place, series in self.hours.items():
            self.hours[place] = {h: v for h, v in series.items() if h >= current - KEEP}
        self.averages.clear()
        self.updated = now

    def _average(self, place: str, hour: int) -> tuple[float, float]:
        """過去 24 小時的平均。"""
        if (place, hour) not in self.averages:
            series = self.hours[place]
            values = [series[h] for h in range(hour - 23 * HOUR, hour + 1, HOUR) if h in series]
            self.averages[place, hour] = sum(v[0] for v in values) / len(values), sum(v[1] for v in values) / len(values)
        return self.averages[place, hour]

    def at(self, place: tuple[float, float], now: float, swing: float = 100) -> tuple[float, float] | None:
        """某個時間的 (溫度, 濕度)，在兩個整點之間連續變化。沒有資料時回傳 None。

        swing 是室內隨室外變化的幅度（%），越小越接近過去一天的平均。
        """
        name, hour = key(place), int(now) // HOUR * HOUR
        series = self.hours.get(name, {})
        if hour not in series or hour + HOUR not in series:
            return None
        part, result = (now - hour) / HOUR, []
        for i in (0, 1):
            ends = []
            for h in (hour, hour + HOUR):
                mean = self._average(name, h)[i]
                ends.append(mean + (series[h][i] - mean) * swing / 100)
            result.append(ends[0] + (ends[1] - ends[0]) * part)
        return result[0], result[1]

    def describe(self, home: Property | None, now: float) -> str | None:
        """目前的天氣狀況，沒有資料時回傳 None。"""
        for place in ((home.spot if home else None), TAIPEI_CITY):
            values = self.hours.get(key(place), {}).get(int(now) // HOUR * HOUR) if place else None
            if values:
                return condition(values[2])
        return None

    # ---------- 更新 ----------
    async def refresh(self, catalog: Catalog, now: float | None = None) -> None:
        """抓取所有地點過去三天到未來三天的天氣。"""
        places = sorted({TAIPEI_CITY, *(h.spot for h in catalog.properties.values() if h.spot)})
        rows = {}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                for i in range(0, len(places), BATCH):
                    group = places[i:i + BATCH]
                    params = {
                        "latitude": ",".join(str(p[0]) for p in group), "longitude": ",".join(str(p[1]) for p in group),
                        "hourly": "temperature_2m,relative_humidity_2m,weather_code", "past_days": "3", "forecast_days": "3",
                        "timeformat": "unixtime", "timezone": "UTC",
                    }
                    async with session.get(URL, params=params) as response:
                        if response.status != 200:
                            raise WeatherError(f"HTTP {response.status}")
                        rows |= parse(group, await response.json())
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise WeatherError(f"{type(error).__name__} {error}") from error
        self.save(rows, time.time() if now is None else now)


def parse(places: list[tuple[float, float]], data) -> dict[str, dict[int, tuple[float, float, int]]]:
    """整理回應，略過缺少的小時。只查一個地點時回應不是清單。"""
    data = data if isinstance(data, list) else [data]
    if len(data) != len(places):
        raise WeatherError("回應的地點數量不對")
    rows = {}
    try:
        for place, item in zip(places, data):
            h = item["hourly"]
            rows[key(place)] = {
                int(hour): (float(degree), float(damp), int(code or 0))
                for hour, degree, damp, code in zip(h["time"], h["temperature_2m"], h["relative_humidity_2m"], h["weather_code"])
                if degree is not None and damp is not None and math.isfinite(degree) and math.isfinite(damp)
            }
    except (KeyError, TypeError) as error:
        raise WeatherError(f"看不懂回應的格式：{error!r}") from error
    return rows


LIVE = Weather()  # 整個機器人共用
