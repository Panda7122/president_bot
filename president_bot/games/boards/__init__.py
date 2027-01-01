"""兩人棋類。每種棋實作同一組介面，由 cogs/boards.py 負責對局流程。"""

from .banqi import Banqi
from .base import BoardGame
from .go import Go
from .western import WesternChess
from .xiangqi import Xiangqi

__all__ = ["Banqi", "BoardGame", "Go", "WesternChess", "Xiangqi"]
