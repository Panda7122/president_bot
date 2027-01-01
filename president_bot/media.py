"""用 yt-dlp 搜尋與下載歌曲。"""

import asyncio
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import yt_dlp

from .music_queue import Track

MAX_DURATION = 60 * 60
# 只允許這些網站，避免成員用任意網址讓機器人連到內部網路
ALLOWED_HOSTS = ("youtube.com", "youtu.be", "soundcloud.com")
OPTIONS = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "socket_timeout": 15,
}
# 先用不需要 JavaScript 的方式（約 1 秒），失敗才用 Node.js 解析（約 8 秒）
JS_RUNTIMES = ({"deno": {}}, {"deno": {}, "node": {}})


class MediaError(Exception):
    """可以直接顯示給使用者的錯誤。"""


def to_query(text: str) -> str:
    text = text.strip()
    if "://" not in text:
        return f"ytsearch1:{text}"
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not any(
        host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_HOSTS
    ):
        raise MediaError("只支援 YouTube 與 SoundCloud 的網址，或直接輸入歌名搜尋。")
    return text


def _fetch(query: str, download: bool, **options) -> dict | None:
    for attempt, runtimes in enumerate(JS_RUNTIMES, 1):
        try:
            with yt_dlp.YoutubeDL({**OPTIONS, **options, "js_runtimes": runtimes}) as ydl:
                return ydl.extract_info(query, download=download)
        except yt_dlp.utils.DownloadError as error:
            if attempt == len(JS_RUNTIMES):
                raise MediaError("無法取得這首歌，可能不存在、有地區限制或需要登入。") from error


def _extract(query: str) -> dict:
    info = _fetch(query, download=False)
    if info and "entries" in info:
        info = next((entry for entry in info["entries"] if entry), None)
    if not info:
        raise MediaError("找不到符合的歌曲。")
    return info


async def search(text: str, requester_id: int) -> Track:
    info = await asyncio.to_thread(_extract, to_query(text))
    duration = int(info.get("duration") or 0)
    if info.get("is_live") or not duration:
        raise MediaError("不支援直播。")
    if duration > MAX_DURATION:
        raise MediaError(f"歌曲不能超過 {MAX_DURATION // 60} 分鐘。")
    return Track(info.get("title") or "未知歌曲", info["webpage_url"], duration, requester_id)


def playlist_url(text: str) -> str | None:
    """text 是播放清單時回傳清單網址。YouTube 自動產生的合輯（RD 開頭）沒有盡頭，只當成單曲。"""
    text = text.strip()
    if "://" not in text:
        return None
    parts = urlsplit(to_query(text))
    if parts.hostname.lower().endswith("soundcloud.com"):
        return text if "/sets/" in parts.path else None
    code = parse_qs(parts.query).get("list", [""])[0]
    return f"https://www.youtube.com/playlist?list={quote(code)}" if code and not code.startswith("RD") else None


def _playlist(url: str, requester_id: int, limit: int) -> tuple[str, list[Track], int]:
    # YouTube 的清單本身就有歌名與長度；SoundCloud 沒有，必須逐首查詢
    flat = "in_playlist" if "youtube.com" in url else False
    info = _fetch(url, download=False, noplaylist=False, extract_flat=flat, playlistend=limit, ignoreerrors=not flat)
    entries = list((info or {}).get("entries") or [])
    tracks = []
    for entry in entries:
        entry = entry or {}
        duration = int(entry.get("duration") or 0)
        link = entry.get("webpage_url") or entry.get("url")
        # 私人或已刪除的影片、直播都沒有長度
        if link and 0 < duration <= MAX_DURATION:
            tracks.append(Track(entry.get("title") or "未知歌曲", link, duration, requester_id))
    if not tracks:
        raise MediaError(f"這個播放清單沒有可以播放的歌曲。可能是私人清單，或每首都超過 {MAX_DURATION // 60} 分鐘。")
    return info.get("title") or "播放清單", tracks, len(entries) - len(tracks)


async def playlist(url: str, requester_id: int, limit: int) -> tuple[str, list[Track], int]:
    """回傳 (清單名稱, 歌曲, 略過的數量)，最多讀取前 limit 首。"""
    return await asyncio.to_thread(_playlist, url, requester_id, limit)


def _download(url: str, folder: str) -> Path:
    _fetch(url, download=True, outtmpl=f"{folder}/audio.%(ext)s", noprogress=True, max_filesize=200_000_000)
    path = next(Path(folder).glob("audio.*"), None)
    if path is None:
        raise MediaError("無法下載這首歌。")
    return path


@asynccontextmanager
async def audio_file(track: Track):
    """下載到暫存資料夾，離開時自動刪除。YouTube 會拒絕 ffmpeg 直接讀取串流。"""
    with tempfile.TemporaryDirectory(prefix="president-bot-") as folder:
        yield await asyncio.to_thread(_download, track.url, folder)
