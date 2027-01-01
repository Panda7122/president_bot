"""情緒分析模型。只在啟用股票功能時載入。"""

import logging
import threading

log = logging.getLogger(__name__)
DEFAULT_MODEL = "lxyuan/distilbert-base-multilingual-cased-sentiments-student"
CONFIDENCE = 0.6  # 信心低於此值一律視為無意義
KINDS = ("positive", "negative", "neutral")


def to_kind(label: str, score: float) -> str:
    label = label.lower()
    if score < CONFIDENCE:
        return "neutral"
    return "positive" if label.startswith("pos") else "negative" if label.startswith("neg") else "neutral"


class SentimentModel:
    def __init__(self, name: str = DEFAULT_MODEL):
        self.name = name
        self._pipeline = None
        self._lock = threading.Lock()

    def load(self) -> None:
        from transformers import pipeline

        self._pipeline = pipeline("text-classification", model=self.name, device=-1, truncation=True, max_length=128)
        labels = {str(label).lower()[:3] for label in self._pipeline.model.config.id2label.values()}
        if not {"pos", "neg"} <= labels:
            raise ValueError(f"模型 {self.name} 的標籤必須包含 positive 與 negative")
        log.info("情緒分析模型已載入：%s", self.name)

    def count(self, texts: list[str]) -> dict[str, int]:
        """統計三類訊息的數量。在背景執行緒執行。"""
        counts = dict.fromkeys(KINDS, 0)
        if texts:
            with self._lock:
                if self._pipeline is None:
                    self.load()
                for result in self._pipeline([t[:300] for t in texts], batch_size=16):
                    counts[to_kind(result["label"], result["score"])] += 1
        return counts
