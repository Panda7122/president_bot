"""房子附帶的私人頻道，由 /寵物 房地產 的面板開設，之後在頻道裡用按鈕管理。"""

import asyncio
import logging
import time

import discord
from discord.ext import commands, tasks

from ..catalog import catalog
from ..rooms import GRACE_SECONDS, Room, RoomError, Rooms
from ..wallet import UserError
from .boards import TextModal, whisper
from .casino import PLAYING
from .panel import Style

log = logging.getLogger(__name__)
CATEGORY = "🏘️ 私人住宅"
CATEGORY_LIMIT = 50  # Discord 每個類別最多 50 個頻道
RENAME_SECONDS = 300  # Discord 限制每 10 分鐘改名兩次
MAX_NAME = 30
NEEDED = {
    "view_channel": "檢視頻道", "manage_channels": "管理頻道", "manage_roles": "管理身份組", "send_messages": "發送訊息",
    "embed_links": "嵌入連結", "connect": "連接",
}


def ping(users: list[int]) -> discord.AllowedMentions:
    return discord.AllowedMentions(users=[discord.Object(u) for u in users])


def overwrites(guild: discord.Guild, room: Room | None, owner: int, current: dict | None = None) -> dict:
    """頻道的權限。住戶以資料庫為準，管理員另外設定的身份組權限會保留。"""
    result = {t: o for t, o in (current or {}).items() if isinstance(t, discord.Role)}
    hidden = result.setdefault(guild.default_role, discord.PermissionOverwrite())
    hidden.update(view_channel=False, connect=False)
    result[guild.me] = discord.PermissionOverwrite(view_channel=True, connect=True, send_messages=True, embed_links=True, manage_channels=True)
    locked = bool(room and room.closes)
    for user in (owner, *(room.guests if room else ())):
        result[discord.Object(user)] = discord.PermissionOverwrite(view_channel=True, connect=not locked, send_messages=False if locked else None)
    return result


class RoomView(discord.ui.View):
    """管理按鈕。放在頻道裡的永久有效，重新啟動後也能用；owner 有值時是屋主自己開的面板。"""

    def __init__(self, cog: "RoomCog", owner: int | None = None):
        super().__init__(timeout=None if owner is None else 300)
        self.cog, self.owner = cog, owner

    def room(self, interaction: discord.Interaction) -> Room:
        rooms = self.cog.rooms
        room = rooms.at(interaction.channel_id) if self.owner is None else rooms.of(interaction.guild_id, self.owner)
        if room is None:
            raise RoomError("這個私人頻道已經不存在了。")
        return room

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await self.cog.report(interaction, error)

    @discord.ui.button(label="邀請", emoji="💌", style=Style.success, custom_id="room:invite")
    async def invite(self, interaction: discord.Interaction, _):
        room = self.room(interaction)
        self.cog.rooms.need_manager(room, interaction.user.id)
        await interaction.response.send_message("要邀請誰？", view=InviteView(self.cog, room), ephemeral=True)

    @discord.ui.button(label="移出", emoji="🚪", style=Style.secondary, custom_id="room:kick")
    async def kick(self, interaction: discord.Interaction, _):
        room = self.room(interaction)
        self.cog.rooms.need_manager(room, interaction.user.id)
        others = [u for u in room.guests if u != interaction.user.id]
        if not others:
            raise RoomError("沒有其他住戶。")
        await interaction.response.send_message("要移出誰？", view=KickView(self.cog, room, others, interaction.guild), ephemeral=True)

    @discord.ui.button(label="改名", emoji="✏️", style=Style.secondary, custom_id="room:rename")
    async def rename(self, interaction: discord.Interaction, _):
        room = self.room(interaction)
        self.cog.rooms.need_owner(room, interaction.user.id)

        async def submit(answer: discord.Interaction, text: str):
            try:
                await self.cog.rename(answer, room, text)
            except Exception as error:
                await self.cog.report(answer, error)

        await interaction.response.send_modal(TextModal("幫頻道改名", "新名稱", f"最多 {MAX_NAME} 個字", submit, MAX_NAME))

    @discord.ui.button(label="搬走", emoji="👋", style=Style.secondary, custom_id="room:leave")
    async def leave(self, interaction: discord.Interaction, _):
        room = self.room(interaction)
        if interaction.user.id == room.owner:
            raise RoomError("你是屋主，不想要頻道的話請按「關閉」。")
        await interaction.response.defer(ephemeral=True)
        await self.cog.take_out(interaction.guild, room, interaction.user.id)
        await self.cog.say(room, f"👋 <@{interaction.user.id}> 搬走了")
        await interaction.followup.send("已經搬走了。", ephemeral=True)

    @discord.ui.button(label="關閉", emoji="🗑️", style=Style.danger, custom_id="room:close")
    async def close(self, interaction: discord.Interaction, _):
        room = self.room(interaction)
        self.cog.rooms.need_owner(room, interaction.user.id)
        await interaction.response.send_message(
            f"確定要刪除 <#{room.channel}>？裡面的訊息會全部消失，無法復原。房子不受影響。", view=CloseView(self.cog, room), ephemeral=True
        )


class Step(discord.ui.View):
    """只有自己看得到的後續選項。"""

    def __init__(self, cog: "RoomCog", room: Room | None):
        super().__init__(timeout=180)
        self.cog, self.room = cog, room

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await self.cog.report(interaction, error)


class InviteView(Step):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="選擇成員，可以一次選多位", max_values=10)
    async def choose(self, interaction: discord.Interaction, menu: discord.ui.UserSelect):
        if any(u.bot or not isinstance(u, discord.Member) for u in menu.values):
            raise RoomError("只能邀請這個伺服器的成員，不能邀請機器人。")
        await interaction.response.defer()
        new = await self.cog.invite(interaction.guild, self.room, interaction.user.id, [u.id for u in menu.values])
        names = "、".join(f"<@{u}>" for u in new)
        await interaction.edit_original_response(content=f"✅ 已邀請 {names}", view=None)


class KickView(Step):
    def __init__(self, cog: "RoomCog", room: Room, others: list[int], guild: discord.Guild):
        super().__init__(cog, room)
        names = {u: guild.get_member(u) for u in others}
        self.choose.options = [discord.SelectOption(label=m.display_name if m else f"成員 {u}", value=str(u)) for u, m in names.items()][:25]

    @discord.ui.select(placeholder="選擇住戶", options=[discord.SelectOption(label="-")])
    async def choose(self, interaction: discord.Interaction, menu: discord.ui.Select):
        self.cog.rooms.need_manager(self.cog.rooms.of(self.room.guild, self.room.owner) or self.room, interaction.user.id)
        user = int(menu.values[0])
        await interaction.response.defer()
        await self.cog.take_out(interaction.guild, self.room, user)
        await interaction.edit_original_response(content=f"🚪 已移出 <@{user}>", view=None)


class CloseView(Step):
    @discord.ui.button(label="刪除頻道", style=Style.danger)
    async def confirm(self, interaction: discord.Interaction, _):
        await interaction.response.edit_message(content="🗑️ 正在刪除頻道", view=None)
        await self.cog.delete(interaction.guild, self.room)
        try:
            await interaction.edit_original_response(content="🗑️ 頻道已經刪除")
        except discord.HTTPException:
            log.debug("在被刪除的頻道裡操作，無法更新訊息")


class OpenView(Step):
    @discord.ui.button(label="文字頻道", emoji="💬", style=Style.primary)
    async def text(self, interaction: discord.Interaction, _):
        await self.create(interaction, False)

    @discord.ui.button(label="語音頻道（也能打字）", emoji="🔊", style=Style.primary)
    async def voice(self, interaction: discord.Interaction, _):
        await self.create(interaction, True)

    async def create(self, interaction: discord.Interaction, voice: bool) -> None:
        await interaction.response.defer()
        channel = await self.cog.create(interaction.guild, interaction.user, voice)
        await interaction.edit_original_response(content=f"🎉 私人頻道開好了：{channel.mention}", embed=None, view=None)


class RoomCog(commands.Cog):
    def __init__(self, bot):
        self.bot, self.rooms = bot, Rooms(bot.wallet, catalog())
        self.creating: set[tuple[int, int]] = set()
        self.locks: dict[int, asyncio.Lock] = {}
        self.renamed: dict[int, float] = {}

    async def cog_load(self):
        self.rooms.resume(int(time.time()))
        self.bot.add_view(RoomView(self))
        self.tick.start()

    async def cog_unload(self):
        self.tick.cancel()

    async def report(self, interaction: discord.Interaction, error: Exception) -> None:
        """把按鈕的錯誤告訴操作的人。"""
        if isinstance(error, UserError):
            text = str(error)
        elif isinstance(error, discord.HTTPException):
            log.warning("私人頻道操作失敗：%s", error)
            text = "Discord 拒絕了這個操作，請通知管理員確認機器人的權限。"
        else:
            log.error("私人頻道操作失敗", exc_info=error)
            text = "發生錯誤，請稍後再試。"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await whisper(interaction, text)
        except discord.HTTPException:
            log.debug("無法回覆錯誤")

    # ---------- Discord 頻道 ----------
    async def channel(self, guild: discord.Guild, room: Room):
        """找出頻道，已經被刪除時清掉紀錄並回傳 None。"""
        found = guild.get_channel(room.channel)
        if found is None:
            try:
                found = await guild.fetch_channel(room.channel)
            except discord.NotFound:
                self.rooms.remove(room)
        return found

    async def apply(self, guild: discord.Guild, room: Room) -> None:
        """讓頻道權限和資料庫一致。排隊執行，每次都讀最新的名單。"""
        async with self.locks.setdefault(room.channel, asyncio.Lock()):
            latest = self.rooms.of(room.guild, room.owner)
            channel = latest and await self.channel(guild, latest)
            if channel is None:
                raise RoomError("這個私人頻道已經不存在了。")
            await channel.edit(overwrites=overwrites(guild, latest, latest.owner, channel.overwrites), reason="更新私人頻道住戶")

    async def say(self, room: Room, text: str, users: list[int] | None = None) -> None:
        try:
            await self.bot.get_partial_messageable(room.channel).send(text, allowed_mentions=ping(users or []))
        except discord.HTTPException as error:
            log.warning("無法在私人頻道 %s 發送訊息：%s", room.channel, error)

    def embed(self, room: Room) -> discord.Embed:
        rooms = self.rooms
        partner = rooms.partner_inside(room)
        people = [f"👑 <@{room.owner}>"] + [f"{'💍' if u == partner else '・'} <@{u}>" for u in room.guests]
        embed = discord.Embed(title="🏠 私人頻道", description=f"<#{room.channel}>\n\n" + "\n".join(people), color=PLAYING)
        if room.closes:
            embed.description += f"\n\n🔒 沒有房子，<t:{room.closes}:R> 刪除。買或租一間房子就會恢復。"
        return embed.set_footer(text=f"住戶 {rooms.used(room)} / {rooms.capacity(room.guild, room.owner)}｜屋主的配偶不佔名額")

    async def open(self, interaction: discord.Interaction) -> None:
        """房地產面板的入口。"""
        guild, user = interaction.guild, interaction.user.id
        await interaction.response.defer(ephemeral=True, thinking=True)
        room = self.rooms.of(guild.id, user)
        if room and await self.channel(guild, room) is None:
            room = None
        if room:
            await self.check(guild, room, int(time.time()))
            room = self.rooms.of(guild.id, user)
        if room:
            await interaction.followup.send(embed=self.embed(room), view=RoomView(self, user), ephemeral=True)
            return
        self.rooms.need_home(guild.id, user)
        embed = discord.Embed(title="🏠 開設私人頻道", color=PLAYING, description=(
            f"只有你和你邀請的人看得到，最多邀請 **{self.rooms.capacity(guild.id, user)}** 人，不另外收費。\n"
            "每人一個。沒有房子之後會鎖定，3 天後刪除。\n\n⚠️ 伺服器管理員看得到所有頻道。"
        ))
        await interaction.followup.send(embed=embed, view=OpenView(self, None), ephemeral=True)

    async def category(self, guild: discord.Guild) -> discord.CategoryChannel:
        for found in guild.categories:
            if found.name.startswith(CATEGORY) and len(found.channels) < CATEGORY_LIMIT:
                return found
        return await guild.create_category(CATEGORY, overwrites={
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, send_messages=True, manage_channels=True),
        }, reason="私人頻道")

    async def create(self, guild: discord.Guild, member: discord.Member, voice: bool):
        key = (guild.id, member.id)
        self.rooms.need_home(*key)
        missing = [name for key_, name in NEEDED.items() if not getattr(guild.me.guild_permissions, key_)]
        if missing:
            raise RoomError(f"機器人缺少權限：{'、'.join(missing)}。請通知管理員。")
        if key in self.creating or self.rooms.of(*key):
            raise RoomError("你已經有私人頻道了。")
        self.creating.add(key)
        try:
            make = guild.create_voice_channel if voice else guild.create_text_channel
            channel = await make(
                f"🏠{member.display_name}的家", category=await self.category(guild), overwrites=overwrites(guild, None, member.id), reason="開設私人頻道"
            )
            room = self.rooms.create(*key, channel.id)
        finally:
            self.creating.discard(key)
        try:
            await channel.send(
                f"{member.mention} 歡迎回家！用下面的按鈕邀請朋友。", embed=discord.Embed(
                    description="💌 邀請、🚪 移出：屋主，或住在這裡的配偶\n✏️ 改名、🗑️ 關閉：屋主\n👋 搬走：住戶\n\n找不到這則訊息時，屋主可以從 `/寵物 房地產` 打開。", color=PLAYING,
                ), view=RoomView(self), allowed_mentions=ping([member.id]),
            )
        except discord.HTTPException as error:
            log.warning("無法在私人頻道 %s 發送說明：%s", room.channel, error)
        return channel

    async def invite(self, guild: discord.Guild, room: Room, by: int, users: list[int]) -> list[int]:
        new = self.rooms.invite(room, by, users)
        try:
            await self.apply(guild, room)
        except Exception:
            for user in new:  # 權限沒有設定成功，不留下看不到頻道的住戶
                self.rooms.take_out(room, user)
            raise
        await self.say(room, f"💌 <@{by}> 邀請 {'、'.join(f'<@{u}>' for u in new)} 住進來了！不想住的話可以按「搬走」。", new)
        return new

    async def take_out(self, guild: discord.Guild, room: Room, user: int) -> None:
        self.rooms.take_out(room, user)
        try:
            await self.apply(guild, room)
        except discord.HTTPException:
            self.rooms.put_back(room, user)  # 他其實還進得去，名單要一致
            raise
        channel = guild.get_channel(room.channel)
        if isinstance(channel, discord.VoiceChannel):
            for member in channel.members:
                if member.id == user:
                    try:
                        await member.move_to(None, reason="不再是住戶")
                    except discord.HTTPException:
                        log.info("沒有「移動成員」權限，已移出的住戶會留在語音直到自己離開")

    async def rename(self, interaction: discord.Interaction, room: Room, name: str) -> None:
        ready = self.renamed.get(room.channel, 0) + RENAME_SECONDS
        if time.time() < ready:
            raise RoomError(f"剛改過名字，<t:{int(ready) + 1}:R> 才能再改。")
        channel = await self.channel(interaction.guild, room)
        if channel is None:
            raise RoomError("這個私人頻道已經不存在了。")
        self.renamed[room.channel] = time.time()
        await interaction.response.defer(ephemeral=True)
        await channel.edit(name=name, reason="屋主改名")
        await interaction.followup.send("✏️ 已經改名", ephemeral=True)

    async def delete(self, guild: discord.Guild, room: Room) -> None:
        channel = await self.channel(guild, room)
        if channel:
            try:
                await channel.delete(reason="關閉私人頻道")
            except discord.NotFound:
                log.debug("頻道已經被刪除")
            self.rooms.remove(room)
        self.locks.pop(room.channel, None)
        self.renamed.pop(room.channel, None)

    # ---------- 沒有房子時鎖定與刪除 ----------
    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel) -> None:
        if room := self.rooms.at(channel.id):
            self.rooms.remove(room)

    async def check(self, guild: discord.Guild, room: Room, now: int) -> None:
        housed = self.rooms.capacity(room.guild, room.owner) > 0
        if housed and room.closes:
            self.rooms.set_closes(room, 0)
            try:
                await self.apply(guild, room)
            except discord.HTTPException:
                self.rooms.set_closes(room, room.closes)  # 下次再試
                raise
            await self.say(room, "🔓 又有房子了，私人頻道恢復使用。")
        elif not housed and not room.closes:
            self.rooms.set_closes(room, now + GRACE_SECONDS)
            await self.say(room, f"🔒 <@{room.owner}> 沒有房子了，頻道先鎖定，<t:{now + GRACE_SECONDS}:R> 刪除。買或租一間房子就會恢復。", [room.owner])
            await self.apply(guild, room)
        elif not housed and room.closes <= now:
            await self.delete(guild, room)

    async def step(self, now: int) -> None:
        for guild in self.bot.guilds:
            if guild.unavailable:
                continue
            for room in self.rooms.all(guild.id):
                try:
                    await self.check(guild, room, now)
                except (UserError, discord.HTTPException) as error:
                    log.warning("無法更新私人頻道 %s：%s", room.channel, error)

    @tasks.loop(minutes=1)
    async def tick(self):
        try:
            await self.step(int(time.time()))
        except Exception:
            log.exception("檢查私人頻道時發生錯誤")

    @tick.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(RoomCog(bot))
