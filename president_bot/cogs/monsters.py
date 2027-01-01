import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..catalog import ELEMENTS, MAX_SKILL_LEVEL, Skill, catalog
from ..games.casino import rng
from ..hunters import MAX_LEVEL, RESET_PRICE, Hunter, HunterError, Hunters, level_exp
from ..monsters import BattleError, Fight, Fighter, Monsters
from ..stores import Settings
from ..wallet import UserError
from .boards import admin_only, whisper
from .casino import LOSE, PLAYING, WIN
from .panel import OwnPanel

log = logging.getLogger(__name__)
Style = discord.ButtonStyle
SHOWN = 10  # 畫面上最多列出幾個人
EFFECTS = {"break": "🪓 破甲", "boost": "🎶 全隊強化", "shield": "🏰 全隊減傷", "taunt": "😤 嘲諷"}
SETTING = "monster_channel"
INTERVAL = (30 * 60, 90 * 60)  # 兩隻怪物之間的秒數
CHAT_SECONDS = 600  # 最近這段時間有人聊天才會出現


def describe(skill: Skill, level: int) -> str:
    """技能在這個等級的效果。"""
    power = skill.at(level)
    text = {
        "hit": f"造成普通攻擊 {power}% 的傷害" + (f"，連續 {skill.hits} 次" if skill.hits > 1 else ""),
        "poison": f"攻擊一次，之後 {skill.seconds} 秒內每 5 秒造成 {power}% 的傷害",
        "stun": f"造成 {power}% 的傷害並暈眩怪物，可以打斷大招",
        "break": f"攻擊一次，{skill.seconds} 秒內怪物受到的傷害 +{power}%",
        "taunt": f"攻擊一次，{skill.seconds} 秒內怪物只打你，你受到的傷害 -{power}%",
        "shield": f"{skill.seconds} 秒內全隊受到的傷害 -{power}%",
        "heal": f"受傷最重的隊友恢復 {power} 點血，等級越高越多，倒下的會站起來",
        "boost": f"{skill.seconds} 秒內全隊傷害 +{power}%",
        "damage": f"被動：傷害 +{power}%", "crit": f"被動：爆擊率 +{power}%", "dodge": f"被動：{power}% 機率閃開攻擊",
        "tough": f"被動：血量 +{power}%", "healing": f"被動：治療量 +{power}%",
    }[skill.type]
    return text + (f"，冷卻 {skill.cooldown} 秒" if skill.cooldown else "")


class HunterPanel(OwnPanel):
    def __init__(self, hunters: Hunters, interaction: discord.Interaction):
        self.hunters, self.resetting = hunters, False
        super().__init__(hunters.wallet, interaction)

    @property
    def hunter(self) -> Hunter | None:
        return self.hunters.current(self.guild, self.user)

    def build(self) -> None:
        self.clear_items()
        hunter, jobs = self.hunter, self.hunters.catalog.hunters.values()
        self.select("選擇或更換職業", [
            discord.SelectOption(
                label=f"{j.name}（{j.element}・{self.hunters.of(self.guild, self.user, j).level} 級）", value=j.id, emoji=j.emoji, description=j.text or None,
                default=bool(hunter) and j is hunter.job,
            ) for j in jobs
        ], 0, self.choose)
        if hunter is None:
            return
        self.select("學習或升級技能", [
            discord.SelectOption(label=f"{s.name} {n} → {n + 1} 級", value=str(i), emoji=s.emoji, description=describe(s, n + 1)[:100])
            for i, (s, n) in enumerate(zip(hunter.job.skills, hunter.skills)) if hunter.points and n < MAX_SKILL_LEVEL and hunter.level >= s.level
        ], 1, self.learn)
        if any(hunter.skills):
            async def reset(interaction: discord.Interaction):
                await self.perform(interaction, self.reset)

            self.button(f"確定花 {RESET_PRICE} 元重置" if self.resetting else f"重置技能（{RESET_PRICE} 元）", Style.danger, "🔄", reset, 2)

    def choose(self, value: str) -> str:
        self.resetting = False
        if (job := self.hunters.catalog.hunters.get(value)) is None:
            raise HunterError("沒有這個職業。")
        self.hunters.choose(self.guild, self.user, job)
        return f"✅ 你現在是{job.emoji} {job.name}。正在打的怪物不受影響，下一場開始生效。"

    def learn(self, value: str) -> str:
        self.resetting = False
        skill, level = self.hunters.learn(self.guild, self.user, int(value))
        return f"✅ {skill.emoji} {skill.name}升到 {level} 級"

    def reset(self) -> str:
        if not self.resetting:
            self.resetting = True
            return "再按一次確定重置，會拿回這個職業所有的技能點。"
        self.resetting = False
        return f"🔄 拿回 {self.hunters.reset(self.guild, self.user)} 點技能點"

    def embed(self) -> discord.Embed:
        h = self.hunter
        if h is None:
            lines = ["選一個職業，打怪時就能使用技能。每個職業各自升級，可以隨時免費更換。", ""]
            lines += [f"{j.emoji} **{j.name}**（{ELEMENTS[j.element]} {j.element}）：{j.text}" for j in self.hunters.catalog.hunters.values()]
        else:
            here = level_exp(h.level)
            exp = "已滿級" if h.level == MAX_LEVEL else f"經驗 {h.exp - here}/{level_exp(h.level + 1) - here}"
            lines = [
                f"{h.job.emoji} **{h.job.name}** **{h.level}** 級（{exp}）",
                f"❤️ {h.max_hp}　⚔️ {h.job.attack}%　{ELEMENTS[h.job.element]} {h.job.element}　⭐ 技能點 **{h.points}**", "",
            ]
            for i, (s, n) in enumerate(zip(h.job.skills, h.skills), 1):
                state = f"{n}/{MAX_SKILL_LEVEL} 級" if n else "還沒學" if h.level >= s.level else f"🔒 {s.level} 級解鎖"
                lines.append(f"{i}. {s.emoji} **{s.name}**（{state}）\n　{describe(s, max(1, n))}")
        if self.note:
            lines.append(f"\n{self.note}")
        return discord.Embed(title=f"👾 {discord.utils.escape_markdown(self.owner)} 的打怪職業", description="\n".join(lines), color=PLAYING)


class Battle(discord.ui.View):
    """按鈕只改變狀態，由 run() 統一更新訊息，很多人同時攻擊也不會太頻繁。"""

    REFRESH_SECONDS = 1.5

    def __init__(self, rules: Monsters, guild: int, fight: Fight):
        super().__init__(timeout=None)
        self.rules, self.guild, self.fight = rules, guild, fight
        self.changed = asyncio.Event()
        self.message: discord.Message | None = None

    def embed(self) -> discord.Embed:
        f, now = self.fight, time.time()
        m, filled = f.monster, -(-f.hp * 12 // f.max_hp)
        parts = [
            f"{'🟥' * filled}{'⬛' * (12 - filled)}\n血量 **{f.hp:,} / {f.max_hp:,}**　獎金 **{f.reward:,}** 元"
            + (f"　弱點 {ELEMENTS[m.weak]} {m.weak}" if m.weak else "") + f"\n<t:{f.until}:R> 逃走｜{len(f.fighters)} 人參加"
        ]
        if f.charging:
            parts.append(f"⚠️ **{m.name}正在準備{m.skill}！**<t:{int(f.next_attack)}:R> 攻擊所有人，快防禦或暈眩牠")
        states = [f"{text}（<@{e.user}>）" for kind, text in EFFECTS.items() if (e := f.effect(kind, now))]
        if f.poisons:
            states.append("🧪 中毒")
        if states:
            parts.append("　".join(states))
        if f.fighters:
            recent = sorted(f.fighters.items(), key=lambda x: -x[1].acted)
            lines = [self.fighter_line(u, x) for u, x in recent[:SHOWN]]
            if len(recent) > SHOWN:
                lines.append(f"…還有 {len(recent) - SHOWN} 人")
            parts.append("\n".join(lines))
        if f.log:
            parts.append("\n".join(f.log))
        return self.picture(discord.Embed(title=f"{m.emoji} {f.name}出現了！", description="\n\n".join(parts)[:4_096], color=0x9B59B6 if f.elite else 0xE67E22))

    @staticmethod
    def fighter_line(user: int, f: Fighter) -> str:
        job = f"{f.hunter.job.emoji} Lv{f.hunter.level}" if f.hunter else "👤"
        state = f"❤️ {f.hp}/{f.max_hp}{' 🛡️' if f.guard else ''}" if f.up else f"💫 倒下，<t:{int(f.down_until)}:R> 站起來"
        return f"{job} <@{user}> {state}"

    def picture(self, embed: discord.Embed) -> discord.Embed:
        image = self.fight.monster.image
        return embed.set_image(url=f"attachment://monster{image.suffix.lower()}") if image else embed

    def files(self) -> list[discord.File]:
        image = self.fight.monster.image
        return [discord.File(image, f"monster{image.suffix.lower()}")] if image else []

    def ending(self) -> discord.Embed:
        f = self.fight
        m, ranking = f.monster, sorted(f.credit.items(), key=lambda x: -x[1])
        if not f.over:
            return self.picture(discord.Embed(title=f"💨 {m.emoji} {f.name}逃走了", description="這次沒有人拿到獎勵。", color=LOSE))
        shares = self.rules.reward(self.guild, f)
        lines = [
            f"{i}. <@{user}>　貢獻 {n:,}（傷害 {f.damage.get(user, 0):,}）　+**{shares[user]:,}** 元" + (f"　🎉 升到 {f.raised[user]} 級" if user in f.raised else "")
            for i, (user, n) in enumerate(ranking[:20], 1)
        ]
        if len(ranking) > 20:
            lines.append(f"…還有 {len(ranking) - 20} 人也分到獎金")
        lines.append(f"\n有職業的人各得 {f.exp} 經驗。用 `/怪物 職業` 選職業、學技能。")
        return self.picture(discord.Embed(title=f"🎉 擊倒了{m.emoji} {f.name}！", description="\n".join(lines), color=WIN))

    async def press(self, interaction: discord.Interaction, action) -> None:
        try:
            action(self.guild, interaction.user.id, self.fight)
        except UserError as error:
            await whisper(interaction, str(error))
            return
        self.changed.set()
        await interaction.response.defer()

    @discord.ui.button(label="攻擊", emoji="⚔️", style=Style.danger)
    async def attack(self, interaction: discord.Interaction, _):
        await self.press(interaction, lambda *a: self.rules.attack(*a, time.time()))

    @discord.ui.button(label="防禦", emoji="🛡️", style=Style.secondary)
    async def guard(self, interaction: discord.Interaction, _):
        await self.press(interaction, lambda *a: self.rules.guard(*a, time.time()))

    @discord.ui.button(label="技能一", emoji="1️⃣", style=Style.primary, row=1)
    async def first(self, interaction: discord.Interaction, _):
        await self.press(interaction, lambda *a: self.rules.use_skill(*a, 0, time.time()))

    @discord.ui.button(label="技能二", emoji="2️⃣", style=Style.primary, row=1)
    async def second(self, interaction: discord.Interaction, _):
        await self.press(interaction, lambda *a: self.rules.use_skill(*a, 1, time.time()))

    @discord.ui.button(label="技能三", emoji="3️⃣", style=Style.primary, row=1)
    async def third(self, interaction: discord.Interaction, _):
        await self.press(interaction, lambda *a: self.rules.use_skill(*a, 2, time.time()))

    @discord.ui.button(label="我的狀態", emoji="📋", style=Style.secondary)
    async def status(self, interaction: discord.Interaction, _):
        await whisper(interaction, self.status_text(interaction.user.id, time.time()))

    def status_text(self, user: int, now: float) -> str:
        fighter = self.fight.fighters.get(user)
        hunter = fighter.hunter if fighter else self.rules.hunters.current(self.guild, user)
        lines = [self.fighter_line(user, fighter) if fighter else "你還沒有參加這場戰鬥。"]
        if hunter is None:
            return "\n".join([*lines, "你沒有職業，只能攻擊和防禦。用 `/怪物 職業` 選一個，下一場就能用技能。"])
        for i, (skill, level) in enumerate(zip(hunter.job.skills[:-1], hunter.skills)):
            left = fighter.ready.get(i, 0) - now if fighter else 0
            state = "還沒學" if not level else f"還要 {int(left) + 1} 秒" if left > 0 else "可以用"
            lines.append(f"{i + 1}. {skill.emoji} **{skill.name}** {level} 級（{state}）：{describe(skill, max(1, level))}")
        return "\n".join(lines)

    async def edit(self, **changes) -> None:
        try:
            await self.message.edit(**changes)
        except discord.HTTPException:
            log.warning("無法更新怪物訊息")

    async def run(self) -> None:
        try:
            while not self.fight.over and (now := time.time()) < self.fight.until:
                wake = min(self.fight.until, self.rules.next_event(self.fight))
                try:
                    await asyncio.wait_for(self.changed.wait(), max(0.01, wake - now))
                except TimeoutError:
                    pass
                pressed = self.changed.is_set()
                self.changed.clear()
                if (self.rules.tick(self.fight, time.time()) or pressed) and not self.fight.over:
                    await self.edit(embed=self.embed())
                    await asyncio.sleep(self.REFRESH_SECONDS)
        finally:
            self.stop()
        await self.edit(embed=self.ending(), view=None)


@app_commands.guild_only()
class MonsterCog(commands.GroupCog, group_name="怪物", group_description="打怪的職業與技能、管理隨機出現的怪物"):
    def __init__(self, bot):
        self.bot = bot
        self.rules = Monsters(bot.wallet, catalog())
        self.settings = Settings(bot.wallet)
        self.battles: dict[int, asyncio.Task | None] = {}  # None 代表正在發送訊息
        self.next: dict[int, float] = {}
        self.chatted: dict[int, float] = {}

    async def cog_load(self):
        self.tick.start()

    async def cog_unload(self):
        self.tick.cancel()
        for task in self.battles.values():
            if task:
                task.cancel()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild and not message.author.bot:
            self.chatted[message.channel.id] = time.time()

    @tasks.loop(seconds=30)
    async def tick(self):
        try:
            await self.step(time.time())
        except Exception:
            log.exception("怪物出現時發生錯誤")

    @tick.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    async def step(self, now: float) -> None:
        for guild in self.bot.guilds:
            channel = self.bot.get_channel(int(self.settings.get(guild.id, SETTING) or 0))
            if channel is None or guild.id in self.battles:
                continue
            due = self.next.setdefault(guild.id, now + rng.uniform(*INTERVAL))
            if now >= due and now - self.chatted.get(channel.id, 0) <= CHAT_SECONDS:
                try:
                    await self.spawn(guild.id, channel)
                except BattleError as error:
                    log.warning("怪物無法出現：%s", error)
                    self.next[guild.id] = now + rng.uniform(*INTERVAL)

    async def spawn(self, guild: int, channel) -> None:
        """在頻道放出一隻怪物，失敗時丟出 BattleError。"""
        if guild in self.battles:
            raise BattleError("已經有一隻怪物了，先打倒牠吧。")
        self.battles[guild] = None
        battle = Battle(self.rules, guild, self.rules.start(int(time.time())))
        try:
            battle.message = await channel.send(embed=battle.embed(), files=battle.files(), view=battle)
        except discord.HTTPException as error:
            del self.battles[guild]
            raise BattleError("機器人無法在這個頻道發送訊息或圖片。") from error
        self.battles[guild] = asyncio.create_task(self.fight(guild, battle))

    async def fight(self, guild: int, battle: Battle) -> None:
        try:
            await battle.run()
        except Exception:
            log.exception("打怪時發生錯誤")
        finally:
            self.battles.pop(guild, None)
            self.next[guild] = time.time() + rng.uniform(*INTERVAL)

    @app_commands.command(name="職業", description="選擇打怪的職業、學習與升級技能")
    async def job(self, interaction: discord.Interaction):
        panel = HunterPanel(self.rules.hunters, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel)

    @app_commands.command(name="設定頻道", description="管理員：設定怪物出現的頻道，不填則停止出現")
    @app_commands.rename(channel="頻道")
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        if not await admin_only(interaction):
            return
        self.settings.set(interaction.guild_id, SETTING, str(channel.id) if channel else "")
        self.next.pop(interaction.guild_id, None)
        text = f"👾 怪物會不定時出現在 {channel.mention}，大約每 30 到 90 分鐘一隻" if channel else "怪物不會再自動出現"
        await interaction.response.send_message(text)

    @app_commands.command(name="召喚", description="管理員：在這個頻道立刻召喚一隻怪物")
    async def summon(self, interaction: discord.Interaction):
        if not await admin_only(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await self.spawn(interaction.guild_id, interaction.channel)
        await interaction.followup.send("已召喚怪物", ephemeral=True)


async def setup(bot):
    await bot.add_cog(MonsterCog(bot))
