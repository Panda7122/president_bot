import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from PIL import Image

from president_bot.cogs import boards as cog_boards
from president_bot.games.boards import Banqi, Go, WesternChess, Xiangqi
from president_bot.games.boards import xiangqi as xq
from president_bot.wallet import Wallet


def moves(game, text):
    for m in text.split():
        game.play(m)
    return game


# ---------- 西洋棋 ----------
def test_chess_endings():
    assert moves(WesternChess(), "f3 e5 g4 d8h4").result == (1, "將死")
    assert moves(WesternChess(), "Nf3 Nf6 Ng1 Ng8 " * 2).result == (None, "同一局面出現三次")
    assert moves(WesternChess("7k/5K2/8/6Q1/8/8/8/8 w - - 0 1"), "g5g6").result == (None, "逼和")


def test_chess_special_moves():
    g = moves(WesternChess("4k3/P7/8/8/8/8/8/4K2R w K - 0 1"), "a7a8")
    assert str(g.board.piece_at(56)) == "Q"
    assert moves(WesternChess("4k3/8/8/8/8/8/8/4K2R w K - 0 1"), "0-0").turn == 1
    with pytest.raises(ValueError):
        g.play("e1e5")


# ---------- 象棋 ----------
def perft(board, is_red, depth):
    if depth == 0:
        return 1
    return sum(
        perft(xq.after(board, a, (x, y)), not is_red, depth - 1)
        for a, p in list(board.items()) if xq.red(p) == is_red
        for x in range(9) for y in range(10) if xq.legal(board, a, (x, y))
    )


def test_xiangqi_move_counts():
    """與公認的起始局面合法步數比對。"""
    board = xq.parse_board(xq.START)
    assert perft(board, True, 1) == 44
    assert perft(board, True, 2) == 1_920


def test_xiangqi_rules():
    with pytest.raises(ValueError, match="不能這樣走"):
        moves(Xiangqi(), "b1d2")  # 拐馬腳
    with pytest.raises(ValueError, match="將軍"):
        moves(Xiangqi("4k4/9/9/9/4R4/9/9/9/9/4K4"), "e6d6")  # 將帥照面
    with pytest.raises(ValueError, match="沒有你的棋子"):
        moves(Xiangqi(), "a10a9")
    assert moves(Xiangqi(), "b3e3 h10g8 h3i3").result is None


def test_xiangqi_endings():
    assert moves(Xiangqi("3k5/9/9/9/9/9/9/R8/1R7/4K4"), "a3a10").result is None
    assert moves(Xiangqi("3k5/1R7/9/9/9/9/9/R8/9/4K4"), "a3a10").result == (0, "將死")
    assert moves(Xiangqi("3k5/9/9/4R4/9/9/9/9/9/4K4"), "e7e9").result == (0, "困斃，對方無子可動")


def test_xiangqi_perpetual_check_loses():
    g = Xiangqi("3k5/9/9/9/9/9/9/R8/9/5K3")
    with_result = None
    for m in "a3a10 d10d9 a10a9 d9d10 a9a10 d10d9 a10a9 d9d10 a9a10".split():
        g.play(m)
        if g.result:
            with_result = g.result
            break
    assert with_result == (1, "紅方長將")


def test_xiangqi_repetition_draw():
    g = Xiangqi()
    for m in ("a1a2 a10a9 a2a1 a9a10 " * 2).split():
        g.play(m)
    assert g.result == (None, "同一局面出現三次")


# ---------- 圍棋 ----------
def test_go_capture_ko_and_suicide():
    g = moves(Go(9), "B1 C1 A2 D2 C2 C3 J9 B2")  # 白 B2 提掉沒氣的黑 C2
    assert g.captured == [0, 1] and (2, 1) not in g.stones
    k = Go(9)
    k.stones = {(1, 0): 0, (0, 1): 0, (1, 2): 0, (2, 0): 1, (3, 1): 1, (2, 2): 1, (1, 1): 1}
    k.play("C2")  # 黑提白 B2
    assert k.captured == [1, 0] and (1, 1) not in k.stones
    with pytest.raises(ValueError, match="打劫"):
        k.play("B2")
    moves(k, "J9 J1")
    k.play("B2")
    assert k.captured == [1, 1]
    s = Go(9)
    s.stones, s.turn = {(1, 0): 0, (0, 1): 0}, 1
    with pytest.raises(ValueError, match="自殺"):
        s.play("A1")


def test_go_scoring():
    g = Go(9)
    g.stones = {(x, 4): 0 for x in range(9)} | {(x, 5): 1 for x in range(9)} | {(0, 0): 1}
    g.pass_turn(), g.pass_turn()
    assert g.scoring
    assert g.score() == (9, 36 + 1 + 7.5)  # 白的死子讓黑地變成公地
    g.toggle_dead("A1")
    assert g.score() == (45, 36 + 7.5)
    g.finish()
    assert g.result[0] == 0
    with pytest.raises(ValueError):
        g.point("I5")


# ---------- 暗棋 ----------
def banqi(layout):
    """layout 為 {座標: (顏色, 階級)}，全部翻開，先手為紅方。"""
    g = Banqi([])
    g.board = {("abcdefgh".index(k[0]), int(k[1]) - 1): v for k, v in layout.items()}
    g.first_color = 0
    return g


def test_banqi_setup_and_first_flip():
    g = Banqi()
    assert len(g.board) == 32 and len(g.hidden) == 32
    g.play("c2")
    assert g.color(0) == g.board[2, 1][0] and g.turn == 1
    with pytest.raises(ValueError, match="沒有蓋著"):
        g.play("c2")


@pytest.mark.parametrize("attacker,target,ok", [
    (0, 1, True), (1, 0, False), (6, 0, True), (0, 6, False), (3, 3, True), (6, 5, False), (4, 5, True),
])
def test_banqi_ranks(attacker, target, ok):
    g = banqi({"a1": (0, attacker), "a2": (1, target), "h4": (1, 0)})
    if ok:
        g.play("a1a2")
        assert g.board[0, 1] == (0, attacker)
    else:
        with pytest.raises(ValueError):
            g.play("a1a2")


def test_banqi_cannon():
    with pytest.raises(ValueError):
        banqi({"a1": (0, 5), "b1": (1, 6)}).play("a1b1")
    with pytest.raises(ValueError):
        banqi({"a1": (0, 5), "d1": (1, 6)}).play("a1d1")
    g = banqi({"a1": (0, 5), "b1": (0, 6), "d1": (1, 0)})
    g.play("a1 d1")
    assert g.result == (0, "吃光對方所有棋子")


def test_banqi_blocked_and_draw():
    g = banqi({"b2": (0, 1), "b1": (0, 1), "a1": (1, 6), "h4": (0, 6)})
    g.play("b2a2")
    assert g.result == (0, "對方無法行動")
    g = banqi({"a1": (0, 1), "h4": (1, 1)})
    for i in range(50):
        g.play(("a1a2", "h4h3", "a2a1", "h3h4")[i % 4])
    assert g.result[0] is None


# ---------- 對局流程 ----------
def click(user):
    return SimpleNamespace(guild_id=1, user=SimpleNamespace(id=user, mention="@"), response=AsyncMock(), edit_original_response=AsyncMock())


def said(it):
    return it.response.send_message.await_args.args[0]


@pytest.fixture
def cog():
    w = Wallet(":memory:")
    yield cog_boards.Boards(MagicMock(wallet=w))
    w.close()


def test_every_board_renders():
    for game in (WesternChess(), Xiangqi(), Go(9), Go(13), Go(19), Banqi()):
        assert min(Image.open(io.BytesIO(game.render())).size) > 300


def test_match_flow(cog):
    async def run():
        invite = cog_boards.Invite(cog, WesternChess(), click(1), 2)
        for stranger in (1, 3):
            it = click(stranger)
            await invite.accept.callback(it)
            assert "不能接受" in said(it)
        accepted = click(2)
        await invite.accept.callback(accepted)
        match = accepted.response.edit_message.await_args.kwargs["view"]
        white, black = match.players
        wrong, watcher = click(black), click(9)
        await match.move(wrong, "e5")
        assert "還沒輪到你" in said(wrong)
        assert not await match.interaction_check(watcher)
        bad = click(white)
        await match.move(bad, "e2e5")
        assert "不合法" in said(bad)
        for user, m in ((white, "f3"), (black, "e5"), (white, "g4")):
            await match.move(click(user), m)
        await match.press_draw(click(white))
        assert match.draw_offer == 0
        last = click(black)
        await match.move(last, "Qh4")
        assert "獲勝：將死" in last.response.edit_message.await_args.kwargs["embed"].description
        late = click(white)
        await match.press_resign(late)
        assert "已經結束" in said(late)
        await asyncio.wait_for(match.clock, 1)
        assert cog.records.of(1, black) == [("西洋棋", 1, 0, 0)]
        assert cog.records.of(1, white) == [("西洋棋", 0, 1, 0)]

    asyncio.run(run())


def test_timeout_loses(cog):
    async def run():
        game = Banqi()
        game.move_seconds = 0.05
        match = cog_boards.Match(cog.records, game, [1, 2], click(1))
        await asyncio.wait_for(match.run_clock(), 1)
        assert game.result == (1, "對方超過時限")
        match.latest.edit_original_response.assert_awaited_once()

    asyncio.run(run())
    assert cog.records.of(1, 2) == [("暗棋", 1, 0, 0)]


def test_draw_and_go_scoring(cog):
    async def run():
        match = cog_boards.Match(cog.records, Xiangqi(), [1, 2], click(1))
        await match.press_draw(click(1))
        await match.press_draw(click(2))
        assert match.game.result == (None, "雙方同意")
        match = cog_boards.Match(cog.records, Go(9), [1, 2], click(1))
        await match.move(click(1), "E5")
        await match.press_pass(click(2))
        await match.press_pass(click(1))
        assert match.game.scoring
        await match.press_agree(click(1))
        await match.mark_dead(click(2), "E5")  # 改變標記後要重新確認
        assert not match.agreed
        await match.mark_dead(click(2), "E5")
        await match.press_agree(click(1))
        await match.press_agree(click(2))
        assert match.game.result[0] == 0 and match.over

    asyncio.run(run())


def test_chess_group_is_bound_in_both_languages():
    async def run():
        from discord import app_commands
        from discord.ext import commands

        from president_bot.aliases import add_english

        bot = commands.Bot("!", intents=discord.Intents.none())
        bot.wallet = Wallet(":memory:")
        cog = cog_boards.Boards(bot)
        await bot.add_cog(cog)
        add_english(bot.tree)
        for group, names in (("下棋", {"西洋棋", "象棋", "圍棋", "暗棋"}), ("boardgame", {"chess", "xiangqi", "go", "banqi"})):
            found = bot.tree.get_command(group)
            assert isinstance(found, app_commands.Group) and {c.name for c in found.commands} == names
            for command in found.commands:
                it = click(1)
                await command._do_call(it, {})
                assert "徵求對手" in it.response.send_message.await_args.kwargs["embed"].description
        bot.wallet.close()

    asyncio.run(run())
