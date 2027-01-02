"""房子附帶的私人頻道：誰有頻道、誰可以進去。實際的 Discord 頻道由 cogs/rooms.py 管理。"""

from dataclasses import dataclass

from .catalog import Catalog
from .estate import Estate
from .family import Family
from .wallet import UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    guild_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, channel_id INTEGER NOT NULL UNIQUE, closes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, owner_id)
);
CREATE TABLE IF NOT EXISTS room_guests (
    guild_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, owner_id, user_id)
);
"""
DAY = 86_400
GRACE_SECONDS = 3 * DAY  # 沒有房子之後多久刪除頻道


class RoomError(UserError):
    pass


@dataclass(frozen=True)
class Room:
    guild: int
    owner: int
    channel: int
    closes: int  # 沒有房子時，什麼時候刪除；0 代表正常使用
    guests: tuple[int, ...]


class Rooms:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.db, self.estate, self.family = wallet.db, Estate(wallet, catalog), Family(wallet)
        self.db.executescript(SCHEMA)

    def _load(self, where: str, *values: int) -> list[Room]:
        return [
            Room(g, o, c, closes, tuple(x for x, in self.db.execute(
                "SELECT user_id FROM room_guests WHERE guild_id = ? AND owner_id = ? ORDER BY rowid", (g, o)
            )))
            for g, o, c, closes in self.db.execute(f"SELECT guild_id, owner_id, channel_id, closes FROM rooms WHERE {where}", values).fetchall()
        ]

    def of(self, guild: int, owner: int) -> Room | None:
        return next(iter(self._load("guild_id = ? AND owner_id = ?", guild, owner)), None)

    def at(self, channel: int) -> Room | None:
        return next(iter(self._load("channel_id = ?", channel)), None)

    def all(self, guild: int) -> list[Room]:
        return self._load("guild_id = ?", guild)

    def capacity(self, guild: int, owner: int) -> int:
        """可以邀請幾人，以擁有或承租的房子中最大的為準。免費的公共場所不算，沒有房子時為 0。"""
        return max((h.place.guests for h in self.estate.holdings(guild, owner).values() if h.place.price or h.place.rent), default=0)

    def partner_inside(self, room: Room) -> int | None:
        """住在裡面的配偶，不佔名額，也可以邀請和移出別人。"""
        found = self.family.partner(room.guild, room.owner)
        return found[0] if found and found[0] in room.guests else None

    def used(self, room: Room) -> int:
        return len(room.guests) - bool(self.partner_inside(room))

    def manages(self, room: Room, user: int) -> bool:
        return user == room.owner or user == self.partner_inside(room)

    def need_manager(self, room: Room, user: int) -> None:
        if not self.manages(room, user):
            raise RoomError("只有屋主和住在這裡的配偶可以這麼做。")

    def need_owner(self, room: Room, user: int) -> None:
        if user != room.owner:
            raise RoomError("只有屋主可以這麼做。")

    # ---------- 變更 ----------
    def need_home(self, guild: int, owner: int) -> None:
        if not self.capacity(guild, owner):
            raise RoomError("要先買或租一間房子才能開私人頻道，免費的公共場所不行。")

    def create(self, guild: int, owner: int, channel: int) -> Room:
        with self.db:
            self.db.execute("INSERT INTO rooms (guild_id, owner_id, channel_id) VALUES (?, ?, ?)", (guild, owner, channel))
        return self.of(guild, owner)

    def remove(self, room: Room) -> None:
        with self.db:
            self.db.execute("DELETE FROM rooms WHERE guild_id = ? AND owner_id = ?", (room.guild, room.owner))
            self.db.execute("DELETE FROM room_guests WHERE guild_id = ? AND owner_id = ?", (room.guild, room.owner))

    def invite(self, room: Room, by: int, users: list[int]) -> list[int]:
        """全部都能邀請才會加入，回傳新加入的人。"""
        room = self.of(room.guild, room.owner) or room
        self.need_manager(room, by)
        if room.closes:
            raise RoomError("目前沒有房子，頻道已經鎖定。買或租一間房子就會恢復。")
        new = [u for u in dict.fromkeys(users) if u != room.owner and u not in room.guests]
        if not new:
            raise RoomError("他們已經住在這裡了。")
        for user in new:
            if self.family.blocked(room.guild, by, user) or self.family.blocked(room.guild, room.owner, user):
                raise RoomError(f"不能邀請 <@{user}>，你們其中一方封鎖了對方。")
        partner = self.family.partner(room.guild, room.owner)
        adding = sum(not partner or u != partner[0] for u in new)
        capacity = self.capacity(room.guild, room.owner)
        if adding and self.used(room) + adding > capacity:
            raise RoomError(f"房子最多邀請 {capacity} 人，現在有 {self.used(room)} 人。換大一點的房子可以增加。")
        with self.db:
            self.db.executemany("INSERT INTO room_guests VALUES (?, ?, ?)", [(room.guild, room.owner, u) for u in new])
        return new

    def take_out(self, room: Room, user: int) -> None:
        with self.db:
            if not self.db.execute("DELETE FROM room_guests WHERE guild_id = ? AND owner_id = ? AND user_id = ?", (room.guild, room.owner, user)).rowcount:
                raise RoomError("他不住在這裡。")

    def put_back(self, room: Room, user: int) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO room_guests VALUES (?, ?, ?)", (room.guild, room.owner, user))

    def set_closes(self, room: Room, closes: int) -> None:
        with self.db:
            self.db.execute("UPDATE rooms SET closes = ? WHERE guild_id = ? AND owner_id = ?", (closes, room.guild, room.owner))

    def resume(self, now: int) -> None:
        """機器人停止期間沒辦法處理，重新啟動後至少再等一天才刪除。"""
        with self.db:
            self.db.execute("UPDATE rooms SET closes = MAX(closes, ?) WHERE closes > 0", (now + DAY,))
