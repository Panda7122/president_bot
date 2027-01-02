import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from president_bot.catalog import catalog
from president_bot.cogs import rooms as cog_r
from president_bot.family import MARRY
from president_bot.pets import Pets
from president_bot.rooms import GRACE_SECONDS, RoomError
from president_bot.wallet import UserError, Wallet

NOW = 1_800_000_000
HOMES = catalog().properties


class Channel:
    def __init__(self, guild, number, voice, name="", overwrites=None, **_):
        self.guild, self.id, self.name, self.overwrites = guild, number, name, overwrites
        self.mention, self.members, self.send = f"<#{number}>", [], AsyncMock()

    async def edit(self, **changes):
        if self.guild.broken:
            raise discord.HTTPException(NS(status=403, reason="x"), "x")
        self.__dict__.update({k: v for k, v in changes.items() if k != "reason"})

    async def delete(self, reason=None):
        del self.guild.channels[self.id]


class Me:
    guild_permissions = discord.Permissions.all()


class Guild:
    id, unavailable, broken = 1, False, False

    def __init__(self):
        role = MagicMock(spec=discord.Role)
        self.default_role, self.channels, self.categories = role, {}, []
        self.me = Me()

    def _add(self, voice):
        async def make(name, **extra):
            number = 100 + len(self.channels)
            self.channels[number] = Channel(self, number, voice, name, **extra)
            return self.channels[number]
        return make

    create_text_channel = property(lambda self: self._add(False))
    create_voice_channel = property(lambda self: self._add(True))

    async def create_category(self, name, **_):
        self.categories.append(NS(name=name, channels=[]))
        return self.categories[-1]

    def get_channel(self, number):
        return self.channels.get(number)

    async def fetch_channel(self, number):
        raise discord.NotFound(NS(status=404, reason="x"), "x")

    def get_member(self, user):
        return None


@pytest.fixture
def world():
    w = Wallet(":memory:")
    for user in range(2, 12):
        w._change(1, user, 3_000_000, "測試")
    guild = Guild()
    bot = MagicMock(wallet=w, guilds=[guild])
    bot.get_partial_messageable = lambda number: guild.channels.get(number) or NS(send=AsyncMock())
    yield NS(pets=Pets(w, catalog()), guild=guild, cog=cog_r.RoomCog(bot), wallet=w)
    w.close()


def owner(user=2):
    return NS(id=user, display_name="小明", mention=f"<@{user}>")


def seen(channel):
    return {t.id for t, o in channel.overwrites.items() if isinstance(t, discord.Object) and o.view_channel}


def test_create_invite_kick(world):
    async def run():
        cog, guild = world.cog, world.guild
        with pytest.raises(RoomError, match="先買或租"):
            await cog.create(guild, owner(), False)
        world.pets.rent_home(1, 2, HOMES["live_daan_park"], NOW)
        with pytest.raises(RoomError, match="公共場所"):
            await cog.create(guild, owner(), False)
        world.pets.buy_home(1, 2, HOMES["keelung"], NOW)
        channel = await cog.create(guild, owner(), False)
        assert channel.overwrites[guild.default_role].view_channel is False and seen(channel) == {2}
        with pytest.raises(RoomError, match="已經有"):
            await cog.create(guild, owner(), True)
        room = cog.rooms.of(1, 2)
        with pytest.raises(RoomError, match="只有屋主"):
            await cog.invite(guild, room, 3, [4])
        assert await cog.invite(guild, room, 2, [3, 4, 2, 3]) == [3, 4] and seen(channel) == {2, 3, 4}
        with pytest.raises(RoomError, match="最多邀請 3"):
            await cog.invite(guild, room, 2, [5, 6])
        cog.rooms.family.block(1, 5, 2)
        with pytest.raises(RoomError, match="封鎖"):
            await cog.invite(guild, room, 2, [5])
        await cog.take_out(guild, room, 3)
        assert seen(channel) == {2, 4} and cog.rooms.of(1, 2).guests == (4,)
        guild.broken = True  # Discord 失敗時名單不變
        with pytest.raises(discord.HTTPException):
            await cog.invite(guild, room, 2, [6])
        with pytest.raises(discord.HTTPException):
            await cog.take_out(guild, room, 4)
        assert cog.rooms.of(1, 2).guests == (4,)

    asyncio.run(run())


def test_partner_is_free_and_manages(world):
    async def run():
        cog, guild = world.cog, world.guild
        world.pets.buy_home(1, 2, HOMES["keelung"], NOW)
        family = cog.rooms.family
        family.accept(family.propose(1, MARRY, 2, 3, NOW).id, 3, NOW)
        await cog.create(guild, owner(), True)
        room = cog.rooms.of(1, 2)
        assert not cog.rooms.manages(room, 3)  # 還沒有被邀請
        await cog.invite(guild, room, 2, [3, 4, 5, 6])
        room = cog.rooms.of(1, 2)
        assert cog.rooms.used(room) == 3 and cog.rooms.manages(room, 3) and not cog.rooms.manages(room, 4)
        assert "💍 <@3>" in cog.embed(room).description
        family.divorce(1, 3, NOW)
        assert not cog.rooms.manages(room, 3)

    asyncio.run(run())


def test_lock_restore_and_delete(world):
    async def run():
        cog, guild, pets = world.cog, world.guild, world.pets
        pets.buy_home(1, 2, HOMES["keelung"], NOW)
        channel = await cog.create(guild, owner(), False)
        await cog.invite(guild, cog.rooms.of(1, 2), 2, [3])
        await cog.step(NOW)
        assert cog.rooms.of(1, 2).closes == 0
        pets.leave_home(1, 2, HOMES["keelung"], NOW)
        await cog.step(NOW)
        locked = next(o for t, o in channel.overwrites.items() if getattr(t, "id", 0) == 3)
        assert cog.rooms.of(1, 2).closes == NOW + GRACE_SECONDS and locked.view_channel and locked.send_messages is False
        with pytest.raises(UserError, match="鎖定"):
            await cog.invite(guild, cog.rooms.of(1, 2), 2, [4])
        pets.buy_home(1, 2, HOMES["pingtung"], NOW)
        await cog.step(NOW + 60)
        assert cog.rooms.of(1, 2).closes == 0 and seen(channel) == {2, 3}
        pets.leave_home(1, 2, HOMES["pingtung"], NOW)
        await cog.step(NOW + 120)
        cog.rooms.resume(NOW + 10 * GRACE_SECONDS)  # 停機很久也會再等一天
        await cog.step(NOW + 10 * GRACE_SECONDS)
        assert guild.channels
        await cog.step(NOW + 11 * GRACE_SECONDS)
        assert not guild.channels and cog.rooms.of(1, 2) is None

    asyncio.run(run())


def test_deleted_channel_and_missing_permission(world):
    async def run():
        cog, guild = world.cog, world.guild
        world.pets.buy_home(1, 2, HOMES["keelung"], NOW)
        channel = await cog.create(guild, owner(), False)
        await cog.on_guild_channel_delete(channel)
        assert cog.rooms.of(1, 2) is None
        await cog.create(guild, owner(), False)
        guild.channels.clear()  # 停機時被刪除
        it = NS(guild=guild, guild_id=1, user=owner(), response=AsyncMock(), followup=AsyncMock())
        await cog.open(it)
        assert "開設" in it.followup.send.await_args.kwargs["embed"].title
        guild.me.guild_permissions = discord.Permissions(view_channel=True)
        with pytest.raises(RoomError, match="管理頻道、管理身份組"):
            await cog.create(guild, owner(), False)

    asyncio.run(run())


def test_buttons(world):
    async def run():
        cog, guild = world.cog, world.guild
        world.pets.buy_home(1, 2, HOMES["keelung"], NOW)
        channel = await cog.create(guild, owner(), False)
        await cog.invite(guild, cog.rooms.of(1, 2), 2, [3])
        view = cog_r.RoomView(cog)
        assert view.is_persistent()

        def press(user):
            return NS(guild=guild, guild_id=1, channel_id=channel.id, user=owner(user), response=AsyncMock(), followup=AsyncMock(), edit_original_response=AsyncMock())

        with pytest.raises(RoomError, match="只有屋主"):
            await view.children[4].callback(press(3))
        it = press(2)
        await view.children[1].callback(it)
        menu = it.response.send_message.await_args.kwargs["view"].children[0]
        assert [o.value for o in menu.options] == ["3"]
        await view.children[3].callback(press(3))
        assert seen(channel) == {2}
        it = press(2)
        await view.children[4].callback(it)
        await it.response.send_message.await_args.kwargs["view"].children[0].callback(press(2))
        assert not guild.channels and cog.rooms.of(1, 2) is None

    asyncio.run(run())
