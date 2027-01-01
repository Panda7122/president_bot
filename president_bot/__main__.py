import logging

import discord

from .bot import PresidentBot
from .config import load_config


def main() -> None:
    config = load_config()
    try:
        PresidentBot(config).run(config.token, log_level=logging.INFO, root_logger=True)
    except discord.PrivilegedIntentsRequired:
        raise SystemExit(
            "股票功能需要讀取訊息內容。請到 Discord 開發者後台的 Bot 頁面開啟 Message Content Intent，"
            "或把 .env 的 STOCKS_ENABLED 清空。"
        ) from None


if __name__ == "__main__":
    main()
