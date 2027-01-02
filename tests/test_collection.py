import asyncio
import shutil
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from president_bot import cards as c
from president_bot import catalog as cat
from president_bot.cogs import cards as cog_cards
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import InsufficientFunds, Wallet


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


@pytest.fixture
def cards(wallet):
    return c.Cards(wallet, cat.catalog())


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
    used |= {x.image for x in [*data.monsters.values(), *data.shop.values(), *data.properties.values()]}
    assert used == {p for p in (cat.CONTENT / "images").rglob("*.*") if p.parent.name != "dnd"}  # DND 的圖片在 test_dnd.py 檢查
    total = sum(r.weight for r in data.rarities.values())
    assert sum(r.weight * r.refund for r in data.rarities.values()) / total < data.draw_price  # 分解不能賺錢


@pytest.mark.parametrize("old,new,message", [
    ('id = "rice_ball"', 'id = "bubble_tea"', "飯糰.*重複"), ('rarity = "SSR"', 'rarity = "UR"', "沒有 UR"),
    ('image = "cards/mango.png"', 'image = "../../.env"', "芒果.*images"), ('weight = 70', 'weight = "多"', "weight"),
    ("price = 100 ", "price = 0 ", "price"), ("level = 5", "level = 1", "由小到大"), ('id = "dog"', 'id = "小狗"', "英文"),
    ("[draw]", "[draw", "格式錯誤"), ('area = "森林"', 'area = "火星"', "野豬.*火星"),
    ('id = "boar"', 'id = "shark"', "野豬.*重複"), ("\ntank = false", "\ntank = 0", "true 或 false"), ("need = 0", "need = 5", "need = 0"), ('type = "summon"', 'type = "magic"', "召喚書.*type"),
    ('type = "heist_chance"\npower = 10', 'type = "heist_chance"\npower = 50', "萬能鑰匙.*不能超過 30"),
    ('train = "駕駛"', 'train = "唱歌"', "外送員.*train"), ('type = "license"\npower = 40', 'type = "license"\npower = 400', "不能超過 100"),
    ("temp = [10, 28]", "temp = [28, 10]", "兔子.*temp"), ('foods = ["乳鼠"]', 'foods = ["披薩"]', "蛇.*foods"),
    ('pets = ["hamster"]', 'pets = ["whale"]', "滾輪.*pets"), ('type = "cool"', 'type = "warm"', "冷氣.*type"), ("starve = 72", "starve = 0", "starve"),
    ('cures = ["tumor"]', 'cures = ["flu"]', "腫瘤切除.*cures"), ('cures = ["fracture"]', "cures = []", "治好骨折"), ("danger = 50", "danger = 150", "不能超過 100"),
    ("rent = 3000", "rent = -1", "台北車站.*rent"), ("mood = -20", "mood = 95", "mood"), ("price = 5000\ntext", "price = -1\ntext", "一般塔位.*price"),
    ('weak = "物理"', 'weak = "水"', "外星人.*weak"), ('skill_type = "stun"', 'skill_type = "fly"', "外星人.*skill_type"),
    ('type = "hit"', 'type = "crit"', "劍士.*第 1 個技能.*type"), ('element = "物理"\nhp', 'element = "土"\nhp', "劍士.*element"), ("power = 40\ngrowth = 5", "power = 70\ngrowth = 5", "守衛.*80%"),
    ("low = 20", "low = 999", "low 不能大於"), ("hp = 120", "hp = 0", "外星人.*hp"), ('color = "#42a5f5"', 'color = "blue"', "color"),
])
def test_mistakes_are_explained(tmp_path, old, new, message):
    texts = {name: cat.example(cat.CONTENT / name).read_text() for name in cat.FILES}
    target = next(name for name, text in texts.items() if old in text)
    for name, text in texts.items():
        (tmp_path / name).write_text(text.replace(old, new, 1) if name == target else text)
    with pytest.raises(cat.CatalogError, match=rf"(?s){target}.*{message}"):
        cat.load_catalog(tmp_path)


def test_missing_or_broken_images_still_work(tmp_path):
    for name in cat.FILES:
        shutil.copy(cat.example(cat.CONTENT / name), tmp_path / name)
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


def test_example_is_used_until_own_list_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(cat, "EXAMPLES_ONLY", False)
    path = tmp_path / "shop.toml"
    with pytest.raises(cat.CatalogError, match="找不到"):
        cat.read_file(path)
    cat.example(path).write_text("a = 1")
    assert cat.read_file(path) == {"a": 1}
    path.write_text("a = 2")
    assert cat.read_file(path) == {"a": 2}


def test_every_list_has_an_example():
    from president_bot.dnd import content
    from president_bot.stock_list import FILE
    assert {p.name for p in cat.CONTENT.glob("*.example.toml")} == {cat.example(cat.CONTENT / x).name for x in (*cat.FILES, *content.FILES, FILE)}
