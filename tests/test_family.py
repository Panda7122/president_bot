import asyncio
import io
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from PIL import Image

from president_bot import family as f
from president_bot import family_image as fi
from president_bot.cogs import family as cog_f
from president_bot.cogs.economy import Economy
from president_bot.wallet import UserError, Wallet

NOW = 1_800_000_000


@pytest.fixture
def family():
    w = Wallet(":memory:")
    for user in range(1, 20):
        w._change(1, user, 99_000, "測試")
    yield f.Family(w)
    w.close()


def tie(family, kind, a, b, now=NOW):
    return family.accept(family.propose(1, kind, a, b, now).id, b, now)


def test_marriage_charges_once_and_divorce(family):
    request = family.propose(1, f.MARRY, 1, 2, NOW)
    assert family.wallet.balance(1, 1) == 100_000
    with pytest.raises(UserError, match="不是給你的"):
        family.accept(request.id, 3, NOW)
    family.accept(request.id, 2, NOW)
    with pytest.raises(UserError, match="失效"):
        family.accept(request.id, 2, NOW)
    assert family.partner(1, 1) == (2, NOW) and family.partner(1, 2) == (1, NOW) and family.partner(9, 1) is None
    assert family.wallet.balance(1, 1) == 100_000 - f.PRICES[f.MARRY] and family.wallet.balance(1, 2) == 100_000
    with pytest.raises(UserError, match="已經結婚"):
        family.propose(1, f.MARRY, 3, 2, NOW)
    assert family.divorce(1, 2, NOW) == 1 and family.partner(1, 1) is None
    with pytest.raises(UserError, match="剛離婚"):
        family.propose(1, f.MARRY, 3, 2, NOW)
    tie(family, f.MARRY, 1, 3)  # 被離婚的人不用等
    tie(family, f.MARRY, 4, 2, NOW + f.REMARRY_SECONDS)


def test_state_is_rechecked_on_accept(family):
    a, b = family.propose(1, f.MARRY, 1, 3, NOW), family.propose(1, f.MARRY, 2, 3, NOW)
    family.accept(a.id, 3, NOW)
    with pytest.raises(UserError, match="已經結婚"):
        family.accept(b.id, 3, NOW)
    poor = family.propose(1, f.ADOPT, 4, 5, NOW)
    family.wallet._change(1, 4, -100_000, "花掉")
    with pytest.raises(UserError, match="不夠付"):
        family.accept(poor.id, 5, NOW)
    assert family.ties(1).parent(5) is None and family.request(poor.id, NOW)
    assert family.request(poor.id, NOW + f.REQUEST_SECONDS) is None
    newer = family.propose(1, f.ADOPT, 2, 6, NOW)
    assert family.request(b.id, NOW) is None and family.request(newer.id, NOW)


def test_adoption_rules(family):
    tie(family, f.ADOPT, 1, 2), tie(family, f.ADOPT, 1, 3), tie(family, f.ADOPT, 2, 4)
    for kind, a, b, text in (
        (f.ADOPT, 5, 2, "已經有家長"), (f.ADOPT, 4, 1, "長輩"), (f.ADOPT, 1, 1, "自己"),
        (f.MARRY, 2, 3, "近親"), (f.MARRY, 1, 4, "近親"), (f.MARRY, 4, 1, "近親"), (f.MARRY, 3, 4, "近親"),
    ):
        with pytest.raises(UserError, match=text):
            family.propose(1, kind, a, b, NOW)
    tie(family, f.MARRY, 4, 6)
    tie(family, f.ADOPT, 7, 8), tie(family, f.MARRY, 8, 9)
    for parent, child in ((1, 6), (4, 6), (7, 9), (9, 7)):  # 都會讓近親變成夫妻
        with pytest.raises(UserError, match="夫妻"):
            family.propose(1, f.ADOPT, parent, child, NOW)
    for child in (10, 11, 12):
        tie(family, f.ADOPT, 1, child)
    with pytest.raises(UserError, match="最多領養"):
        family.propose(1, f.ADOPT, 1, 13, NOW)
    with pytest.raises(UserError, match="不是你的孩子"):
        family.disown(1, 2, 3)
    family.disown(1, 1, 3)
    assert family.run_away(1, 2) == 1 and family.ties(1).children(1) == [10, 11, 12]
    with pytest.raises(UserError, match="沒有家長"):
        family.run_away(1, 2)


def test_block_works_both_ways_and_cancels(family):
    request = family.propose(1, f.MARRY, 1, 2, NOW)
    family.block(1, 2, 1)
    assert family.request(request.id, NOW) is None
    for a, b in ((1, 2), (2, 1)):
        with pytest.raises(UserError, match="封鎖"):
            family.propose(1, f.MARRY, a, b, NOW)
    with pytest.raises(UserError, match="沒有封鎖"):
        family.unblock(1, 1, 2)
    family.unblock(1, 2, 1)
    family.propose(1, f.MARRY, 1, 2, NOW)


def test_tree_image(family):
    png = io.BytesIO()
    Image.new("RGB", (64, 64), "green").save(png, "PNG")
    for kind, a, b in ((f.ADOPT, 1, 2), (f.ADOPT, 2, 3), (f.MARRY, 3, 4), (f.ADOPT, 3, 5), (f.ADOPT, 4, 6), (f.MARRY, 5, 7), (f.ADOPT, 7, 8), (f.ADOPT, 7, 9), (f.ADOPT, 9, 10)):
        tie(family, kind, a, b)
    ties = family.ties(1)
    assert set(fi.members(ties, 3)) == set(range(1, 10)) and fi.members(ties, 15) == [15]
    if fi.font() is None:
        pytest.skip("沒有中文字型")
    people = {i: fi.Person(f"成員{i}🐱名字很長很長很長", png.getvalue() if i % 2 else b"bad") for i in range(1, 16)}
    for user in range(1, 16):
        with Image.open(io.BytesIO(fi.draw_tree(ties, user, people))) as image:
            assert image.width > 100
    assert fi.fit("🐱") == "？" and fi.fit("王小明") == "王小明"


# ---------- 指令 ----------
def click(user, channel=50):
    it = NS(guild_id=1, channel_id=channel, user=NS(id=user, display_name=f"成員{user}", mention=f"<@{user}>"), response=AsyncMock(), followup=AsyncMock(), guild=MagicMock(id=1))
    return it


def test_proposal_buttons(family, monkeypatch):
    monkeypatch.setattr(cog_f, "time", NS(time=lambda: NOW))

    async def run():
        bot = MagicMock(wallet=family.wallet)
        announce = bot.get_partial_messageable.return_value.send = AsyncMock()
        cog = cog_f.FamilyCog(bot)
        cog.settings.set(1, cog_f.CHANNEL, "77")
        cog.give_role = AsyncMock()
        ask = click(1)
        await cog.marry.callback(cog, ask, NS(id=2, bot=False, mention="<@2>"))
        view = ask.response.send_message.await_args.kwargs["view"]
        assert [b.item.label for b in view.children] == ["答應", "拒絕", "收回"]
        again = click(1)
        await cog.marry.callback(cog, again, NS(id=3, bot=False, mention="<@3>"))
        assert "剛才" in again.response.send_message.await_args.args[0]
        request_id = view.children[0].request_id
        for user, act in ((3, "accept"), (1, "accept"), (2, "withdraw")):
            wrong = click(user)
            await cog.answer(wrong, act, request_id)
            wrong.response.edit_message.assert_not_awaited()
        yes = click(2)
        await cog.answer(yes, "accept", request_id)
        assert "結婚了" in yes.response.edit_message.await_args.kwargs["embed"].description
        cog.give_role.assert_awaited_once()
        announce.assert_awaited_once()
        late = click(2)
        await cog.answer(late, "accept", request_id)
        assert "失效" in late.response.edit_message.await_args.kwargs["embed"].description
        assert "<@2>" in cog.profile_embed(1, NS(id=1, display_name="甲")).fields[0].value
        leave = click(1)
        await cog.divorce.callback(cog, leave)
        await leave.response.send_message.await_args.kwargs["view"].children[0].callback(click(1))
        assert family.partner(1, 2) is None and announce.await_count == 2

    asyncio.run(run())


def test_married_sign_in_bonus(family):
    async def run():
        tie(family, f.MARRY, 1, 2)
        before = family.wallet.balance(1, 2)
        cog = Economy(NS(wallet=family.wallet))
        it = click(2)
        await cog.daily.callback(cog, it)
        assert family.wallet.balance(1, 2) == before + 600 and "已婚" in it.response.send_message.await_args.args[0]

    asyncio.run(run())


def test_dynamic_button_pattern():
    match = cog_f.Answer.__discord_ui_compiled_template__.fullmatch("family:decline:12")
    item = asyncio.run(cog_f.Answer.from_custom_id(None, None, match))
    assert (item.act, item.request_id, item.item.style) == ("decline", 12, discord.ButtonStyle.danger)
