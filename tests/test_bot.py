import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from president_bot.aliases import NAMES
from president_bot.bot import PresidentBot
from president_bot.cogs.economy import Economy
from president_bot.cogs.shop import ItemPanel
from president_bot.cogs import casino
from president_bot.config import Config
from president_bot.wallet import STARTING_BALANCE, Wallet


@pytest.fixture(autouse=True)
def no_animation_delay(monkeypatch):
    monkeypatch.setattr(casino, "pause", AsyncMock())


def fake_interaction(user_id=2):
    return SimpleNamespace(
        guild_id=1, channel_id=50, user=SimpleNamespace(id=user_id), response=AsyncMock(), edit_original_response=AsyncMock()
    )


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


def registered(tmp_path, stocks=False):
    async def run():
        bot = PresidentBot(Config("x", None, Path(tmp_path / "bot.db"), stocks_enabled=stocks))
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("president_bot.sentiment.SentimentModel.load", lambda self: None)
            await bot.load_all()
        payload = {cmd.name: cmd.to_dict(bot.tree) for cmd in bot.tree.get_commands()}
        await bot.close()
        return payload

    return asyncio.run(run())


def test_every_command_has_chinese_and_english(tmp_path):
    payload = registered(tmp_path, stocks=True)
    top = {k: v if isinstance(v, str) else v[0] for k, v in NAMES.items() if " " not in k}
    assert set(payload) == set(top) | set(top.values())
    assert len(payload) <= 100  # Discord 的上限
    for chinese, english in top.items():
        a, b = payload[chinese], payload[english]
        assert a["description"] == b["description"] and len(a["options"]) == len(b["options"])
        assert english.isascii() and all(o["name"].isascii() for o in b["options"])
    play = [o["name"] for o in payload["play"]["options"]]
    assert play == ["song", "bid"] and [o["name"] for o in payload["點歌"]["options"]] == ["歌曲", "出價"]
    buy = next(o for o in payload["lottery"]["options"] if o["name"] == "buy")
    assert [o["name"] for o in buy["options"]] == ["game", "count", "numbers"] and len(buy["options"][0]["choices"]) == 3


def test_english_command_runs_same_code(tmp_path):
    async def run():
        bot = PresidentBot(Config("x", None, Path(tmp_path / "bot.db")))
        await bot.load_all()
        chinese, english = bot.tree.get_command("錢包"), bot.tree.get_command("wallet")
        assert english.callback is chinese.callback and english.binding is chinese.binding
        it = fake_interaction()
        it.user.bot, it.user.mention = False, "@"
        await english._do_call(it, {"member": None})
        assert "1,000" in it.response.send_message.await_args.args[0]
        await bot.close()

    asyncio.run(run())


def test_mines_win_and_double_cash_out(wallet):
    async def run():
        it = fake_interaction()
        view = casino.MinesView(wallet, it, 100, 4)
        await view.start(view.embed())
        safe = next(i for i in range(20) if i not in view.game.mines)
        await view.cells[safe].callback(it)
        expected = STARTING_BALANCE - 100 + view.game.multiplier
        await view.cash_out(it)
        assert not await view.interaction_check(it)
        assert wallet.balance(1, 2) == expected

    asyncio.run(run())


def test_mines_loss_and_other_player_blocked(wallet):
    async def run():
        it = fake_interaction()
        view = casino.MinesView(wallet, it, 100, 4)
        assert not await view.interaction_check(fake_interaction(99))
        await view.cells[next(iter(view.game.mines))].callback(it)
        assert view.finished and wallet.balance(1, 2) == STARTING_BALANCE - 100

    asyncio.run(run())


def test_timeout_without_moves_refunds(wallet):
    async def run():
        for make in (lambda i: casino.MinesView(wallet, i, 100, 4), lambda i: casino.ElevatorView(wallet, i, 100)):
            view = make(fake_interaction())
            await view.on_timeout()
            assert wallet.balance(1, 2) == STARTING_BALANCE

    asyncio.run(run())


def test_failed_send_refunds(wallet):
    async def run():
        it = fake_interaction()
        it.response.send_message.side_effect = RuntimeError
        view = casino.ElevatorView(wallet, it, 100)
        with pytest.raises(RuntimeError):
            await view.start(view.embed())
        assert wallet.balance(1, 2) == STARTING_BALANCE

    asyncio.run(run())


@pytest.mark.parametrize("name,args", [("coin", ("正面",)), ("slots", ()), ("plinko", ()), ("wheel", ())])
def test_instant_games_leave_no_open_bet(wallet, name, args):
    async def run():
        cog = casino.Casino(MagicMock(wallet=wallet))
        it = fake_interaction()
        await getattr(cog, name).callback(cog, it, 100, *args)
        assert "餘額" in it.edit_original_response.await_args.kwargs["embed"].footer.text

    asyncio.run(run())
    assert wallet.refund_open_bets() == 0


def test_baccarat_command(wallet):
    async def run():
        cog = casino.Casino(MagicMock(wallet=wallet))
        it = fake_interaction()
        await cog.baccarat.callback(cog, it, 10, 20, 5)
        assert "結果" in it.edit_original_response.await_args.kwargs["embed"].description

    asyncio.run(run())
    assert wallet.refund_open_bets() == 0


def test_missing_access_shows_invite_link(tmp_path, monkeypatch):
    async def run():
        bot = PresidentBot(Config("x", 123, tmp_path / "bot.db"))
        bot._connection.application_id = 456
        error = discord.Forbidden(MagicMock(status=403), {"code": 50001, "message": "Missing Access"})
        monkeypatch.setattr(bot.tree, "sync", AsyncMock(side_effect=error))
        try:
            with pytest.raises(SystemExit) as caught:
                await bot.setup_hook()
        finally:
            await bot.close()
        return str(caught.value)

    text = asyncio.run(run())
    assert "client_id=456" in text and "applications.commands" in text
    print(text)


def test_ready_warns_when_bot_is_not_a_member(tmp_path, caplog):
    async def run():
        bot = PresidentBot(Config("x", 123, tmp_path / "bot.db"))
        bot._connection.application_id = 456
        await bot.on_ready()
        await bot.close()

    asyncio.run(run())
    assert "不在伺服器中" in caplog.text and "client_id=456" in caplog.text


def test_ready_lists_visible_channels(tmp_path, monkeypatch, caplog):
    def channel(name, visible):
        c = MagicMock()
        c.name = name
        c.permissions_for.return_value.view_channel = visible
        return c

    async def run():
        bot = PresidentBot(Config("x", 123, tmp_path / "bot.db"))
        guild = MagicMock(text_channels=[channel("大廳", True), channel("密室", False)])
        monkeypatch.setattr(bot, "get_guild", lambda _: guild)
        await bot.on_ready()
        await bot.close()

    caplog.set_level("INFO")
    asyncio.run(run())
    assert "大廳" in caplog.text and "密室" not in caplog.text


def test_animation_failure_still_settles_and_shows_result(wallet):
    async def run():
        cog = casino.Casino(MagicMock(wallet=wallet))
        it = fake_interaction()
        error = discord.HTTPException(MagicMock(status=500), "壞掉")
        it.edit_original_response.side_effect = [error, None]
        await cog.slots.callback(cog, it, 100)
        assert it.edit_original_response.await_count == 2
        assert "餘額" in it.edit_original_response.await_args.kwargs["embed"].footer.text

    asyncio.run(run())
    assert wallet.refund_open_bets() == 0


def test_elevator_animation_blocks_input_then_reenables(wallet, monkeypatch):
    async def run():
        monkeypatch.setattr(casino.rules, "ride_elevator", lambda _: True)
        it = fake_interaction()
        view = casino.ElevatorView(wallet, it, 100)

        async def during(_):
            assert all(b.disabled for b in view.children)
            assert not await view.interaction_check(fake_interaction())

        monkeypatch.setattr(casino, "pause", during)
        await view.up.callback(it)
        assert view.floor == 2 and not view.finished
        assert not any(b.disabled for b in view.children)
        assert await view.interaction_check(fake_interaction())

        monkeypatch.setattr(casino.rules, "ride_elevator", lambda _: False)
        await view.up.callback(it)
        assert view.finished and all(b.disabled for b in view.children)
        assert wallet.balance(1, 2) == STARTING_BALANCE - 100

    asyncio.run(run())


def test_transfer_command(wallet):
    async def run():
        cog = Economy(SimpleNamespace(wallet=wallet))
        people = {i: SimpleNamespace(id=i, bot=i == 9, mention=f"<@{i}>") for i in (2, 3, 9)}
        for target, ok in ((2, False), (9, False), (3, True)):
            it = fake_interaction()
            it.user = people[2]
            await cog.transfer.callback(cog, it, people[target], 250)
            sent = it.response.send_message.await_args.kwargs
            assert sent.get("ephemeral", False) != ok
        assert sent["allowed_mentions"].users == [people[3]]

    asyncio.run(run())
    assert (wallet.balance(1, 2), wallet.balance(1, 3)) == (737, 1250)


@pytest.mark.parametrize("command", ["貸款", "loan"])
def test_user_error_replies_once(tmp_path, command):
    """cog 與 bot 的錯誤處理都會被呼叫，確認使用者只會收到一則說明。"""
    async def run():
        bot = PresidentBot(Config("x", None, Path(tmp_path / "bot.db")))
        await bot.load_all()
        repay = bot.tree.get_command(command).get_command("還款" if command == "貸款" else "repay")
        it = fake_interaction()
        it.response.is_done = lambda: False
        with pytest.raises(app_commands.CommandInvokeError) as caught:
            await repay._do_call(it, {"amount": None})
        await repay._invoke_error_handlers(it, caught.value)
        await bot.tree.on_error(it, caught.value)
        it.response.send_message.assert_awaited_once()
        assert "沒有貸款" in it.response.send_message.await_args.args[0]
        await bot.close()

    asyncio.run(run())


@pytest.mark.parametrize("group,command,option", [("卡牌", "交換", "對方的卡牌"), ("card", "trade", "theirs")])
def test_card_autocomplete_in_both_languages(tmp_path, group, command, option):
    async def run():
        bot = PresidentBot(Config("x", None, Path(tmp_path / "bot.db")))
        await bot.load_all()
        trade = bot.tree.get_command(group).get_command(command)
        assert option in [o["name"] for o in trade.to_dict(bot.tree)["options"]]
        it = fake_interaction()
        it.response.is_done = lambda: False
        await trade._invoke_autocomplete(it, option, SimpleNamespace(**{option: "黑熊"}))
        assert [c.value for c in it.response.autocomplete.await_args.args[0]] == ["black_bear"]
        await bot.close()

    asyncio.run(run())


def test_summon_scroll_reaches_monster_cog(tmp_path):
    """用真的機器人物件確認道具找得到怪物功能，而且一般成員看得到怪物指令（要選職業）。"""
    async def run():
        bot = PresidentBot(Config("x", None, Path(tmp_path / "bot.db")))
        await bot.load_all()
        assert bot.tree.get_command("monster").default_permissions is bot.tree.get_command("怪物").default_permissions is None
        shop, it = bot.get_cog("ShopCog"), fake_interaction()
        it.user.display_name, it.client, it.channel = "小明", bot, SimpleNamespace(send=AsyncMock())
        scroll = shop.items.catalog.shop["summon_scroll"]
        shop.items.buy(1, 2, scroll)
        await ItemPanel(shop, it).use(it, scroll)
        it.channel.send.assert_awaited_once()
        assert shop.items.owned(1, 2) == {}
        await bot.close()

    asyncio.run(run())
