import asyncio
import shutil
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from president_bot import cards as c
from president_bot import catalog as cat
from president_bot import pets as p
from president_bot.cogs import cards as cog_cards
from president_bot.cogs import pets as cog_pets
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import InsufficientFunds, Wallet

HOUR = 3600


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


@pytest.fixture
def cards(wallet):
    return c.Cards(wallet, cat.catalog())


@pytest.fixture
def pets(wallet):
    return p.Pets(wallet, cat.catalog())


def click(user=2):
    it = NS(guild_id=1, user=NS(id=user, display_name="小明", mention=f"<@{user}>", bot=False), response=AsyncMock(), followup=AsyncMock())
    it.edit_original_response = AsyncMock()
    return it


# ---------- 清單 ----------
def test_bundled_catalog_is_complete():
    data = cat.catalog()
    assert len(data.cards) == 20 and all(x.image for x in data.cards.values())
    assert all(s.image for pet in data.pets.values() for s in pet.stages)
    used = {x.image for x in data.cards.values()} | {s.image for pet in data.pets.values() for s in pet.stages}
    used |= {x.image for x in data.loot.values()}
    assert used == set((cat.CONTENT / "images").rglob("*.*"))
    total = sum(r.weight for r in data.rarities.values())
    assert sum(r.weight * r.refund for r in data.rarities.values()) / total < data.draw_price  # 分解不能賺錢


@pytest.mark.parametrize("old,new,message", [
    ('id = "rice_ball"', 'id = "bubble_tea"', "飯糰.*重複"), ('rarity = "SSR"', 'rarity = "UR"', "沒有 UR"),
    ('image = "cards/mango.png"', 'image = "../../.env"', "芒果.*images"), ('weight = 70', 'weight = "多"', "weight"),
    ("price = 100 ", "price = 0 ", "price"), ("level = 5", "level = 1", "由小到大"), ('id = "dog"', 'id = "小狗"', "英文"),
    ("[draw]", "[draw", "格式錯誤"), ('area = "森林"', 'area = "火星"', "野豬.*火星"),
    ('id = "rabbit"', 'id = "shark"', "野兔.*重複"), ("\ntank = false", "\ntank = 0", "true 或 false"), ("need = 0", "need = 5", "need = 0"), ('color = "#42a5f5"', 'color = "blue"', "color"),
])
def test_mistakes_are_explained(tmp_path, old, new, message):
    text = (cat.CONTENT / "catalog.toml").read_text()
    assert old in text
    (tmp_path / "catalog.toml").write_text(text.replace(old, new, 1))
    with pytest.raises(cat.CatalogError, match=message):
        cat.load_catalog(tmp_path)


def test_missing_or_broken_images_still_work(tmp_path):
    shutil.copy(cat.CONTENT / "catalog.toml", tmp_path)
    folder = tmp_path / "images/cards"
    folder.mkdir(parents=True)
    (folder / "mango.png").write_text("不是圖片")
    Image.new("P", (50, 20)).save(folder / "eel.png")
    data = cat.load_catalog(tmp_path)
    assert data.cards["slippers"].image is None and data.cards["mango"].image
    assert c.draw_sheet([data.cards[x] for x in ("slippers", "mango", "eel")])[:4] == b"\x89PNG"


# ---------- 卡牌 ----------
def test_draw_recycle(cards, monkeypatch):
    mango, tea = cards.find("芒果"), cards.find("bubble_tea")
    picks = iter([mango, mango, tea, mango, tea])
    monkeypatch.setattr(c, "rng", NS(choice=lambda pool: next(picks), choices=lambda r, w, k: r[:1] * k))
    assert [new for _, new in cards.draw(1, 2, 4)] == [True, False, True, False]
    assert cards.owned(1, 2) == {"mango": 3, "bubble_tea": 1} and cards.owned(9, 2) == {}
    with pytest.raises(c.CardError, match="珍珠奶茶"):
        cards.recycle(1, 2, tea)
    assert cards.recycle(1, 2, None) == (2, 120)
    assert cards.owned(1, 2) == {"mango": 1, "bubble_tea": 1} and cards.wallet.balance(1, 2) == START - 400 + 120
    with pytest.raises(c.CardError):
        cards.recycle(1, 2, None)
    cards.wallet._change(1, 2, -700, "測試")
    with pytest.raises(InsufficientFunds):
        cards.draw(1, 2, 1)
    assert sum(cards.owned(1, 2).values()) == 2


def test_draw_rates(cards):
    cards.wallet._change(1, 2, 2_000_000, "測試")
    got = [card.rarity.name for card, _ in cards.draw(1, 2, 20_000)]
    for name, rate in (("N", 0.7), ("R", 0.22), ("SR", 0.07), ("SSR", 0.01)):
        assert got.count(name) / 20_000 == pytest.approx(rate, abs=0.02 if rate > 0.05 else 0.004)


def test_trade_checks_again_on_accept(cards):
    mango, tea = cards.find("mango"), cards.find("bubble_tea")
    cards._add(1, 2, "mango"), cards._add(1, 3, "bubble_tea")

    async def run():
        cog = cog_cards.CardCog(NS(wallet=cards.wallet))
        it = click(2)
        await cog.trade.callback(cog, it, NS(id=3, bot=False, mention="<@3>"), "mango", "珍珠奶茶")
        offer = it.response.send_message.await_args.kwargs["view"]
        outsider = click(2)
        await offer.accept.callback(outsider)
        assert cards.owned(1, 2) == {"mango": 1}
        await offer.accept.callback(click(3))
        assert cards.owned(1, 2) == {"bubble_tea": 1} and cards.owned(1, 3) == {"mango": 1}
        again = click(3)
        await offer.accept.callback(again)  # 卡牌已經不在原主人手上
        assert "交換失敗" in again.response.edit_message.await_args.kwargs["embed"].description
        assert cards.owned(1, 2) == {"bubble_tea": 1}

    asyncio.run(run())
    with pytest.raises(c.CardError, match="一樣"):
        cards.check_trade(1, 2, tea, 3, tea)
    with pytest.raises(c.CardError, match="沒有「芒果」"):
        cards.check_trade(1, 2, mango, 3, tea)


def test_card_commands(cards):
    async def run():
        cards.wallet._change(1, 2, 5_000, "測試")
        cog = cog_cards.CardCog(NS(wallet=cards.wallet))
        for n in (1, 10):
            it = click()
            await cog.draw.callback(cog, it, n)
            assert it.followup.send.await_args.kwargs["embed"].image.url == "attachment://cards.png"
        it = click()
        await cog.album.callback(cog, it)
        assert "/ 20" in it.response.send_message.await_args.kwargs["embed"].description
        card = next(iter(cards.owned(1, 2)))
        it = click()
        await cog.view.callback(cog, it, card)
        assert it.response.send_message.await_args.kwargs["files"]
        choices = await cog.card_names(it, "芒")
        assert [x.value for x in choices] == ["mango"]

    asyncio.run(run())


# ---------- 寵物 ----------
def test_pet_decay_and_growth(pets):
    chicken, (feed, can, meal) = pets.find("小雞"), pets.catalog.foods.values()
    pets.adopt(1, 2, chicken, "  阿  雞 ", 0)
    with pytest.raises(p.PetError, match="一隻"):
        pets.adopt(1, 2, chicken, "二號", 0)
    assert pets.wallet.balance(1, 2) == START - 300
    pet = pets.get(1, 2, 5 * HOUR)
    assert (pet.name, pet.satiety, pet.mood, pet.level, pet.stage.name) == ("阿 雞", 50, 55, 1, "小雞")
    assert pets.feed(1, 2, feed, 5 * HOUR) == 8  # 恢復 30
    assert pets.play(1, 2, 5 * HOUR) == 10
    pet = pets.get(1, 2, 5 * HOUR)
    assert (pet.satiety, pet.mood, pet.exp) == (75, 80, 18)
    with pytest.raises(p.PetError, match="玩累"):
        pets.play(1, 2, 5 * HOUR + 1799)
    assert pets.feed(1, 2, meal, 5 * HOUR) == 6  # 只算實際恢復的 25
    with pytest.raises(p.PetError, match="吃不下"):
        pets.feed(1, 2, feed, 5 * HOUR)


def test_neglected_pet_stops_growing(pets):
    feed, can, meal = pets.catalog.foods.values()
    pets.adopt(1, 2, pets.find("chicken"), "雞", 0)
    later = 100 * HOUR
    assert (pets.get(1, 2, later).satiety, pets.get(1, 2, later).mood) == (0, 0)
    with pytest.raises(p.PetError, match="沒力氣"):
        pets.play(1, 2, later)
    assert pets.feed(1, 2, meal, later) == 0  # 照顧前狀態太差，沒有經驗
    assert pets.get(1, 2, later).healthy and pets.play(1, 2, later) == 10


def test_pet_levels_and_release(pets):
    pets.adopt(1, 2, pets.find("chicken"), "雞", 0)
    for exp, level, stage in ((39, 1, "小雞"), (40, 2, "小雞"), (400, 5, "小黃雞"), (2_640, 12, "戰鬥雞")):
        pets.db.execute("UPDATE pets SET exp = ?", (exp,))
        pet = pets.get(1, 2, 0)
        assert (pet.level, pet.stage.name) == (level, stage)
    with pytest.raises(p.PetError, match="名字不對"):
        pets.release(1, 2, "狗")
    pets.release(1, 2, "雞")
    assert pets.get(1, 2, 0) is None


def test_pet_panel(pets):
    async def run():
        cog = cog_pets.PetCog(NS(wallet=pets.wallet))
        it = click()
        await cog.adopt.callback(cog, it, "chicken", "雞")
        sent = it.response.send_message.await_args.kwargs
        panel = sent["view"]
        assert sent["files"][0].filename == "pet.png" and "領養成功" in sent["embed"].description
        assert not await panel.interaction_check(click(3))
        pets.db.execute("UPDATE pets SET exp = 395")
        it = click()
        await panel.play(it)
        shown = it.response.edit_message.await_args.kwargs
        assert "長大成小黃雞" in shown["embed"].description and len(shown["attachments"]) == 1
        it = click()
        await panel.play(it)
        assert "玩累" in it.response.send_message.await_args.args[0]
        it = click()
        await cog.view.callback(cog, it, NS(id=3, mention="", display_name="別人"))
        assert "沒有養寵物" in it.response.send_message.await_args.args[0]
        pets.release(1, 2, "雞")
        assert not await panel.interaction_check(click())

    asyncio.run(run())
