"""借阅单（loan）领域命名兼容模块；实现见 :mod:`scoring_room.lending`。"""

from __future__ import annotations

from .lending import LendingDesk, LendingError, LoanDesk

LoanRoom = LoanDesk

__all__ = ["LoanDesk", "LoanRoom", "LendingDesk", "LendingError"]
