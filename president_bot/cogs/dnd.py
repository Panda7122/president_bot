"""龍與地下城：角色卡、擲骰與組隊冒險。"""

import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from ..dnd.adventure import Adventure, Enemy, Hero
from ..dnd.character import GEAR_PRICES, MAX_LEVEL, MAX_POTIONS, MAX_ROLLS, POTION_PRICE, Character, Characters, level_exp
from ..dnd.content import ABILITIES, Dungeon, world
from ..dnd.dice import d20, roll
from ..town import Town
from ..wallet import UserError
from .boards import whisper
from .casino import LOSE, PLAYING, WIN, pause
from .panel import OwnPanel

log = logging.getLogger(__name__)
Style = discord.ButtonStyle
KEY = "地下城"
WIN_COOLDOWN, LOSE_COOLDOWN = 3 * 3_600, 3_600
SKILL_TEXT = {
    "double": "連續攻擊兩次", "sneak": "優勢攻擊，額外 {} 傷害", "blast": "對所有敵人造成 {} 傷害，豁免成功減半",
    "volley": "攻擊所有敵人各一次", "heal": "治療受傷最重的隊友 {}，倒下的會站起來",
    "rage": "攻擊一次，這場戰鬥傷害增加、受傷減少三成", "inspire": "攻擊一次，這場戰鬥全隊攻擊多加 1d4",
}


def bar(hp: int, full: int) -> str:
    filled = -(-hp * 5 // full)
    return "🟩" * filled + "⬛" * (5 - filled)


def sheet_lines(c: Character) -> list[str]:
    job, here = c.job, level_exp(c.level)
    exp = "已滿級" if c.level == MAX_LEVEL else f"經驗 {c.exp - here}/{level_exp(c.level + 1) - here}"
    return [
        f"{c.race.emoji} {c.race.name} {job.emoji} **{job.name}** **{c.level}** 級（{exp}）",
        f"❤️ 生命 {c.max_hp}　🛡️ 護甲 {c.ac}　🏆 通關 {c.wins} 次",
        "　".join(f"{a} **{c.scores[a]}**（{c.mod(a):+d}）{'★' if a in job.trained else ''}" for a in ABILITIES),
        f"⚔️ {job.weapon}+{c.weapon}：命中 {c.attack:+d}，傷害 {c.tier}×{job.dice}{c.mod(job.main) + c.weapon:+d}",
        f"✨ {job.skill}（每次冒險 {c.skill_uses} 次）：{SKILL_TEXT[job.skill_type].format(job.skill_dice)}",
        f"🛡️ 防具 +{c.armor}　🧪 治療藥水 {c.potions}/{MAX_POTIONS}",
    ]


class CharacterPanel(OwnPanel):
    def __init__(self, characters: Characters, interaction: discord.Interaction):
        self.characters, self.race, self.job, self.leaving = characters, None, None, False
        super().__init__(characters.wallet, interaction)

    @property
    def character(self) -> Character | None:
        return self.characters.get(self.guild, self.user)

    def build(self) -> None:
        self.clear_items()
        if c := self.character:
            for slot, name, emoji, row in (("weapon", "武器", "⚔️", 0), ("armor", "防具", "🛡️", 0)):
                if (now := getattr(c, slot)) < len(GEAR_PRICES):
                    self.press(f"{name} +{now + 1}（{GEAR_PRICES[now]:,} 元）", Style.primary, emoji, row, lambda slot=slot, name=name: self.upgrade(slot, name))
            self.press(f"買藥水（{POTION_PRICE} 元）", Style.success, "🧪", 0, self.potion)
            self.press("確定退休，刪除角色" if self.leaving else "退休", Style.danger, "🚪", 1, self.retire)
            return
        w = self.characters.world
        self.select("選擇種族", [
            discord.SelectOption(label=f"{r.name}（{'、'.join(f'{k}+{v}' for k, v in r.bonus) if len(r.bonus) < 6 else '全部 +1'}）", value=r.id, emoji=r.emoji, description=r.text or None, default=r is self.race)
            for r in w.races.values()
        ], 0, self.pick_race)
        self.select("選擇職業", [
            discord.SelectOption(label=f"{j.name}（{j.main}・{j.skill}）", value=j.id, emoji=j.emoji, description=j.text or None, default=j is self.job) for j in w.jobs.values()
        ], 1, self.pick_job)
        rolled, dice = self.characters.draft(self.guild, self.user)
        if rolled < MAX_ROLLS:
            self.press(f"{'重擲' if dice else '擲'}屬性（剩 {MAX_ROLLS - rolled} 次）", Style.primary, "🎲", 2, self.roll)
        if dice and self.race and self.job:
            self.press("建立角色", Style.success, "✅", 2, self.create)

    def press(self, label: str, style: Style, emoji: str, row: int, action) -> None:
        async def callback(interaction: discord.Interaction):
            if action != self.retire:
                self.leaving = False
            await self.perform(interaction, action)

        self.button(label, style, emoji, callback, row)

    def pick_race(self, value: str) -> str:
        self.race = self.characters.world.races[value]
        return ""

    def pick_job(self, value: str) -> str:
        self.job = self.characters.world.jobs[value]
        return ""

    def roll(self) -> str:
        return "🎲 擲出 " + "、".join(map(str, self.characters.roll(self.guild, self.user)))

    def create(self) -> str:
        self.characters.create(self.guild, self.user, self.race, self.job)
        return "🎉 角色建立完成！用 `/地下城 冒險` 出發吧。"

    def upgrade(self, slot: str, name: str) -> str:
        return f"✅ {name}強化到 +{self.characters.upgrade(self.guild, self.user, slot)}"

    def potion(self) -> str:
        return f"✅ 現在有 {self.characters.buy_potion(self.guild, self.user)} 瓶藥水"

    def retire(self) -> str:
        if not self.leaving:
            self.leaving = True
            return "⚠️ 退休會刪除角色的等級、裝備和藥水，無法復原。再按一次確定。"
        self.leaving = False
        self.characters.retire(self.guild, self.user)
        return "👋 你的角色退休了，可以重新建立一個。"

    def embed(self) -> discord.Embed:
        if c := self.character:
            lines = sheet_lines(c) + ["", "★ 是擅長的屬性，檢定時有額外加值。"]
        else:
            _, dice = self.characters.draft(self.guild, self.user)
            lines = [
                "選擇種族和職業，再擲屬性，就能建立角色。",
                f"每項屬性擲 4 顆六面骰取最高 3 顆，最多擲 {MAX_ROLLS} 次，只留最後一次。數字會依職業自動分配。",
            ]
            if dice:
                lines.append("\n🎲 目前的數字：" + "、".join(map(str, dice)))
            if dice and self.race and self.job:
                scores = self.characters.assign(dice, self.race, self.job)
                lines.append("　".join(f"{a} **{scores[a]}**" for a in ABILITIES))
        if self.note:
            lines.append(f"\n{self.note}")
        return discord.Embed(title=f"📜 {discord.utils.escape_markdown(self.owner)} 的角色", description="\n".join(lines), color=PLAYING)


class Expedition(discord.ui.View):
    """一次冒險。時間可能超過 15 分鐘，所以用機器人的身分編輯訊息。"""

    LOBBY_SECONDS = 90.0
    TURN_SECONDS = 45.0
    IDLE_SECONDS = 4.0  # 連續逾時兩次的人，之後只等這麼久
    MAX_PARTY = 5
    LOG_LINES = 10

    def __init__(self, characters: Characters, town: Town, interaction: discord.Interaction, dungeon: Dungeon):
        super().__init__(timeout=None)
        self.characters, self.town, self.origin, self.dungeon = characters, town, interaction, dungeon
        self.guild, self.host = interaction.guild_id, interaction.user.id
        self.party: list[int] = [self.host]
        self.adventure: Adventure | None = None
        self.message = None
        self.started = self.cancelled = self.waiting = False
        self.changed = asyncio.Event()
        self.until = time.time() + self.LOBBY_SECONDS
        self.step = 0  # 每次等待玩家都會加一，舊按鈕因此失效
        self.choice: tuple[int, str | int] | None = None
        self.target: int | None = None
        self.idle: dict[int, int] = {}
        self.pictured: str | None = None
        self.result = ""
        for label, style, emoji, callback in (
            ("加入／退出", Style.primary, "🙋", self.press_join), ("出發", Style.success, "⚔️", self.press_start), ("取消", Style.secondary, "✖️", self.press_cancel),
        ):
            self.add_button(label, style, emoji, callback)

    def add_button(self, label: str, style: Style, emoji: str | None, callback, disabled: bool = False) -> None:
        item = discord.ui.Button(label=label[:80], style=style, emoji=emoji, disabled=disabled)
        item.callback = callback
        self.add_item(item)

    # ---------- 集合 ----------
    def check_ready(self, user: int) -> Character:
        """確認可以出發，不行時丟出原因。"""
        character = self.characters.need(self.guild, user)
        if (until := self.town.ready_at(self.guild, user, KEY)) > time.time():
            raise UserError(f"還在休息，<t:{until}:R> 才能再冒險。")
        return character

    async def press_join(self, interaction: discord.Interaction):
        user = interaction.user.id
        if self.started or self.cancelled:
            await whisper(interaction, "他們已經出發了。")
        elif user == self.host:
            await whisper(interaction, "你是隊長，不想去的話請按取消。")
        elif user in self.party:
            self.party.remove(user)
            self.changed.set()
            await whisper(interaction, "你退出了隊伍。")
        elif len(self.party) >= self.MAX_PARTY:
            await whisper(interaction, "隊伍已滿。")
        else:
            try:
                self.check_ready(user)
            except UserError as error:
                await whisper(interaction, str(error))
                return
            self.party.append(user)
            self.changed.set()
            await whisper(interaction, "你加入了隊伍。")

    async def press_start(self, interaction: discord.Interaction):
        if interaction.user.id != self.host:
            await whisper(interaction, "只有隊長可以出發。")
            return
        self.started = True
        self.changed.set()
        await interaction.response.defer()

    async def press_cancel(self, interaction: discord.Interaction):
        if interaction.user.id != self.host:
            await whisper(interaction, "只有隊長可以取消。")
            return
        self.cancelled = not self.started
        self.changed.set()
        await interaction.response.defer()

    async def wait(self, seconds: float) -> bool:
        """等到有變化為止，逾時回傳 False。"""
        try:
            await asyncio.wait_for(self.changed.wait(), max(0.0, seconds))
        except TimeoutError:
            return False
        self.changed.clear()
        return True

    def heroes(self) -> list[Hero]:
        """出發時再確認一次，因為有人可能同時報名了別隊或已經退休。"""
        found = []
        for user in self.party:
            try:
                character = self.check_ready(user)
            except UserError:
                continue
            found.append(Hero(user, character, character.potions))
        return found

    # ---------- 畫面 ----------
    def hero_line(self, h: Hero) -> str:
        now = self.adventure.state == "fight" and self.adventure.current is h
        state = "🪦 已離開" if h.dead else "💫 倒下" if not h.up else f"{bar(h.hp, h.sheet.max_hp)} {h.hp}/{h.sheet.max_hp}"
        marks = ("🛡️" if h.guard else "") + ("💢" if h.rage else "")
        return f"{'👉 ' if now else ''}{h.sheet.job.emoji} <@{h.user}> Lv{h.sheet.level} {state} ✨{h.uses} 🧪{h.potions} {marks}"

    def embed(self) -> discord.Embed:
        d, a = self.dungeon, self.adventure
        title = f"{d.emoji} {d.name}"
        if a is None:
            lines = []
            for user in self.party:
                c = self.characters.get(self.guild, user)
                lines.append(f"{c.job.emoji} <@{user}> Lv{c.level} {c.race.name}{c.job.name}" if c else f"<@{user}>")
            text = (
                f"*{d.text}*\n\n建議等級 **{d.level}**，{len(self.party)}/{self.MAX_PARTY} 人\n通關獎勵：每人 **{d.gold:,}** 元、{d.exp} 經驗\n"
                f"還沒有角色的人先用 `/地下城 角色` 建立。<t:{int(self.until)}:R> 出發\n\n" + "\n".join(lines)
            )
            return discord.Embed(title=title, description=text, color=PLAYING)
        log_text = "\n".join(a.log[-self.LOG_LINES:])
        while len(log_text) > 2_000 and "\n" in log_text:
            log_text = log_text.split("\n", 1)[1]
        parts = [f"第 {a.room + 1}/{len(a.plan)} 個房間　💰 獎金 {a.gold}%", log_text[-2_000:]]
        if a.state == "event":
            best = "\n".join(f"{i}. {o.text}（{o.ability}，難度 {o.dc + d.dc}）" for i, o in enumerate(a.event.options, 1))
            parts.append(f"**{a.event.text}**\n{best}\n任何一位隊員都能選，由按下的人擲骰。<t:{int(self.until)}:R> 自動選擇")
        elif a.state == "fight":
            marks = ("🌟 祝福" if a.blessed else "") + ("　🎵 激勵" if a.inspired else "")
            parts.append("\n".join(f"{'👉 ' if a.current is e else ''}{e.kind.emoji} {e.name} {bar(e.hp, e.max_hp)} {e.hp}/{e.max_hp}" for e in a.targets) + (f"\n{marks}" if marks else ""))
            if isinstance(a.current, Hero) and self.waiting:
                parts.append(f"輪到 <@{a.current.user}>，<t:{int(self.until)}:R> 自動行動")
        parts.append("\n".join(self.hero_line(h) for h in a.heroes.values()))
        if self.result:
            parts.append(self.result)
        embed = discord.Embed(title=title, description="\n\n".join(parts), color={"won": WIN, "lost": LOSE}.get(a.state, PLAYING))
        if self.pictured:
            embed.set_thumbnail(url=f"attachment://{self.pictured}")
        return embed

    def picture(self) -> list[discord.File] | None:
        """換怪物時回傳新圖片，不用換時回傳 None。"""
        a = self.adventure
        image = a.targets[0].kind.image if a.state == "fight" and a.targets else a.dungeon.boss.image if a.state == "won" else None
        name = image.name if image else None
        if name == self.pictured:
            return None
        self.pictured = name
        return [discord.File(image, name)] if image else []

    async def show(self) -> None:
        files = self.picture() if self.adventure else None
        extra = {} if files is None else {"attachments": files}
        await self.message.edit(embed=self.embed(), view=self if self.children else None, **extra)

    # ---------- 冒險 ----------
    def choose(self, value: str | int, step: int, allowed):
        async def callback(interaction: discord.Interaction):
            if step != self.step or self.choice or not self.waiting:
                await whisper(interaction, "已經太晚了。")
            elif problem := allowed(interaction.user.id):
                await whisper(interaction, problem)
            else:
                self.choice = (interaction.user.id, value)
                self.idle[interaction.user.id] = 0
                self.changed.set()
                await interaction.response.defer()

        return callback

    def may_attempt(self, user: int) -> str:
        hero = self.adventure.heroes.get(user)
        return "你不是這次冒險的隊員。" if hero is None else "" if hero.up else "你倒下了，讓隊友決定吧。"

    def may_act(self, user: int) -> str:
        return "" if self.adventure.current.user == user else "還沒輪到你。" if user in self.adventure.heroes else "你不是這次冒險的隊員。"

    async def ask(self, seconds: float) -> tuple[int, str | int] | None:
        """顯示按鈕並等待選擇，逾時回傳 None。"""
        self.choice, self.waiting, self.until = None, True, time.time() + seconds
        self.changed.clear()
        await self.show()
        while self.choice is None and await self.wait(self.until - time.time()):
            pass
        self.waiting = False
        self.clear_items()
        return self.choice

    async def do_event(self) -> None:
        a = self.adventure
        self.step += 1
        self.clear_items()
        for i, option in enumerate(a.event.options):
            self.add_button(f"{i + 1}. {option.text}", Style.primary, None, self.choose(i, self.step, self.may_attempt))
        chosen = await self.ask(self.TURN_SECONDS)
        if chosen is None:
            hero, i = max(((h, i) for h in a.standing for i in range(3)), key=lambda x: a.check(x[0], a.event.options[x[1]])[0] - a.event.options[x[1]].dc)
            chosen = (hero.user, i)
        a.attempt(*chosen)

    async def do_turn(self, hero: Hero) -> None:
        a = self.adventure
        self.step += 1
        self.target = None
        self.clear_items()
        job = hero.sheet.job
        for value, label, style, emoji, off in (
            ("attack", job.weapon, Style.danger, job.emoji, False), ("skill", f"{job.skill}（{hero.uses}）", Style.primary, "✨", not hero.uses),
            ("potion", f"藥水（{hero.potions}）", Style.success, "🧪", not hero.potions), ("guard", "防禦", Style.secondary, "🛡️", False),
        ):
            self.add_button(label, style, emoji, self.choose(value, self.step, self.may_act), off)
        if len(a.targets) > 1:
            self.add_targets()
        chosen = await self.ask(self.IDLE_SECONDS if self.idle.get(hero.user, 0) >= 2 else self.TURN_SECONDS)
        if chosen is None:
            self.idle[hero.user] = self.idle.get(hero.user, 0) + 1
        action = chosen[1] if chosen else a.suggest()
        if action == "potion" and not self.characters.drink(self.guild, hero.user):
            hero.potions, action = 0, "attack"  # 途中退休就沒有藥水了
        a.act(hero.user, action, self.target)

    def add_targets(self) -> None:
        a, step = self.adventure, self.step
        menu = discord.ui.Select(placeholder="選擇目標（不選則打血量最低的）", row=1, options=[
            discord.SelectOption(label=f"{e.name}（{e.hp}/{e.max_hp}）", value=str(i), emoji=e.kind.emoji) for i, e in enumerate(a.enemies) if e.hp > 0
        ])

        async def callback(interaction: discord.Interaction):
            if step != self.step or not self.waiting:
                await whisper(interaction, "已經太晚了。")
            elif problem := self.may_act(interaction.user.id):
                await whisper(interaction, problem)
            else:
                self.target = int(menu.values[0])
                await interaction.response.defer()

        menu.callback = callback
        self.add_item(menu)

    async def play(self) -> None:
        a = self.adventure
        while a.state in ("event", "fight"):
            if a.state == "event":
                await self.do_event()
            elif isinstance(a.current, Hero):
                await self.do_turn(a.current)
            else:
                room = a.room
                while a.state == "fight" and a.room == room and isinstance(a.current, Enemy):
                    a.foe_turn()
                if a.state == "fight":
                    continue  # 輪到玩家時會更新畫面
            if a.state == "fight" and isinstance(a.current, Enemy):
                await self.show()
                await pause(1.5)

    def finish(self) -> None:
        a = self.adventure
        prizes, won = a.prizes(), a.state == "won"
        raised = self.characters.reward(self.guild, prizes, won)
        if won:
            until = int(time.time() + WIN_COOLDOWN)
            for user in prizes:
                self.town.set_cooldown(self.guild, user, KEY, until)
        lines = [f"<@{u}> " + (f"**{gold:,}** 元、" if gold else "") + f"{exp} 經驗" + (f"，🎉 升到 **{raised[u]}** 級！" if u in raised else "") for u, (gold, exp) in prizes.items()]
        self.result = ("🏆 **通關！**" if won else "💀 **冒險失敗，隊伍被村民救了回去。**") + "\n" + "\n".join(lines)

    async def run(self) -> None:
        await self.origin.response.send_message(embed=self.embed(), view=self)
        sent = await self.origin.original_response()
        self.message = self.origin.client.get_partial_messageable(self.origin.channel_id).get_partial_message(sent.id)
        try:
            while not (self.started or self.cancelled) and await self.wait(self.until - time.time()):
                if not (self.started or self.cancelled):
                    await self.show()
            self.started = True
            self.clear_items()
            heroes = [] if self.cancelled else self.heroes()
            if not heroes:
                text = "冒險取消了。" if self.cancelled else "沒有人能出發，冒險取消了。"
                await self.message.edit(embed=discord.Embed(title=f"{self.dungeon.emoji} {self.dungeon.name}", description=text, color=LOSE), view=None)
                return
            until = int(time.time() + LOSE_COOLDOWN)
            for h in heroes:
                self.town.set_cooldown(self.guild, h.user, KEY, until)
            self.adventure = Adventure(self.characters.world, self.dungeon, heroes)
            await self.play()
            self.finish()
            await self.show()
        except discord.NotFound:
            log.info("冒險的訊息被刪除，冒險中止")
        finally:
            self.stop()


@app_commands.guild_only()
class DndCog(commands.GroupCog, group_name="地下城", group_description="DND：建立角色、擲骰、組隊冒險"):
    def __init__(self, bot):
        self.characters, self.town = Characters(bot.wallet, world()), Town(bot.wallet)
        self.running: set[int] = set()

    @app_commands.command(name="角色", description="建立或查看你的 DND 角色、強化裝備、買藥水")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="查看其他成員的角色")
    async def character(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if member and member.id != interaction.user.id:
            found = self.characters.get(interaction.guild_id, member.id)
            text = "\n".join(sheet_lines(found)) if found else "這位成員還沒有角色。"
            await interaction.response.send_message(embed=discord.Embed(
                title=f"📜 {discord.utils.escape_markdown(member.display_name)} 的角色", description=text, color=PLAYING))
            return
        panel = CharacterPanel(self.characters, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel)

    @app_commands.command(name="冒險", description="組隊闖地下城，1 到 5 人")
    @app_commands.rename(name="地點")
    @app_commands.choices(name=[app_commands.Choice(name=f"{d.name}（建議 {d.level} 級，{d.gold:,} 元）", value=d.id) for d in world().dungeons.values()])
    async def adventure(self, interaction: discord.Interaction, name: str):
        if interaction.channel_id in self.running:
            await whisper(interaction, "這個頻道已經有一場冒險，請等它結束或到別的頻道。")
            return
        expedition = Expedition(self.characters, self.town, interaction, world().dungeons[name])
        expedition.check_ready(interaction.user.id)
        self.running.add(interaction.channel_id)
        try:
            await expedition.run()
        finally:
            self.running.discard(interaction.channel_id)

    @app_commands.command(name="擲骰", description="擲任何骰子，例如 d20、2d6+3、4d6kh3")
    @app_commands.rename(text="骰子", mode="方式", reason="原因")
    @app_commands.describe(text="預設 d20", mode="d20 擲兩次取高或取低，後面可以加減數字", reason="例如：說服守衛")
    @app_commands.choices(mode=[app_commands.Choice(name="優勢（取高）", value=1), app_commands.Choice(name="劣勢（取低）", value=-1)])
    async def dice(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 60] = "d20", mode: int = 0, reason: app_commands.Range[str, 1, 100] = ""):
        result = roll(text)
        total, detail, natural = result.total, result.detail, result.natural
        if mode:
            if natural is None:
                raise UserError("優勢和劣勢只能用在一顆 d20，例如 d20+5。")
            picked = d20(0), natural
            kept = (max if mode > 0 else min)(picked)
            total, natural = total - natural + kept, kept
            detail = f"{'優勢' if mode > 0 else '劣勢'} [{picked[0]}, {picked[1]}] 取 {kept}" + (f"，調整 {total - kept:+d}" if total != kept else "")
        mark = {20: "\n🌟 **大成功！**", 1: "\n💀 **大失敗！**"}.get(natural, "")
        title = f"🎲 {reason or text}"
        text = f"{interaction.user.mention} 擲出 **{total:,}**{mark}\n{detail if len(detail) < 1_500 else '（骰子太多，省略明細）'}"
        await interaction.response.send_message(embed=discord.Embed(title=title, description=text, color=WIN if natural == 20 else LOSE if natural == 1 else PLAYING))


async def setup(bot):
    await bot.add_cog(DndCog(bot))
