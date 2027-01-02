import logging

import discord
from discord import app_commands
from discord.ext import commands

from ..abilities import LICENSE_PER_LEVEL, Abilities
from ..catalog import Good, catalog
from ..games.casino import rng
from ..outdoors import Outdoors
from ..shop import HEIST, PASSIVE, Items, ShopError
from ..wallet import UserError
from .boards import TextModal, whisper
from .casino import PLAYING
from .panel import OwnPanel, Style

log = logging.getLogger(__name__)
# 帶有這些權限的身份組不能販賣，避免設定錯誤時讓人買到管理權
DANGEROUS = discord.Permissions(
    administrator=True, manage_guild=True, manage_roles=True, manage_channels=True, manage_messages=True, manage_webhooks=True,
    manage_nicknames=True, manage_expressions=True, manage_events=True, manage_threads=True, kick_members=True, ban_members=True,
    moderate_members=True, mention_everyone=True, mute_members=True, deafen_members=True, move_members=True, view_audit_log=True,
)
MAX_ANNOUNCEMENT = 200


def label(good: Good) -> str:
    return f"{good.emoji} {good.name}"


def usage(good: Good) -> str:
    if good.type in HEIST:
        return "搶劫出發前按「帶道具」使用"
    return "會自動使用" if good.type in PASSIVE else "用 `/道具` 使用"


def effect(good: Good) -> str:
    return {
        "weapon": f"打怪傷害 +{good.power}，可用 {good.uses} 次（自動使用）", "bait": f"可用 {good.uses} 次（釣魚時自動使用）",
        "heist_chance": f"全隊每關成功率 +{good.power}%，可用 {good.uses} 次（{usage(good)}）",
        "heist_alarm": f"全隊第一次失敗不會觸發警報，可用 {good.uses} 次（{usage(good)}）",
        "heist_loot": f"自己的收穫 +{good.power}%，可用 {good.uses} 次（{usage(good)}）",
        "money": f"隨機得到 {good.low:,} 到 {good.high:,} 元", "role": "購買後立刻獲得身份組",
        "license": f"每次通過率 {good.power}%，駕駛能力每級再 +{LICENSE_PER_LEVEL}%，沒通過不退費",
    }.get(good.type, usage(good))


def find_role(guild: discord.Guild, good: Good) -> discord.Role:
    """找出可以販賣的身份組，有問題時說明原因。"""
    role = guild.get_role(int(good.role)) if good.role.isdecimal() else None
    role = role or discord.utils.get(guild.roles, name=good.role)
    if role is None or role.is_default() or role.managed:
        raise ShopError(f"伺服器沒有「{good.role}」這個可以販賣的身份組，請通知管理員。")
    check_role(guild, role)
    return role


def check_role(guild: discord.Guild, role: discord.Role) -> None:
    """機器人能不能安全地發放這個身份組。"""
    if role.is_default() or role.managed:
        raise ShopError("這個身份組不能由機器人給予。")
    if role.permissions.value & DANGEROUS.value:
        raise ShopError("這個身份組帶有管理權限，不能使用。請通知管理員。")
    if not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role:
        raise ShopError("機器人沒有權限給予這個身份組：需要「管理身份組」權限，而且機器人的身份組要排在它上面。請通知管理員。")


class ShopPanel(OwnPanel):
    def __init__(self, items: Items, interaction: discord.Interaction):
        self.items, self.abilities = items, Abilities(items.wallet)
        self.good: Good | None = None
        self.buying = False
        super().__init__(items.wallet, interaction)

    def embed(self) -> discord.Embed:
        balance = self.wallet.balance(self.guild, self.user)
        if self.good:
            g = self.good
            embed = discord.Embed(title=f"🛍️ {label(g)}", description=f"{g.text}\n{effect(g)}\n\n**{g.price:,}** 元", color=PLAYING)
            if g.type == "license":
                owned = self.abilities.licensed(self.guild, self.user)
                embed.description += "\n" + (
                    "✅ 你已經有駕照了" if owned else f"你目前的通過率是 **{self.abilities.pass_rate(self.guild, self.user, g.power)}%**"
                )
            if g.image:
                embed.set_thumbnail(url=f"attachment://good{g.image.suffix.lower()}")
        else:
            lines = [f"{label(g)}　**{g.price:,}** 元\n　{g.text}" for g in self.items.catalog.shop.values()]
            embed = discord.Embed(title="🛍️ 商店", description="\n".join(lines)[:3800], color=PLAYING)
        if self.note:
            embed.description += f"\n\n{self.note}"
        return embed.set_footer(text=f"餘額 {balance:,}")

    def files(self) -> list[discord.File]:
        image = self.good and self.good.image
        return [discord.File(image, f"good{image.suffix.lower()}")] if image else []

    def build(self) -> None:
        self.clear_items()
        goods = self.items.catalog.shop

        def look(item: str) -> str:
            self.good = goods[item]
            return ""

        self.select("選擇商品", [
            discord.SelectOption(label=label(g), value=g.id, description=f"{g.price:,} 元", default=g == self.good) for g in goods.values()
        ], 0, look)
        if self.good:
            self.button(f"{'報考' if self.good.type == 'license' else '購買'}（{self.good.price:,} 元）", Style.success, "🛒", self.buy, 1)

    async def buy(self, interaction: discord.Interaction):
        good = self.good
        if good.type == "role":
            await self.buy_role(interaction, good)
            return

        def exam() -> str:
            passed = self.abilities.exam(self.guild, self.user, good.price, good.power)
            return "🎉 考過了！搶劫時可以選車手了" if passed else "❌ 沒有通過，再接再厲"

        def action() -> str:
            self.items.buy(self.guild, self.user, good)
            return f"✅ 買了{label(good)}，{usage(good)}"

        await self.perform(interaction, exam if good.type == "license" else action)

    async def buy_role(self, interaction: discord.Interaction, good: Good) -> None:
        if self.buying:
            await whisper(interaction, "正在處理上一次購買。")
            return
        self.buying = True
        try:
            role = find_role(interaction.guild, good)
            if role in interaction.user.roles:
                raise ShopError("你已經有這個身份組了。")
            # 先記為未結算，給予失敗或中途關機都會退款
            payment = self.wallet.place_bet(self.guild, self.user, good.price, f"商店：{good.name}") if good.price else None
            await interaction.response.defer()
            try:
                await interaction.user.add_roles(role, reason="商店購買")
                refund, self.note = 0, f"✅ 獲得身份組 {role.mention}"
            except discord.HTTPException:
                log.warning("無法給予身份組 %s", role.id)
                refund, self.note = good.price, "⚠️ 無法給予身份組，已退款。"
            if payment is not None:
                self.wallet.settle(payment, refund)
            self.latest = interaction
            self.build()
            await interaction.edit_original_response(embed=self.embed(), attachments=self.files(), view=self)
        except UserError as error:
            await whisper(interaction, str(error))
        finally:
            self.buying = False


class ItemPanel(OwnPanel):
    def __init__(self, cog: "ShopCog", interaction: discord.Interaction):
        self.cog, self.items = cog, cog.items
        super().__init__(cog.items.wallet, interaction)

    def embed(self) -> discord.Embed:
        owned = self.items.owned(self.guild, self.user)
        lines = [f"{label(g)}　剩 {n} 次　{usage(g) if g.type in PASSIVE else g.text}" for g, n in owned.items()]
        text = "\n".join(lines) or "你還沒有道具，去 `/商店` 看看吧。"
        embed = discord.Embed(title=f"🧰 {self.owner} 的道具", description=text + (f"\n\n{self.note}" if self.note else ""), color=PLAYING)
        return embed.set_footer(text=f"餘額 {self.wallet.balance(self.guild, self.user):,}")

    def build(self) -> None:
        self.clear_items()
        usable = {g.id: g for g in self.items.owned(self.guild, self.user) if g.type not in PASSIVE and g.type != "role"}
        if not usable:
            return
        menu = discord.ui.Select(placeholder="使用道具", options=[discord.SelectOption(label=label(g), value=g.id) for g in usable.values()])

        async def choose(interaction: discord.Interaction):
            await self.use(interaction, usable[menu.values[0]])

        menu.callback = choose
        self.add_item(menu)

    async def use(self, interaction: discord.Interaction, good: Good) -> None:
        if good.type == "announce":
            async def send(answer: discord.Interaction, text: str):
                embed = discord.Embed(title="📣 公告", description=text, color=0xF1C40F)
                embed.set_author(name=answer.user.display_name, icon_url=answer.user.display_avatar.url)
                await self.use_in_channel(answer, good, lambda: answer.channel.send(embed=embed), "📣 已發布公告")

            await interaction.response.send_modal(TextModal("發布公告", "內容", f"最多 {MAX_ANNOUNCEMENT} 個字", send, MAX_ANNOUNCEMENT))
        elif good.type == "summon":
            monsters = interaction.client.get_cog("MonsterCog")
            await self.use_in_channel(interaction, good, lambda: monsters.spawn(self.guild, interaction.channel), "📜 怪物出現了！")
        else:
            await self.perform(interaction, lambda: self.cog.use_now(self.guild, self.user, good))

    async def use_in_channel(self, interaction: discord.Interaction, good: Good, action, done: str) -> None:
        """需要在頻道發送訊息的道具，失敗時歸還。"""
        try:
            self.items.spend(self.guild, self.user, good)
        except UserError as error:
            await whisper(interaction, str(error))
            return
        await interaction.response.defer()
        try:
            await action()
            self.note = done
        except (UserError, discord.HTTPException) as error:
            self.items.give_back(self.guild, self.user, good)
            self.note = f"⚠️ {error if isinstance(error, UserError) else '機器人無法在這個頻道發送訊息'}（道具已歸還）"
        self.latest = interaction
        self.build()
        await interaction.edit_original_response(embed=self.embed(), view=self)


@app_commands.guild_only()
class ShopCog(commands.Cog):
    def __init__(self, bot):
        self.items = Items(bot.wallet, catalog())
        self.outdoors = Outdoors(bot.wallet, catalog())

    def use_now(self, guild: int, user: int, good: Good) -> str:
        """立即生效的道具，扣道具與效果在同一筆交易。"""
        with self.items.db:
            self.items._spend(guild, user, good)
            if good.type == "refresh":
                self.outdoors.refresh(guild, user)
                return f"{label(good)}：可以再去釣魚和打獵了"
            money = rng.randint(good.low, good.high)
            if money:
                self.items.wallet._change(guild, user, money, f"使用{good.name}")
            return f"{label(good)}：得到 **{money:,}** 元"

    @app_commands.command(name="商店", description="購買道具與身份組")
    async def shop(self, interaction: discord.Interaction):
        panel = ShopPanel(self.items, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel)

    @app_commands.command(name="道具", description="查看並使用買到的道具")
    async def inventory(self, interaction: discord.Interaction):
        panel = ItemPanel(self, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ShopCog(bot))
