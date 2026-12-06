"""教案审批台门面的 ``desk`` 命名兼容模块；实现见 :mod:`scoring_room.lending`。"""

from __future__ import annotations

from .lending import (
    ApprovalDesk,
    BorrowingDesk,
    LendingDesk,
    LendingError,
    LessonPlanDesk,
    LibraryDesk,
    LibraryRoom,
    LendingRoom,
    LoanDesk,
    LendingDesk as Desk,
)

__all__ = [
    "Desk",
    "LendingDesk",
    "LendingRoom",
    "LibraryRoom",
    "LibraryDesk",
    "LoanDesk",
    "ApprovalDesk",
    "LessonPlanDesk",
    "BorrowingDesk",
    "LendingError",
]
