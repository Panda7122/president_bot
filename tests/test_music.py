import asyncio
import shutil
import struct
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from president_bot import media
from president_bot.audio import SeekableAudio
from president_bot.cogs import music
from president_bot.music_queue import Bid, MusicQueue, Track
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import Wallet


def track(title, *amounts):
    return Track(title, "https://youtu.be/x", 200, 1, [Bid(1, a, 0) for a in amounts])


def titles(tracks):
    return "".join(t.title for t in tracks)


def test_order_and_free_song_after_three_paid():
    q = MusicQueue()
    for t in (track("x"), track("a", 10), track("b", 50), track("y"), track("c", 20), track("d", 5), track("e", 1)):
        q.add(t)
    assert titles(q.order()) == "bcaxdey"
    assert titles(q.pop() for _ in range(7)) == "bcaxdey"
    assert q.pop() is None


def test_streak_continues_when_no_free_song():
    q = MusicQueue()
    for i in range(5):
        q.add(track(str(i), 100 - i))
    assert titles(q.pop() for _ in range(4)) == "0123"
    q.add(track("f"))
    assert titles(q.order()) == "f4"


def test_same_total_first_to_reach_wins():
    q = MusicQueue()
    a, b = track("a", 50), track("b", 30)
    q.add(a), q.add(b)
    q.raise_bid(b, Bid(2, 20, 0))
    assert titles(q.order()) == "ab"
    q.raise_bid(b, Bid(3, 1, 0))
    assert titles(q.order()) == "ba"


@pytest.mark.parametrize("url", [
    "http://localhost/a", "https://youtube.com.evil.com/x", "file:///etc/passwd", "https://192.168.1.1/",
    "https://evil.com/?youtube.com", "https://youtube.com@evil.com/",
])
def test_other_sites_rejected(url):
    with pytest.raises(media.MediaError):
        media.to_query(url)


def test_allowed_queries():
    assert media.to_query("告白氣球") == "ytsearch1:告白氣球"
    assert media.to_query("https://www.youtube.com/watch?v=1").startswith("https")


class FakeAudio(discord.AudioSource):
    def __init__(self, path, duration):
        self.duration, self.position, self.heard = duration, 50.0, 0

    def seek(self, offset):
        self.position += offset
        return self.position

    def read(self):
        return b""


class FakeVoice:
    """模擬語音連線。play 後由測試決定何時結束。"""

    def __init__(self):
        self.guild = SimpleNamespace(id=1)
        self.channel = SimpleNamespace(members=[SimpleNamespace(bot=False, id=1)])
        self.connected, self.after = True, None
        self.disconnect = AsyncMock(side_effect=self._off)

    async def _off(self, **_):
        self.connected = False

    def is_connected(self):
        return self.connected

    def play(self, source, after):
        self.after, self.paused = after, False

    def is_paused(self):
        return self.paused

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self):
        self.after(None)


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    assert w.refund_open_bets() == 0
    w.close()


def make_player(wallet, monkeypatch):
    monkeypatch.setattr(music, "SeekableAudio", FakeAudio)
    monkeypatch.setattr(music.media, "_download", lambda url, folder: "audio.webm")
    cog = music.Music(MagicMock(wallet=wallet))
    player = music.Player(cog, FakeVoice(), AsyncMock())
    cog.players[1] = player
    return player


def paid(wallet, title, amount, user=1):
    t = track(title)
    t.bids.append(Bid(user, amount, wallet.place_bet(1, user, amount, music.GAME)))
    return t


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.005)


def test_played_song_is_charged_and_leftovers_refunded(wallet, monkeypatch):
    async def run():
        player = make_player(wallet, monkeypatch)
        player.queue.add(paid(wallet, "a", 300))
        player.queue.add(paid(wallet, "b", 100, user=2))
        task = asyncio.create_task(player.run())
        await until(lambda: player.voice.after)
        player.skipped = True  # 視同正常播出
        player.voice.after(None)
        await until(lambda: player.current and player.current.title == "b")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not player.cog.players and not player.voice.connected

    asyncio.run(run())
    assert wallet.balance(1, 1) == START - 300
    assert wallet.balance(1, 2) == START


@pytest.mark.parametrize("extract_fails", [True, False])
def test_failed_song_is_refunded(wallet, monkeypatch, extract_fails):
    async def run():
        player = make_player(wallet, monkeypatch)
        monkeypatch.setattr(music, "IDLE_SECONDS", 0.05)
        if extract_fails:
            monkeypatch.setattr(music.media, "_download", MagicMock(side_effect=media.MediaError("x")))
        player.queue.add(paid(wallet, "a", 300))
        task = asyncio.create_task(player.run())
        if not extract_fails:
            await until(lambda: player.voice.after)
            player.voice.after(None)  # ffmpeg 立刻結束
        await asyncio.wait_for(task, 3)
        assert any("費用已退還" in c.args[0] for c in player.channel.send.await_args_list)

    asyncio.run(run())
    assert wallet.balance(1, 1) == START


def test_fetch_falls_back_to_slower_method(monkeypatch):
    used = []

    class FakeDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def extract_info(self, query, download):
            used.append("node" in self.options["js_runtimes"])
            if not used[-1]:
                raise media.yt_dlp.utils.DownloadError("x")
            return {"title": query}

    monkeypatch.setattr(media.yt_dlp, "YoutubeDL", FakeDL)
    assert media._fetch("a", False) == {"title": "a"} and used == [False, True]


def test_shuffle_keeps_paid_order():
    q = MusicQueue()
    for i in range(20):
        q.add(track(f"f{i}"))
    q.add(track("低", 10)), q.add(track("高", 20))
    before = [t.title for t in q.order()]
    assert q.shuffle() == 20
    after = [t.title for t in q.order()]
    assert after[:2] == ["高", "低"] and after != before and sorted(after) == sorted(before)


def press(user, channel, manager=False):
    member = SimpleNamespace(
        id=user, mention=f"<@{user}>", voice=SimpleNamespace(channel=channel), guild_permissions=SimpleNamespace(manage_channels=manager)
    )
    return SimpleNamespace(user=member, response=AsyncMock())


def test_control_panel(wallet, monkeypatch):
    async def run():
        player = make_player(wallet, monkeypatch)
        player.voice.channel.members += [SimpleNamespace(bot=False, id=i) for i in (2, 3)]
        player.queue.add(paid(wallet, "a", 300))
        task = asyncio.create_task(player.run())
        await until(lambda: player.panel)
        panel, channel = player.panel, player.voice.channel

        away = press(2, None)
        assert not await panel.interaction_check(away)
        assert await panel.interaction_check(press(2, channel))
        await panel.forward(press(1, channel))
        assert player.source.position == 60
        await panel.back(press(9, channel, manager=True))
        assert player.source.position == 50
        other = press(2, channel)
        await panel.forward(other)  # 付費歌曲不能被別人快轉掉
        assert player.source.position == 50 and "付費歌曲" in other.response.send_message.await_args.args[0]
        for _ in range(15):
            await panel.louder(press(2, channel))
        assert player.volume == 200 and player.output.volume == 2
        await panel.quieter(press(2, channel))
        assert player.output.volume == pytest.approx(1.9)
        await panel.toggle(press(2, channel))
        assert player.voice.paused and "已暫停" in player.embed().title
        await panel.toggle(press(2, channel))
        await panel.shuffle(press(2, channel)), await panel.queue(press(2, channel))
        await panel.skip(press(2, channel))
        assert "1/2" in player.note and not player.skipped
        await panel.skip(press(3, channel))
        assert player.skipped
        await until(lambda: player.panel is None)
        stale = press(1, channel)
        assert not await panel.interaction_check(stale)
        assert player.volume == 190  # 下一首沿用音量
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="需要 ffmpeg")
def test_real_seek_and_volume(tmp_path):
    """第 0–10 秒無聲、10–20 秒有聲，確認快轉後讀到的是正確位置。"""
    path = tmp_path / "a.wav"
    tone = "aevalsrc='if(gt(t,10),0.5*sin(2*PI*440*t),0)':d=20:s=48000"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", tone, "-ac", "2", str(path)], check=True)
    source = SeekableAudio(str(path), 20)
    loud = lambda data: max(abs(v[0]) for v in struct.iter_unpack("<h", data))
    try:
        assert loud(source.read()) == 0
        assert source.seek(12) == pytest.approx(12.02)
        half = discord.PCMVolumeTransformer(source, 0.5)
        full, quiet = loud(source.read()), loud(half.read())
        assert full > 10_000 and quiet == pytest.approx(full / 2, rel=0.05)
        assert source.seek(-10) < 3 and loud(source.read()) == 0
        assert source.seek(-99) == 0 and source.seek(999) == 19
        n = 0
        while source.read():
            n += 1
        assert 45 <= n <= 51 and source.position == pytest.approx(20, abs=0.1)
    finally:
        source.cleanup()


@pytest.mark.parametrize("text,expected", [
    ("https://www.youtube.com/playlist?list=PLabc", "https://www.youtube.com/playlist?list=PLabc"),
    ("https://youtu.be/x?list=PLabc&si=1", "https://www.youtube.com/playlist?list=PLabc"),
    ("https://www.youtube.com/watch?v=x&list=RDx", None), ("https://www.youtube.com/watch?v=x", None), ("告白氣球", None),
    ("https://soundcloud.com/a/sets/b", "https://soundcloud.com/a/sets/b"), ("https://soundcloud.com/a/b", None),
])
def test_playlist_url(text, expected):
    assert media.playlist_url(text) == expected


def test_playlist_url_rejects_other_sites():
    with pytest.raises(media.MediaError):
        media.playlist_url("http://localhost/?list=PLabc")


def test_playlist_skips_unplayable(monkeypatch):
    entries = [
        {"title": "a", "url": "u1", "duration": 60.0}, {"title": "[Private video]", "url": "u2", "duration": None}, None,
        {"title": "太長", "url": "u3", "duration": 9999},
    ]
    monkeypatch.setattr(media, "_fetch", lambda *a, **k: {"title": "清單", "entries": entries})
    title, tracks, skipped = media._playlist("https://www.youtube.com/playlist?list=x", 7, 50)
    assert title == "清單" and [(t.title, t.url, t.duration, t.requester_id) for t in tracks] == [("a", "u1", 60, 7)] and skipped == 3
    monkeypatch.setattr(media, "_fetch", lambda *a, **k: None)
    with pytest.raises(media.MediaError):
        media._playlist("https://soundcloud.com/a/sets/b", 7, 50)


def test_playlist_command_fills_queue(wallet, monkeypatch):
    async def run():
        cog = music.Music(SimpleNamespace(wallet=wallet))
        channel = object()
        player = SimpleNamespace(voice=SimpleNamespace(channel=channel), queue=MusicQueue(), added=asyncio.Event())
        cog.players[1] = player
        songs = [track(f"s{i}") for i in range(music.MAX_QUEUE)]
        monkeypatch.setattr(media, "playlist", AsyncMock(return_value=("清單", songs, 0)))
        player.queue.add(track("先到"))
        it = press(1, channel)
        it.guild_id, it.followup = 1, AsyncMock()
        url = "https://www.youtube.com/playlist?list=PLabc"
        await cog.request.callback(cog, it, url, 5)
        assert "不能出價" in it.followup.send.await_args.args[0] and len(player.queue.waiting) == 1
        await cog.request.callback(cog, it, url, 0)
        order = [t.title for t in player.queue.order()]
        assert len(order) == music.MAX_QUEUE and order[:3] == ["先到", "s0", "s1"] and player.added.is_set()
        assert "沒有加入" in it.followup.send.await_args.args[0]

    asyncio.run(run())
