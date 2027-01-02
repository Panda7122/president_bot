"""房地產面板，由 /寵物 房地產 開啟。"""

import time
from dataclasses import replace

import discord

from ..catalog import Property
from ..estate import SELL_PERCENT
from ..pets import MAX_PETS, Pet, Pets, climate, wan
from ..wallet import UserError
from ..weather import LIVE
from .casino import PLAYING
from .panel import OwnPanel, Style


def signed(value: float, unit: str) -> str:
    return f"{value:+g}{unit}" if value else "相同"


def prices(p: Property) -> str:
    if not p.price:
        return f"租 {p.rent:,} 元／天，不能買" if p.rent else "免費入住，不能買"
    return f"買 {wan(p.price)}｜租 {p.rent:,} 元／天"


def suitability(pet: Pet, home: Property) -> str:
    """這隻寵物帶著現有設備住進去，未來一天會不會超出範圍。"""
    degrees, damps = replace(pet, home=home).forecast()
    problems = []
    for suited, (least, most), low, high in ((pet.species.temp, degrees, "太冷", "太熱"), (pet.species.humid, damps, "太乾", "太潮濕")):
        if suited:
            problems += [low] * (least < suited[0]) + [high] * (most > suited[1])
    return f"{pet.stage.emoji} {discord.utils.escape_markdown(pet.name)} {'⚠️ 會' + '、'.join(problems) if problems else '✅ 適合'}"


class EstatePanel(OwnPanel):
    def __init__(self, pets: Pets, interaction: discord.Interaction):
        self.pets, self.estate = pets, pets.estate
        self.places = pets.catalog.properties
        home = self.estate.home(interaction.guild_id, interaction.user.id)
        self.region = home.region if home else next(iter(self.places.values())).region
        self.place: Property | None = None
        super().__init__(pets.wallet, interaction)

    def embed(self) -> discord.Embed:
        held = self.estate.holdings(self.guild, self.user)
        home = next((h.place for h in held.values() if h.home), None)
        lines = [f"目前住在：{f'{home.emoji} **{home.name}**' if home else f'沒有房子，和室外一樣，最多養 {MAX_PETS} 隻寵物'}"]
        for h in held.values():
            state = "自己的" if not h.rented else f"租的，<t:{h.paid_until}:R> 扣下一次租金 {h.place.rent:,} 元" if h.place.rent else "免費借住"
            lines.append(f"・{h.place.emoji} {h.place.name}（{state}）")
        embed = discord.Embed(title="🏘️ 房地產", color=PLAYING)
        if p := self.place:
            lines += ["", *self.describe(p)]
            if p.image:
                embed.set_image(url=f"attachment://home{p.image.suffix.lower()}")
        else:
            lines += ["", f"**{self.region}**"] + [
                f"{p.emoji} **{p.name}**（{p.place}）　{prices(p)}" for p in self.places.values() if p.region == self.region
            ]
        embed.description = "\n".join(lines) + (f"\n\n{self.note}" if self.note else "")
        return embed.set_footer(text=f"餘額 {self.wallet.balance(self.guild, self.user):,}｜天氣資料：Open-Meteo.com")

    def describe(self, p: Property) -> list[str]:
        now = int(time.time())
        degree, damp = climate(now, p)
        lines = [
            f"{p.emoji} **{p.name}**　{p.region}・{p.place}", f"*{p.text}*" if p.text else "",
            f"**{prices(p)}**｜可以養 {p.pets} 隻" + (f"｜私人頻道可以邀請 {p.guests} 人" if p.price or p.rent else ""),
            f"{LIVE.describe(p, now) or '🌤️ 模擬天氣'}　現在 {degree:.1f}°C，濕度 {damp:.0f}%",
            f"通常冬天比台北室外 {signed(p.winter, '°C')}，夏天 {signed(p.summer, '°C')}｜室內隨天氣變化 {p.swing:g}%",
        ]
        if p.mood:
            lines.append(f"寵物心情下降{'減少' if p.mood > 0 else '增加'} {abs(p.mood):g}%")
        pets = self.pets.of(self.guild, self.user, now)
        if pets:
            lines += ["", "你的寵物住進來（用現在的設備）："] + [suitability(pet, p) for pet in pets]
        return [x for i, x in enumerate(lines) if x or i > 1]

    def files(self) -> list[discord.File]:
        image = self.place and self.place.image
        return [discord.File(image, f"home{image.suffix.lower()}")] if image else []

    def build(self) -> None:
        self.clear_items()
        self.build_homes()
        if any(h.place.price or h.place.rent for h in self.estate.holdings(self.guild, self.user).values()):
            self.button("私人頻道", Style.secondary, "🏠", self.open_room, 3)

    async def open_room(self, interaction: discord.Interaction):
        try:
            await interaction.client.get_cog("RoomCog").open(interaction)
        except UserError as error:
            await interaction.followup.send(str(error), ephemeral=True)

    def build_homes(self) -> None:
        regions = list(dict.fromkeys(p.region for p in self.places.values()))

        def go(region: str) -> str:
            self.region, self.place = region, None
            return ""

        def look(item: str) -> str:
            self.place = self.places[item]
            return ""

        self.select("選擇地區", [discord.SelectOption(label=r, value=r, default=r == self.region) for r in regions], 0, go)
        self.select("選擇房子", [
            discord.SelectOption(label=f"{p.emoji} {p.name}", value=p.id, description=f"{p.place}，{prices(p)}", default=p == self.place)
            for p in self.places.values() if p.region == self.region
        ], 1, look)
        if not self.place:
            return
        held = self.estate.holdings(self.guild, self.user).get(self.place.id)
        if self.place.price and (held is None or held.rented):
            self.button(f"買（{wan(self.place.price)}）", Style.success, "🏠", self.act(self.buy), 2)
        if held is None:
            self.button(f"租（{self.place.rent:,} 元／天）" if self.place.rent else "住進去（免費）", Style.primary, "🔑", self.act(self.rent), 2)
        else:
            if not held.home:
                self.button("搬進去", Style.primary, "🚚", self.act(self.move), 2)
            text = ("退租" if self.place.rent else "搬離") if held.rented else f"賣掉（{wan(self.place.price * SELL_PERCENT // 100)}）"
            self.button(text, Style.danger, "📤", self.act(self.leave), 2)

    def act(self, action):
        async def press(interaction: discord.Interaction):
            await self.perform(interaction, lambda: action(self.place, int(time.time())))

        return press

    def buy(self, place: Property, now: int) -> str:
        self.pets.buy_home(self.guild, self.user, place, now)
        return f"🎉 買下{place.name}，已經搬進去了"

    def rent(self, place: Property, now: int) -> str:
        self.pets.rent_home(self.guild, self.user, place, now)
        return f"🔑 租下{place.name}並搬進去了，每天自動扣租金" if place.rent else f"🔑 搬進{place.name}了"

    def move(self, place: Property, now: int) -> str:
        self.pets.move(self.guild, self.user, place, now)
        return f"🚚 搬到{place.name}了"

    def leave(self, place: Property, now: int) -> str:
        money = self.pets.leave_home(self.guild, self.user, place, now)
        return f"📤 賣掉{place.name}，收入 {wan(money)}" if money else f"📤 已搬離{place.name}"
