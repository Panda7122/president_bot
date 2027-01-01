"""賽馬規則，不依賴 Discord。倍率單位與 casino.py 相同（百分之一倍，含本金）。"""

from dataclasses import dataclass

from .casino import rng

HORSES = ("赤兔", "的盧", "絕影", "烏騅", "飛電", "追風")
RETURN_RATE = 95
TRACK = 14
FRAMES = 8


@dataclass(frozen=True)
class Race:
    weights: tuple[int, ...]

    def multiplier(self, horse: int) -> int:
        """獲勝機率越低，倍率越高，期望返還率不超過 RETURN_RATE。"""
        return RETURN_RATE * sum(self.weights) // self.weights[horse]

    def run(self) -> int:
        return rng.choices(range(len(self.weights)), self.weights)[0]


def new_race() -> Race:
    return Race(tuple(rng.randint(5, 30) for _ in HORSES))


def race_positions(winner: int) -> list[list[int]]:
    """把結果拆成每格畫面的位置。只有冠軍會在最後一格抵達終點。"""
    tracks = []
    for horse in range(len(HORSES)):
        goal = TRACK if horse == winner else rng.randint(TRACK * 2 // 3, TRACK - 1)
        steps = [rng.uniform(0.3, 1.7) for _ in range(FRAMES)]
        total, run, track = sum(steps), 0.0, []
        for step in steps[:-1]:
            run += step
            track.append(min(int(goal * run / total), TRACK - 1))
        tracks.append([*track, goal])
    return [list(frame) for frame in zip(*tracks)]


def draw(positions: list[int]) -> str:
    """終點在左邊，因為馬的表情符號面向左。"""
    return "\n".join(
        f"🏁{'·' * (TRACK - at)}🐎{'·' * at} {i + 1}. {HORSES[i]}" for i, at in enumerate(positions)
    )
