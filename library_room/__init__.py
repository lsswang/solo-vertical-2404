"""教案审批台 / 分馆借阅端独立包入口。

与 ``scoring_room.lending`` 共用同一套实现与离线台账；提供
``python -m library_room ...`` 命令行和 ``LibraryRoom`` 门面名称。
"""

from __future__ import annotations

from scoring_room.lending import (
    ApprovalDesk,
    BorrowingDesk,
    LendingDesk,
    LendingError,
    LessonPlanDesk,
    LibraryDesk,
    LibraryRoom,
    LoanDesk,
)

__version__ = "1.0.0"

__all__ = [
    "LibraryRoom",
    "LibraryDesk",
    "LoanDesk",
    "ApprovalDesk",
    "LessonPlanDesk",
    "BorrowingDesk",
    "LendingDesk",
    "LendingError",
]
