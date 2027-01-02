import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from president_bot import pets as p
from president_bot.cards import Cards
from president_bot.catalog import catalog
from president_bot.cogs import estate as cog_e
from president_bot.cogs import graves as cog_g
from president_bot.cogs import lobby as cog_l
from president_bot.cogs import pets as cog_p
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import InsufficientFunds, UserError, Wallet

HOUR = 3600
WINTER = int(datetime(2026, 1, 15, 12, tzinfo=p.TAIPEI).timestamp())
SPECIES, FOODS, GEAR = catalog().pets, catalog().foods, catalog().equipment


@pytest.fixture
def pets():
    w = Wallet(":memory:")
    w._change(1, 2, 1_000_000, "測試")
    w.db.commit()
    yield p.Pets(w, catalog())
    w.close()


def adopt(pets, species, now=WINTER, user=2):
    """回傳一個函式，取得某個時間的寵物。"""
    pet_id = pets.adopt(1, user, SPECIES[species], species, now)
    return lambda t: pets._load(t, "id = ?", pet_id)[0]


def dies_at(at, start, limit=400):
    return next(((h, at(start + h * HOUR).cause) for h in range(limit) if at(start + h * HOUR).cause), None)


def click(user=2, manage=False):
    who = NS(id=user, display_name="小明", mention=f"<@{user}>", bot=False, guild_permissions=NS(manage_guild=manage))
    it = NS(guild_id=1, user=who, response=AsyncMock(), followup=AsyncMock(), channel=NS(send=AsyncMock()))
    it.edit_original_response = AsyncMock()
    return it



@pytest.fixture(autouse=True)
def no_live_weather():
    """沒有即時天氣時用模擬的，結果固定。"""
    p.LIVE.__init__()
    yield
    p.LIVE.__init__()


# ---------- 照顧 ----------
def test_needs_drop_and_care_restores(pets):
    at, t = adopt(pets, "cat"), WINTER + 10 * HOUR
    pet = at(t)
    assert (pet.satiety, pet.mood, pet.clean, pet.health) == (30, 55, 85, 100)
    assert pets.feed(pet, FOODS["罐頭"]) == 15 and pets.play(at(t)) == 10
    assert (at(t).satiety, at(t).mood, at(t).exp) == (85, 90, 25)
    with pytest.raises(p.PetError, match="玩累"):
        pets.play(at(t + 60))
    with pytest.raises(p.PetError, match="不吃"):
        pets.feed(at(t), FOODS["昆蟲"])
    assert pets.tidy(at(t)) == 1 and at(t).clean == 100
    with pytest.raises(p.PetError, match="乾淨"):
        pets.tidy(at(t))
    hungry = at(t + 24 * HOUR)
    assert not hungry.healthy and pets.feed(hungry, FOODS["大餐"]) == 0  # 狀態太差時不會成長


def test_species_die_from_their_own_weakness(pets):
    hamster = adopt(pets, "hamster")
    assert dies_at(hamster, WINTER) == (30, "太久沒有人看牠，暴斃了")
    hours, cause = dies_at(adopt(pets, "snake"), WINTER)
    assert cause == "冷死了" and 6 < hours < 24
    assert dies_at(adopt(pets, "chicken"), WINTER)[1] == "餓死了"
    pets.wallet._change(1, 3, 100_000, "測試")
    parrot = adopt(pets, "parrot", user=3)
    pets.db.execute("UPDATE owned_pets SET satiety = 1e9 WHERE species = 'parrot'")
    assert "憂鬱" in dies_at(parrot, WINTER)[1]


def test_visiting_keeps_hamster_alive(pets):
    at = adopt(pets, "hamster")
    pets.visit(at(WINTER + 29 * HOUR))
    assert not at(WINTER + 31 * HOUR).cause
    assert at(WINTER + 59 * HOUR).cause


def test_dirty_home_and_doctor(pets):
    at = adopt(pets, "cat")
    pets.db.execute("UPDATE owned_pets SET satiety = 1e9, mood = 1e9, clean = 0")
    sick = at(WINTER + 36 * HOUR)
    assert 49 < sick.health < 51 and any("太髒" in x for x in sick.worries()) and dies_at(at, WINTER)[1] == "環境太髒，病死了"
    before, checkup = pets.wallet.balance(1, 2), catalog().treatments["checkup"]
    assert pets.treat(sick, checkup) == "success" and before - pets.wallet.balance(1, 2) == 600 and at(WINTER + 36 * HOUR).health == 100
    with pytest.raises(p.PetError, match="不需要"):
        pets.treat(at(WINTER + 36 * HOUR), checkup)


# ---------- 溫度、濕度與設備 ----------
def test_weather_is_continuous_and_plausible():
    values = [p.climate(WINTER + i * 600) for i in range(6 * 24 * 365)]
    assert all(abs(a[0] - b[0]) < 0.6 and abs(a[1] - b[1]) < 1.5 for a, b in zip(values, values[1:]))
    assert 8 < min(v[0] for v in values) < 14 and 32 < max(v[0] for v in values) < 38
    assert 50 < min(v[1] for v in values) and max(v[1] for v in values) < 100
    assert p.climate(WINTER) != p.climate(WINTER + 60) and p.climate(WINTER) == p.climate(WINTER)


def test_equipment_changes_environment(pets):
    at = adopt(pets, "snake")
    outside, damp = p.climate(WINTER)
    assert at(WINTER).environment() == (outside, damp) and at(WINTER).settling
    lamp = GEAR["heat_lamp"]
    with pytest.raises(p.PetError, match="還沒有買"):
        pets.adjust(at(WINTER), lamp, 5)
    pets.equip(at(WINTER), lamp)
    assert at(WINTER).environment()[0] == outside  # 要調整強度才有作用
    assert pets.adjust(at(WINTER), lamp, 10) == 10 and pets.adjust(at(WINTER), lamp, 50) == 18
    degree, humidity = at(WINTER).environment()
    assert degree == pytest.approx(outside + 18) and humidity == pytest.approx(damp - 18)  # 加溫會變乾
    gone = WINTER + 30 * 86_400
    assert at(WINTER).environment(gone)[0] == p.climate(gone)[0]  # 燈泡壞了
    pets.equip(at(WINTER), lamp)
    gear = at(WINTER).gear[0]
    assert gear.expires == WINTER + 60 * 86_400 and gear.power == 18  # 延長壽命，保留設定
    for item, species in (("wheel", "snake"), ("heat_lamp", "cat"), ("controller", "cat")):
        assert not GEAR[item].fits(SPECIES[species])
    with pytest.raises(p.PetError, match="用不到"):
        pets.equip(at(WINTER), GEAR["wheel"])


def test_controller_keeps_target_within_capacity(pets):
    at = adopt(pets, "snake")
    for item in ("controller", "ceramic_heater", "mister", "dehumidifier"):
        pets.equip(at(WINTER), GEAR[item])
    for h in range(0, 72, 5):
        degree, damp = at(WINTER).environment(WINTER + h * HOUR)
        assert degree == pytest.approx(28) and damp == pytest.approx(60)
    dragon = adopt(pets, "dragon")
    pets.equip(dragon(WINTER), GEAR["controller"]), pets.equip(dragon(WINTER), GEAR["heat_lamp"])
    assert dragon(WINTER).environment()[0] == pytest.approx(p.climate(WINTER)[0] + 18)  # 保溫燈不夠力


def test_terrarium_reduces_daily_swing(pets):
    at = adopt(pets, "snake")
    bare = at(WINTER).forecast()[0]
    pets.equip(at(WINTER), GEAR["terrarium"])
    boxed = at(WINTER).forecast()[0]
    assert boxed[1] - boxed[0] < (bare[1] - bare[0]) * 0.7 and not GEAR["terrarium"].fits(SPECIES["cat"])


def test_buying_gear_does_not_change_the_past(pets):
    at, t = adopt(pets, "snake"), WINTER + 9 * HOUR
    hurt = at(t).health
    pets.equip(at(t), GEAR["ceramic_heater"])
    pets.adjust(at(t), GEAR["ceramic_heater"], 12)
    assert hurt < 100 and at(t).health == hurt and at(t + HOUR).health > hurt


def test_toy_slows_boredom(pets):
    at = adopt(pets, "hamster")
    pets.equip(at(WINTER), GEAR["wheel"])
    assert at(WINTER + 10 * HOUR).mood == 55


def test_every_strict_pet_can_be_kept_alive():
    """每天看兩次、有控制器與設備時，所有寵物都能活一個月。"""
    far = WINTER + 10**9
    kit = tuple(p.Gear(GEAR[k], 0, far) for k in ("controller", "ceramic_heater", "air_conditioner", "mister", "dehumidifier"))
    for species in SPECIES.values():
        for month in (1, 7):
            t = int(datetime(2026, month, 5, 20, tzinfo=p.TAIPEI).timestamp())
            pet = p.Pet(1, 1, 1, species, "x", 0, 70, 70, 100, 100, t, t, t, 0, 0, kit, t)
            for _ in range(60):
                t += 12 * HOUR
                pet = p.simulate(pet, t)
                assert not pet.cause, (species.name, pet.cause)
                pet = replace(pet, satiety=100, mood=min(100, pet.mood + 35), clean=100, updated=t, seen=t)


# ---------- 擁有、提醒與死亡 ----------
def test_limit_release_and_need(pets):
    with pytest.raises(p.PetError, match="還沒有寵物"):
        pets.need(1, 2, WINTER)
    for name in ("a", "b", "c"):
        pets.adopt(1, 2, SPECIES["cat"], name, WINTER)
    with pytest.raises(p.PetError, match="最多養 3"):
        pets.adopt(1, 2, SPECIES["cat"], "d", WINTER)
    with pytest.raises(p.PetError, match="名字不對"):
        pets.release(1, 2, "x")
    pets.release(1, 2, "b")
    assert [x.name for x in pets.of(1, 2, WINTER)] == ["a", "c"]
    with pytest.raises(p.PetError, match="a餓死了"):
        pets.need(1, 2, WINTER + 100 * HOUR)
    with pytest.raises(InsufficientFunds):
        pets.adopt(1, 9, SPECIES["cat"], "x", WINTER)


def test_reap_warns_once_then_removes(pets):
    at = adopt(pets, "hamster")
    pets.equip(at(WINTER), GEAR["wheel"])
    assert pets.reap(WINTER + HOUR) == ([], [])
    dead, worried = pets.reap(WINTER + 24 * HOUR)
    assert not dead and "很久沒有人看" in " ".join(worried[0].worries())
    assert pets.reap(WINTER + 24 * HOUR + 300) == ([], [])
    dead, _ = pets.reap(WINTER + 31 * HOUR)
    assert dead[0].cause and pets.of(1, 2, WINTER) == [] and not pets.db.execute("SELECT * FROM pet_equipment").fetchall()


def test_new_reptile_without_gear_is_warned_and_new_problem_warns_again(pets):
    adopt(pets, "snake")
    assert "太冷" in pets.reap(WINTER + 60)[1][0].worries()[0]
    later = [pets.reap(WINTER + h * HOUR) for h in range(7, 14)]
    assert any(w and "健康只剩" in w[0].worries()[0] for _, w in later)


def test_time_stops_while_bot_is_offline(pets):
    at = adopt(pets, "hamster")
    pets.equip(at(WINTER), GEAR["wheel"])
    pets.reap(WINTER + HOUR)
    assert pets.resume(WINTER + HOUR + 600) == 0
    back = WINTER + 101 * HOUR
    assert at(back).cause and pets.resume(back) == 100 * HOUR
    pet = at(back)
    assert not pet.cause and pet.satiety == 65 and pet.gear[0].expires == WINTER + 100 * HOUR + 60 * 86_400
    assert pets.resume(back) == 0


# ---------- 拍賣 ----------
def test_auction(pets):
    wallet = pets.wallet
    wallet._change(1, 3, 99_000, "測試")
    wallet.db.commit()
    a = p.Auction(pets, 1, SPECIES["snake"], 1_000)
    assert a.minimum == 18_000 and a.until == 1_300
    with pytest.raises(p.PetError, match="太低"):
        a.bid(2, 17_999, 1_001)
    with pytest.raises(InsufficientFunds):
        a.bid(4, 18_000, 1_001)
    a.bid(3, 18_000, 1_001)
    assert a.minimum == 21_000 and wallet.balance(1, 3) == 82_000
    with pytest.raises(p.PetError, match="已經是最高"):
        a.bid(3, 30_000, 1_002)
    a.bid(2, 25_000, 1_290)
    assert wallet.balance(1, 3) == 100_000 and a.until == 1_320  # 退款並延長
    with pytest.raises(p.PetError, match="結束"):
        a.bid(3, 50_000, 1_320)
    assert a.finish(1_320) == 2 and wallet.refund_open_bets() == 0
    assert wallet.balance(1, 2) == START + 1_000_000 - 25_000 and pets.of(1, 2, 1_320)[0].species.id == "snake"
    a.refund()
    assert wallet.balance(1, 2) == START + 1_000_000 - 25_000
    assert p.Auction(pets, 1, SPECIES["cat"], 0).finish(300) is None


def test_full_owner_cannot_bid_and_interruption_refunds(pets):
    a = p.Auction(pets, 1, SPECIES["cat"], 0)
    a.bid(2, 9_000, 1)
    assert pets.wallet.refund_open_bets() == 1 and pets.wallet.balance(1, 2) == START + 1_000_000
    for name in "abc":
        pets.adopt(1, 2, SPECIES["chicken"], name, 0)
    with pytest.raises(p.PetError, match="最多養"):
        p.Auction(pets, 1, SPECIES["cat"], 0).bid(2, 9_000, 1)


def test_prices_are_in_ten_thousands():
    assert all(s.price >= 10_000 for s in SPECIES.values()) and p.wan(18_000) == "1.8 萬元" and p.wan(500) == "500 元"


# ---------- Discord ----------
@pytest.fixture
def lobby(pets):
    channel = NS(id=7, mention="<#7>", send=AsyncMock(return_value=NS(edit=AsyncMock())))
    user = NS(send=AsyncMock())
    bot = MagicMock(wallet=pets.wallet, guilds=[NS(id=1)])
    bot.get_channel.side_effect = lambda i: channel if i == 7 else None
    bot.get_user.return_value = user
    cog = cog_l.LobbyCog(bot)
    bot.get_cog.return_value = cog
    return NS(cog=cog, channel=channel, user=user, bot=bot)


def test_lobby_spawns_only_when_chatting(pets, lobby, monkeypatch):
    async def run():
        cog = lobby.cog
        await cog.step(0)
        assert cog.next == {}
        admin = cog_p.PetCog(lobby.bot)
        it = click()
        await admin.set_lobby.callback(admin, it, lobby.channel)
        assert "管理伺服器" in it.response.send_message.await_args.args[0] and cog.channel(1) is None
        await admin.set_lobby.callback(admin, click(manage=True), lobby.channel)
        await cog.step(0)
        await cog.step(50_000)
        assert not lobby.channel.send.called  # 沒有人聊天
        cog.chatted[7] = 49_900
        await cog.step(50_000)
        sent = [c.kwargs for c in lobby.channel.send.await_args_list]
        assert ["出現了" in s["embed"].title for s in sent] == [True, False] and all(s["files"] for s in sent)
        with pytest.raises(cog_l.LobbyError, match="已經有一場"):
            await cog.start_auction(1, lobby.channel)
        await cog.step(50_100)
        assert lobby.channel.send.await_count == 2
        for task in cog.auctions.values():
            task.cancel()
        await asyncio.sleep(0)

    asyncio.run(run())


def test_auction_message_flow(pets, lobby, monkeypatch):
    monkeypatch.setattr(cog_l.AuctionView, "REFRESH_SECONDS", 0)
    monkeypatch.setattr(p.Auction, "SECONDS", 1)
    monkeypatch.setattr(p.Auction, "EXTEND", 1)
    monkeypatch.setattr(cog_l, "pick_species", lambda _: SPECIES["snake"])
    pets.wallet._change(1, 3, 100_000, "測試")

    async def run():
        await lobby.cog.start_auction(1, lobby.channel)
        view = lobby.channel.send.await_args.kwargs["view"]
        text = view.embed().description
        assert "1.8 萬元" in text and "24 到 32°C" in text and "45 到 75%" in text and "乳鼠" in text and "1.8" in view.quick.label
        await view.quick.callback(click(3))
        late = click(2)
        await view.quick.callback(late)  # 畫面還沒更新，不會用更高的金額出價
        assert "太低" in late.response.send_message.await_args.args[0]
        await view.custom.callback(late)
        modal = late.response.send_modal.await_args.args[0]
        for text, expected in (("很多", "整數"), ("30,000", "成功")):
            answer = click(2)
            await modal.handler(answer, text)
            assert expected in answer.response.send_message.await_args.args[0]
        await asyncio.wait_for(lobby.cog.auctions[1], 5)
        last = lobby.channel.send.return_value.edit.await_args.kwargs
        assert "新家" in last["embed"].title and "<@2>" in last["embed"].description and last["view"] is None

    asyncio.run(run())
    assert pets.of(1, 2, WINTER)[0].species.id == "snake" and pets.wallet.balance(1, 3) == 100_000 + START
    assert pets.wallet.refund_open_bets() == 0 and lobby.cog.auctions == {}


def test_card_drop_first_come(pets, lobby):
    async def run():
        await lobby.cog.drop_card(1, lobby.channel)
        view = lobby.channel.send.await_args.kwargs["view"]
        first, second = click(2), click(3)
        await view.claim.callback(first)
        await view.claim.callback(second)
        assert "撿到了" in first.response.edit_message.await_args.kwargs["embed"].description
        assert "慢了一步" in second.response.send_message.await_args.args[0]
        cards = Cards(pets.wallet, catalog())
        assert cards.owned(1, 2) == {view.card.id: 1} and cards.owned(1, 3) == {}
        await lobby.cog.drop_card(1, lobby.channel)
        await lobby.channel.send.await_args.kwargs["view"].on_timeout()
        assert "風吹走" in lobby.channel.send.return_value.edit.await_args.kwargs["embed"].description

    asyncio.run(run())


def test_death_and_warning_messages(pets, lobby):
    async def run():
        adopt(pets, "hamster")
        lobby.cog.settings.set(1, cog_l.SETTING, "7")
        await lobby.cog.check_pets(WINTER + 24 * HOUR)
        assert "有危險" in lobby.user.send.await_args.args[0] and not lobby.channel.send.called
        lobby.user.send.side_effect = discord.HTTPException(NS(status=403, reason="x"), "x")  # 關閉私訊
        await lobby.cog.check_pets(WINTER + 31 * HOUR)
        assert "暴斃" in lobby.channel.send.await_args.args[0]

    asyncio.run(run())


def test_pet_panel(pets, lobby, monkeypatch):
    clock = [WINTER]
    monkeypatch.setattr(cog_p, "time", NS(time=lambda: clock[0]))

    async def run():
        cog = cog_p.PetCog(lobby.bot)
        it = click()
        await cog.adopt.callback(cog, it, "snake", "小蛇")
        sent = it.response.send_message.await_args.kwargs
        panel, text = sent["view"], sent["embed"].description
        assert sent["files"][0].filename == "pet1.png" and "領養成功" in text and "濕度" in text and "適應期" in text and "室外" in text
        assert not await panel.interaction_check(click(3)) and await panel.interaction_check(click())
        await panel.make_page("gear")(click())
        await panel.buy_gear(click(), "heat_lamp")
        for _ in range(2):
            await panel.make_adjust(5)(click())
        assert "保溫燈 +10°C" in panel.embed().description and "調整為 +10°C" in panel.note
        await panel.buy_gear(click(), "controller")
        assert "保溫燈 自動" in panel.embed().description and len(panel.children) == 2  # 自動時不用調整
        await panel.make_page("care")(click())
        await cog.adopt.callback(cog, click(), "cat", "貓")
        panel.build()
        other = pets.of(1, 2, WINTER)[1]
        await panel.switch(click(), str(other.id))
        assert "貓咪" in panel.embed().title
        clock[0] += 5 * HOUR
        await panel.play(click()), await panel.tidy(click())
        friend = click(3)
        await cog.view.callback(cog, friend, NS(id=2, mention="", display_name="小明", bot=False))
        assert [f.filename for f in friend.response.send_message.await_args.kwargs["files"]] == ["pet1.png", "pet2.png"]
        pets.release(1, 2, "貓")
        assert not await panel.interaction_check(click())
        await cog.cog_unload()

    asyncio.run(run())


def test_open_panel_updates_itself_without_visiting(pets, monkeypatch):
    clock = [WINTER]
    monkeypatch.setattr(cog_p, "time", NS(time=lambda: clock[0]))
    monkeypatch.setattr(cog_p.PetPanel, "UPDATE_SECONDS", 0.005)

    async def run():
        at, it = adopt(pets, "hamster"), click()
        panel = cog_p.PetPanel(pets, it)
        task = asyncio.create_task(panel.live())
        clock[0] += 10 * HOUR
        await asyncio.sleep(0.03)
        assert "20" in it.edit_original_response.await_args.kwargs["embed"].description and at(WINTER).seen == WINTER
        clock[0] += 25 * HOUR  # 面板開著也會死
        await asyncio.wait_for(task, 1)

    asyncio.run(run())


# ---------- 房地產 ----------
HOMES = catalog().properties


def test_bundled_homes_cover_north_and_south():
    for region in ("北部", "南部"):
        assert {"車站", "公園"} <= {h.place for h in HOMES.values() if h.region == region}
    assert all(h.rent * 30 < h.price for h in HOMES.values() if h.price)
    assert {h.name for h in HOMES.values() if not h.price} == {"台北車站", "大安森林公園", "高雄車站", "中央公園"}


def test_living_in_public_places_is_free(pets):
    pets.rent_home(1, 9, HOMES["live_daan_park"], WINTER)
    with pytest.raises(UserError, match="不能買"):
        pets.buy_home(1, 2, HOMES["live_daan_park"], WINTER)
    assert pets.collect_rent(WINTER + 30 * 86_400) == [] and pets.wallet.balance(1, 9) == START
    assert pets.estate.home(1, 9).name == "大安森林公園" and pets.leave_home(1, 9, HOMES["live_daan_park"], WINTER) == 0


def test_home_changes_climate_and_survival(pets):
    noon = p.climate(WINTER)[0]
    assert p.climate(WINTER, HOMES["kenting"])[0] > noon + 5 and p.climate(WINTER, HOMES["yangming"])[0] < noon
    at = adopt(pets, "turtle")
    outside = dies_at(at, WINTER)
    pets.buy_home(1, 2, HOMES["kenting"], WINTER)
    assert at(WINTER).home == HOMES["kenting"] and at(WINTER).environment() == p.climate(WINTER, HOMES["kenting"])
    assert "冷死" in outside[1] and dies_at(at, WINTER)[0] > outside[0]
    assert at(WINTER).boredom == pytest.approx(0.65)


def test_moving_keeps_the_past_and_is_not_a_visit(pets):
    at, t = adopt(pets, "snake"), WINTER + 9 * HOUR
    before = at(t)
    pets.rent_home(1, 2, HOMES["kenting"], t)
    after = at(t)
    assert after.health == before.health < 100 and after.seen == WINTER and after.satiety == before.satiety


def test_buy_rent_move_sell(pets):
    wallet, home = pets.wallet, lambda: pets.estate.home(1, 2)
    wallet._change(1, 2, 1_000_000, "測試")
    start, station, park = wallet.balance(1, 2), HOMES["kaohsiung_station"], HOMES["weiwuying"]
    pets.rent_home(1, 2, station, WINTER)
    assert home() == station and wallet.balance(1, 2) == start - station.rent
    with pytest.raises(UserError, match="一次只能租"):
        pets.rent_home(1, 2, park, WINTER)
    pets.buy_home(1, 2, station, WINTER), pets.buy_home(1, 2, park, WINTER)
    with pytest.raises(UserError, match="已經擁有"):
        pets.buy_home(1, 2, park, WINTER)
    assert home() == park and not pets.estate.need(1, 2, station).rented
    pets.move(1, 2, station, WINTER)
    assert home() == station and pets.leave_home(1, 2, station, WINTER) == station.price * 80 // 100
    assert home() == park and pets.leave_home(1, 2, park, WINTER) and home() is None
    assert wallet.balance(1, 2) == start - station.rent - (station.price + park.price) // 5
    with pytest.raises(UserError, match="你沒有"):
        pets.move(1, 2, park, WINTER)


def test_home_size_limits_pets(pets):
    pets.buy_home(1, 2, HOMES["taichung_station"], WINTER)
    for name in "abcd":
        pets.adopt(1, 2, SPECIES["chicken"], name, WINTER)
    with pytest.raises(p.PetError, match="台中車站電梯大樓最多養 4"):
        pets.adopt(1, 2, SPECIES["chicken"], "e", WINTER)


def test_rent_is_charged_warned_and_evicted(pets):
    place = HOMES["tainan_station"]
    pets.wallet._change(1, 3, 1_500, "測試")
    pets.rent_home(1, 3, place, WINTER)  # 剩 1,300
    day = 86_400
    assert pets.collect_rent(WINTER + day - 1) == []
    assert pets.collect_rent(WINTER + day) == [] and pets.wallet.balance(1, 3) == 100
    assert "餘額不足" in pets.collect_rent(WINTER + 2 * day - HOUR)[0][2] and pets.collect_rent(WINTER + 2 * day - 60) == []
    assert "退租" in pets.collect_rent(WINTER + 2 * day)[0][2] and pets.estate.home(1, 3) is None
    assert pets.wallet.balance(1, 3) == 100


def test_rent_pauses_while_offline(pets):
    pets.rent_home(1, 2, HOMES["tainan_station"], WINTER)
    pets.reap(WINTER)
    pets.resume(WINTER + 100 * HOUR)
    assert pets.estate.holdings(1, 2)["tainan_station"].paid_until == WINTER + 124 * HOUR


def test_estate_panel(pets, monkeypatch):
    monkeypatch.setattr(cog_e, "time", NS(time=lambda: WINTER))

    async def run():
        adopt(pets, "turtle"), adopt(pets, "rabbit")
        panel = cog_e.EstatePanel(pets, click())
        assert "沒有房子" in panel.embed().description and "台北車站" in panel.embed().description
        panel.children[0]._values = ["南部"]
        await panel.children[0].callback(click())
        assert "墾丁" in panel.embed().description and "台北車站" not in panel.embed().description
        panel.children[1]._values = ["kenting"]
        await panel.children[1].callback(click())
        text = panel.embed().description
        assert "rabbit ✅" in text and "turtle ✅" in text and len(panel.files()) == 1
        assert "⚠️ 會太冷" in cog_e.suitability(pets.of(1, 2, WINTER)[0], HOMES["yangming"])
        assert [b.label for b in panel.children[2:]] == ["買（60 萬元）", "租（4,500 元／天）"]
        await panel.children[3].callback(click())
        assert "租下" in panel.note and [b.label for b in panel.children[2:]] == ["買（60 萬元）", "退租", "私人頻道"]
        await panel.children[2].callback(click())
        assert [b.label for b in panel.children[2:]] == ["賣掉（48 萬元）", "私人頻道"]
        await panel.children[2].callback(click())
        assert pets.estate.holdings(1, 2) == {}
        panel.children[1]._values = ["live_central_park"]
        await panel.children[1].callback(click())
        assert "免費入住" in panel.embed().description and [b.label for b in panel.children[2:]] == ["住進去（免費）"]
        await panel.children[2].callback(click())
        assert "免費借住" in panel.embed().description and [b.label for b in panel.children[2:]] == ["搬離"]

    asyncio.run(run())


# ---------- 獸醫 ----------
CARE, ILLS = catalog().treatments, catalog().illnesses


def sicken(pets, at, illness, now=WINTER, health=100.0):
    with pets.db:
        pets._write_medical(at(now).id, ILLS[illness], now, 0)
        pets.db.execute("UPDATE owned_pets SET health = ?, satiety = 1e9, mood = 1e9, clean = 1e9", (health,))


def rolls(monkeypatch, *values):
    it = iter(values)
    monkeypatch.setattr(p, "rng", NS(randrange=lambda _: next(it)))


def test_untreated_illness_kills(pets):
    at = adopt(pets, "cat")
    sicken(pets, at, "blockage")
    assert dies_at(at, WINTER) == (24, "死於腸阻塞") and not at(WINTER).healthy and "腸阻塞" in at(WINTER).worries()[0]


def test_odds_depend_on_health(pets):
    at = adopt(pets, "cat")
    strong, weak = at(WINTER), replace(at(WINTER), health=40.0)
    assert strong.odds(CARE["tumor_surgery"]) == (65, 50) and weak.odds(CARE["tumor_surgery"]) == (55, 70)
    assert weak.odds(CARE["checkup"]) == (100, 0) and weak.odds(CARE["medicine"]) == (70, 0)
    assert strong.fee(CARE["tumor_surgery"]) == 6_000


def test_surgery_results(pets, monkeypatch):
    at, surgery = adopt(pets, "cat"), CARE["tumor_surgery"]
    with pytest.raises(p.PetError, match="不需要"):
        pets.treat(at(WINTER), surgery)
    sicken(pets, at, "tumor")
    assert {x.id for x in pets.treatments(at(WINTER))} == {"vaccine", "tumor_surgery"}
    rolls(monkeypatch, 65, 50, 64, 99, 0)
    assert pets.treat(at(WINTER), surgery) == "fail" and at(WINTER).health == 85 and at(WINTER).illness
    assert pets.treat(at(WINTER), surgery) == "success" and at(WINTER).illness is None
    sicken(pets, at, "tumor")
    before = pets.wallet.balance(1, 2)
    assert pets.treat(at(WINTER), surgery) == "death" and pets.of(1, 2, WINTER) == [] and before - pets.wallet.balance(1, 2) == 6_000
    assert "腫瘤切除手術失敗" in pets.graves.list(1)[0].cause


def test_infection_rate_and_vaccine(pets, monkeypatch):
    at = adopt(pets, "cat")
    later = WINTER + 7 * HOUR
    pets.infect(WINTER + HOUR, 1e9)
    assert at(later).illness is None  # 適應期不會生病
    assert at(later).sick_rate == 1.5 and replace(at(later), clean=0.0).sick_rate == 4.5
    pets.treat(at(later), CARE["vaccine"])
    assert at(later).sick_rate == pytest.approx(0.45)
    pets.infect(later, 1e9)
    assert at(later).illness and at(later).illness.id != "bad_shed" and at(later).vaccine > later
    assert "生病" in cog_p.pet_embed("x", at(later)).description


# ---------- 靈骨塔 ----------
def test_columbarium(pets):
    adopt(pets, "hamster")
    pets.reap(WINTER + 31 * HOUR)
    graves, niche = pets.graves, catalog().niches["garden"]
    grave = graves.list(1)[0]
    assert (grave.user, grave.name, grave.niche, grave.incense) == (2, "hamster", None, 0) and "暴斃" in grave.cause
    assert graves.list(1, 3) == [] and graves.list(9) == []
    for action in (lambda: graves.place(1, 3, grave.id, niche), lambda: graves.write(1, 3, grave.id, "x")):
        with pytest.raises(UserError, match="只有飼主"):
            action()
    before = pets.wallet.balance(1, 2)
    graves.place(1, 2, grave.id, niche), graves.write(1, 2, grave.id, " 謝謝  你 ")
    graves.burn(1, 2, grave.id, WINTER), graves.burn(1, 3, grave.id, WINTER), graves.burn(1, 3, grave.id, WINTER + 86_400)
    with pytest.raises(UserError, match="上過香"):
        graves.burn(1, 3, grave.id, WINTER)
    grave = graves.get(1, grave.id)
    assert grave.niche == niche and grave.words == "謝謝 你" and grave.incense == 3 and before - pets.wallet.balance(1, 2) == 20_000


def test_vet_and_columbarium_panels(pets, lobby, monkeypatch):
    clock = NS(time=lambda: WINTER)
    monkeypatch.setattr(cog_p, "time", clock), monkeypatch.setattr(cog_g, "time", clock)

    async def run():
        cog = cog_p.PetCog(lobby.bot)
        empty = click()
        await cog.columbarium.callback(cog, empty)
        assert "沒有寵物長眠" in empty.response.send_message.await_args.kwargs["embed"].description
        adopt(pets, "dog")
        at, it = adopt(pets, "cat"), click()
        sicken(pets, at, "tumor")
        pets.db.execute("DELETE FROM pet_medical WHERE pet_id != ?", (at(WINTER).id,))
        await cog.vet.callback(cog, it)
        panel = it.response.send_message.await_args.kwargs["view"]
        assert "cat" in panel.embed().title and "失敗時死亡率 50%" in panel.children[0].options[1].description  # 先看生病的
        await panel.consider(click(), "tumor_surgery")
        assert "65%" in panel.note and "18%" in panel.note and "確定腫瘤切除手術" in panel.children[1].label
        rolls(monkeypatch, 99, 0)
        last = click()
        await panel.treat(last)
        shown = last.response.edit_message.await_args.kwargs
        assert "手術失敗" in shown["embed"].title and shown["view"] is None and panel.is_finished()
        visit = click(3)
        await cog.columbarium.callback(cog, visit)
        tower = visit.response.send_message.await_args.kwargs["view"]
        tower.children[0]._values = [tower.children[0].options[0].value]
        await tower.children[0].callback(click(3))
        await tower.burn(click(3))
        assert "香火 **1**" in tower.embed().description and len(tower.files()) == 1
        await tower.ask_words(ask := click(2))
        modal = ask.response.send_modal.await_args.args[0]
        await modal.handler(click(2), "好好睡")
        tower.children[1]._values = ["palace"]
        denied = click(3)
        await tower.children[1].callback(denied)
        assert "好好睡" in tower.embed().description and "只有飼主" in denied.response.send_message.await_args.args[0]
        await cog.cog_unload()

    asyncio.run(run())
