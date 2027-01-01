"""可以快轉、倒退與調整音量的音訊來源。"""

import threading

import discord

FRAME_SECONDS = 0.02  # discord.py 每次讀取 20 毫秒


class SeekableAudio(discord.AudioSource):
    """播放本機檔案。read() 由播放執行緒呼叫，seek() 由其他執行緒呼叫，以鎖避免互相干擾。"""

    def __init__(self, path: str, duration: int):
        self.path, self.duration = path, duration
        self.heard = 0  # 實際送出的封包數，用來判斷是否真的有播出
        self._lock = threading.Lock()
        self._start, self._frames = 0.0, 0
        self._inner = self._open(0)

    def _open(self, seconds: float) -> discord.AudioSource:
        return discord.FFmpegPCMAudio(self.path, before_options=f"-ss {seconds:.2f}", options="-vn")

    @property
    def position(self) -> float:
        return min(self._start + self._frames * FRAME_SECONDS, float(self.duration))

    def read(self) -> bytes:
        with self._lock:
            data = self._inner.read()
            if data:
                self._frames += 1
                self.heard += 1
            return data

    def seek(self, offset: float) -> float:
        """從目前位置移動 offset 秒，回傳新的位置。會啟動新的 ffmpeg，應在背景執行緒呼叫。"""
        with self._lock:
            target = max(0.0, min(self.position + offset, self.duration - 1.0))
            old, self._inner = self._inner, self._open(target)
            self._start, self._frames = target, 0
        old.cleanup()
        return target

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        with self._lock:
            self._inner.cleanup()
