"""借阅端独立包名入口（与 :mod:`scoring_room.lending` 同一实现）。"""

from __future__ import annotations

from scoring_room.lending import (
    ApprovalDesk,
    BorrowingDesk,
    LendingDesk,
    LendingError,
    LendingRoom,
    LessonPlanDesk,
    LibraryDesk,
    LibraryRoom,
    LoanDesk,
)

__version__ = "1.0.0"

__all__ = [
    "LendingRoom",
    "LibraryRoom",
    "LibraryDesk",
    "LoanDesk",
    "ApprovalDesk",
    "LessonPlanDesk",
    "BorrowingDesk",
    "LendingDesk",
    "LendingError",
]
