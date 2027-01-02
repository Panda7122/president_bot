"""結婚與領養。每個伺服器分開計算，每人最多一位配偶、一位家長。"""

from dataclasses import dataclass

from .wallet import InsufficientFunds, UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS marriages (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, partner_id INTEGER NOT NULL, since INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS parents (
    guild_id INTEGER NOT NULL, child_id INTEGER NOT NULL, parent_id INTEGER NOT NULL, since INTEGER NOT NULL,
    PRIMARY KEY (guild_id, child_id)
);
CREATE TABLE IF NOT EXISTS family_blocks (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, target_id)
);
CREATE TABLE IF NOT EXISTS family_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, kind TEXT NOT NULL,
    sender_id INTEGER NOT NULL, target_id INTEGER NOT NULL, expires INTEGER NOT NULL, UNIQUE (guild_id, sender_id)
);
CREATE TABLE IF NOT EXISTS divorces (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, until INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""
DAY = 86400
MARRY, ADOPT = "求婚", "領養"
PRICES = {MARRY: 5000, ADOPT: 1000}  # 對方答應時由提出的人付
REQUEST_SECONDS = DAY
REMARRY_SECONDS = 10 * 3600  # 提出離婚的人多久後才能再婚
MAX_CHILDREN = 5
DAILY_PERCENT = 20  # 已婚者的簽到加成


class FamilyError(UserError):
    pass


@dataclass(frozen=True)
class Request:
    id: int
    guild: int
    kind: str
    sender: int
    target: int
    expires: int


class Ties:
    """某個伺服器目前所有的家庭關係。"""

    def __init__(self, partners: dict[int, int], parents: dict[int, int]):
        self.partners, self.parents = partners, parents
        self._children: dict[int, list[int]] = {}
        for child, parent in parents.items():
            self._children.setdefault(parent, []).append(child)

    def partner(self, user: int | None) -> int | None:
        return self.partners.get(user)

    def parent(self, user: int | None) -> int | None:
        return self.parents.get(user)

    def children(self, user: int | None) -> list[int]:
        return self._children.get(user, [])

    def household(self, user: int) -> list[int]:
        """自己與配偶的所有孩子。"""
        return self.children(user) + self.children(self.partner(user))

    def siblings(self, user: int) -> list[int]:
        return [x for x in self.children(self.parent(user)) if x != user]

    def ancestors(self, user: int) -> set[int]:
        found = set()
        while (user := self.parent(user)) is not None and user not in found:
            found.add(user)
        return found

    def descendants(self, user: int) -> set[int]:
        found, queue = set(), [user]
        while queue:
            new = set(self.children(queue.pop())) - found
            found |= new
            queue += new
        return found

    def related(self, a: int, b: int) -> bool:
        """直系親屬、兄弟姊妹，或長輩的兄弟姊妹。"""
        up_a, up_b = self.ancestors(a), self.ancestors(b)
        return b in up_a or a in up_b or self.parent(b) in up_a or self.parent(a) in up_b


class Family:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    # ---------- 查詢 ----------
    def ties(self, guild: int) -> Ties:
        return Ties(
            dict(self.db.execute("SELECT user_id, partner_id FROM marriages WHERE guild_id = ?", (guild,))),
            dict(self.db.execute("SELECT child_id, parent_id FROM parents WHERE guild_id = ? ORDER BY since, rowid", (guild,))),
        )

    def partner(self, guild: int, user: int) -> tuple[int, int] | None:
        """(配偶, 結婚時間)"""
        return self.db.execute("SELECT partner_id, since FROM marriages WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()

    def daily_bonus(self, guild: int, user: int, reward: int) -> int:
        return reward * DAILY_PERCENT // 100 if self.partner(guild, user) else 0

    def blocked(self, guild: int, a: int, b: int) -> bool:
        """任何一方封鎖都算。"""
        return self.db.execute(
            "SELECT 1 FROM family_blocks WHERE guild_id = ? AND (user_id, target_id) IN (VALUES (?, ?), (?, ?))", (guild, a, b, b, a)
        ).fetchone() is not None

    def request(self, request_id: int, now: int) -> Request | None:
        row = self.db.execute(
            "SELECT id, guild_id, kind, sender_id, target_id, expires FROM family_requests WHERE id = ? AND expires > ?", (request_id, now)
        ).fetchone()
        return row and Request(*row)

    def check(self, guild: int, kind: str, sender: int, target: int, now: int) -> None:
        """提出與答應時都會檢查，因為這段時間關係可能已經改變。"""
        if sender == target:
            raise FamilyError("不能選自己。")
        if self.blocked(guild, sender, target):
            raise FamilyError("你們其中一方封鎖了對方。")
        ties = self.ties(guild)
        if kind == MARRY:
            for user in (sender, target):
                if ties.partner(user):
                    raise FamilyError(f"<@{user}> 已經結婚了。")
                row = self.db.execute("SELECT until FROM divorces WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()
                if row and row[0] > now:
                    raise FamilyError(f"<@{user}> 剛離婚，<t:{row[0]}:R> 才能再婚。")
            if ties.related(sender, target):
                raise FamilyError("近親不能結婚。")
            return
        if ties.parent(target):
            raise FamilyError(f"<@{target}> 已經有家長了。")
        if len(ties.children(sender)) >= MAX_CHILDREN:
            raise FamilyError(f"每人最多領養 {MAX_CHILDREN} 個孩子。")
        elders = ties.ancestors(sender) | {sender}
        if target in elders:
            raise FamilyError("不能領養自己的長輩。")
        # 領養後，對方全家都成為自己的後代，不能因此出現近親夫妻
        joining = ties.descendants(target) | {target}
        if any(ties.partner(x) in elders for x in joining) or ties.partner(target) in ties.descendants(sender):
            raise FamilyError("對方或對方的晚輩和你家的人是夫妻，不能領養。")

    # ---------- 提出與答應 ----------
    def propose(self, guild: int, kind: str, sender: int, target: int, now: int) -> Request:
        """每人同時只有一個請求，新的會取代舊的。"""
        self.check(guild, kind, sender, target, now)
        price = PRICES[kind]
        if (balance := self.wallet.balance(guild, sender)) < price:
            raise FamilyError(f"{kind}需要 {price:,} 元，你只有 {balance:,} 元。")
        with self.db:
            self.db.execute("DELETE FROM family_requests WHERE expires <= ?", (now,))
            request_id = self.db.execute(
                "INSERT OR REPLACE INTO family_requests (guild_id, kind, sender_id, target_id, expires) VALUES (?, ?, ?, ?, ?)",
                (guild, kind, sender, target, now + REQUEST_SECONDS),
            ).lastrowid
        return Request(request_id, guild, kind, sender, target, now + REQUEST_SECONDS)

    def accept(self, request_id: int, user: int, now: int) -> Request:
        """扣款與建立關係在同一筆交易，同時按兩次也只會成立一次。"""
        request = self.request(request_id, now)
        if request is None:
            raise FamilyError("這個請求已經失效了。")
        if user != request.target:
            raise FamilyError("這不是給你的。")
        guild, sender = request.guild, request.sender
        self.check(guild, request.kind, sender, user, now)
        with self.db:
            try:
                self.wallet._change(guild, sender, -PRICES[request.kind], "婚禮" if request.kind == MARRY else "領養手續")
            except InsufficientFunds:
                raise FamilyError(f"<@{sender}> 的錢不夠付 {PRICES[request.kind]:,} 元，暫時不能完成。") from None
            if request.kind == MARRY:
                self.db.executemany("INSERT INTO marriages VALUES (?, ?, ?, ?)", [(guild, sender, user, now), (guild, user, sender, now)])
            else:
                self.db.execute("INSERT INTO parents VALUES (?, ?, ?, ?)", (guild, user, sender, now))
            self.db.execute("DELETE FROM family_requests WHERE id = ?", (request_id,))
        return request

    def cancel(self, request_id: int, user: int, now: int) -> Request:
        """提出的人收回，或對方拒絕。"""
        request = self.request(request_id, now)
        if request is None:
            raise FamilyError("這個請求已經失效了。")
        if user not in (request.sender, request.target):
            raise FamilyError("這和你無關。")
        with self.db:
            self.db.execute("DELETE FROM family_requests WHERE id = ?", (request_id,))
        return request

    # ---------- 結束關係 ----------
    def divorce(self, guild: int, user: int, now: int) -> int:
        """單方面就能離婚，回傳前配偶。"""
        found = self.partner(guild, user)
        if found is None:
            raise FamilyError("你還沒有結婚。")
        with self.db:
            self.db.execute("DELETE FROM marriages WHERE guild_id = ? AND user_id IN (?, ?)", (guild, user, found[0]))
            self.db.execute("INSERT OR REPLACE INTO divorces VALUES (?, ?, ?)", (guild, user, now + REMARRY_SECONDS))
        return found[0]

    def disown(self, guild: int, parent: int, child: int) -> None:
        with self.db:
            if not self.db.execute("DELETE FROM parents WHERE guild_id = ? AND child_id = ? AND parent_id = ?", (guild, child, parent)).rowcount:
                raise FamilyError(f"<@{child}> 不是你的孩子。")

    def run_away(self, guild: int, child: int) -> int:
        with self.db:
            row = self.db.execute("DELETE FROM parents WHERE guild_id = ? AND child_id = ? RETURNING parent_id", (guild, child)).fetchone()
        if row is None:
            raise FamilyError("你沒有家長。")
        return row[0]

    def block(self, guild: int, user: int, target: int) -> None:
        if user == target:
            raise FamilyError("不能選自己。")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO family_blocks VALUES (?, ?, ?)", (guild, user, target))
            self.db.execute(
                "DELETE FROM family_requests WHERE guild_id = ? AND (sender_id, target_id) IN (VALUES (?, ?), (?, ?))", (guild, user, target, target, user)
            )

    def unblock(self, guild: int, user: int, target: int) -> None:
        with self.db:
            if not self.db.execute("DELETE FROM family_blocks WHERE guild_id = ? AND user_id = ? AND target_id = ?", (guild, user, target)).rowcount:
                raise FamilyError("你沒有封鎖這個人。")
