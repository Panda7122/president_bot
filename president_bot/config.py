import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .sentiment import DEFAULT_MODEL


@dataclass(frozen=True)
class Config:
    token: str
    guild_id: int | None
    database_path: Path
    stocks_enabled: bool = False
    sentiment_model: str = DEFAULT_MODEL


def load_config() -> Config:
    load_dotenv()
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("缺少 DISCORD_TOKEN，請複製 .env.example 為 .env 並填入 Token。")
    guild = os.getenv("GUILD_ID", "").strip()
    if guild and not guild.isdigit():
        raise SystemExit("GUILD_ID 必須是數字。")
    path = os.getenv("DATABASE_PATH", "").strip() or "data/bot.db"
    stocks = os.getenv("STOCKS_ENABLED", "").strip().lower() in ("1", "true", "yes")
    model = os.getenv("SENTIMENT_MODEL", "").strip() or DEFAULT_MODEL
    return Config(token, int(guild) if guild else None, Path(path), stocks, model)
