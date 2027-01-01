"""點歌佇列的排序規則，不依賴 Discord。"""

from dataclasses import dataclass, field
from itertools import count

from .games.casino import rng

PAID_STREAK = 3  # 連續播放幾首付費歌曲後，插入一首免費歌曲


@dataclass
class Bid:
    user_id: int
    amount: int
    bet_id: int


@dataclass(eq=False)
class Track:
    title: str
    url: str
    duration: int
    requester_id: int
    bids: list[Bid] = field(default_factory=list)
    added: int = 0  # 點歌順序
    reached: int = 0  # 達到目前金額的順序

    @property
    def total(self) -> int:
        return sum(bid.amount for bid in self.bids)


class MusicQueue:
    def __init__(self):
        self.waiting: list[Track] = []
        self.streak = 0
        self._clock = count(1)

    def add(self, track: Track) -> None:
        track.added = track.reached = next(self._clock)
        self.waiting.append(track)

    def raise_bid(self, track: Track, bid: Bid) -> None:
        track.bids.append(bid)
        track.reached = next(self._clock)

    def shuffle(self) -> int:
        """隨機排列免費歌曲，付費歌曲的順序不變。回傳免費歌曲數。"""
        free = [t for t in self.waiting if not t.total]
        places = [t.added for t in free]
        rng.shuffle(places)
        for track, place in zip(free, places):
            track.added = place
        return len(free)

    def _split(self) -> tuple[list[Track], list[Track]]:
        paid = sorted((t for t in self.waiting if t.total), key=lambda t: (-t.total, t.reached))
        free = sorted((t for t in self.waiting if not t.total), key=lambda t: t.added)
        return paid, free

    def order(self) -> list[Track]:
        """預計播放順序。"""
        paid, free = self._split()
        streak, result = self.streak, []
        while paid or free:
            if paid and (streak < PAID_STREAK or not free):
                result.append(paid.pop(0))
                streak += 1
            else:
                result.append(free.pop(0))
                streak = 0
        return result

    def pop(self) -> Track | None:
        order = self.order()
        if not order:
            return None
        track = order[0]
        self.waiting.remove(track)
        self.streak = self.streak + 1 if track.total else 0
        return track
