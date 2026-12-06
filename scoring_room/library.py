"""分馆借阅/教案审批门面的兼容导入模块。

实现位于 :mod:`scoring_room.lending`；本模块以 ``library`` 命名再导出同一套
API，便于按“图书馆借阅台”的命名习惯直接导入。
"""

from __future__ import annotations

from .lending import (
    APPLICATION_SCHEMA,
    BRANCH_SCHEMA,
    BORROWER_SCHEMA,
    COURSE_SCHEMA,
    DEFAULT_TIER_LADDER,
    EVENT_SCHEMA,
    LENDING_SCHEMA,
    LOAN_SCHEMA,
    MATERIAL_SCHEMA,
    PROFILE_SCHEMA,
    RECEIPT_SCHEMA,
    RESERVATION_SCHEMA,
    SCOPE_SCHEMA,
    ApprovalDesk,
    BorrowingDesk,
    LendingDesk,
    LendingError,
    LessonPlanDesk,
    LibraryDesk,
    LibraryRoom,
    LoanDesk,
    normalize_application_request,
    normalize_ladder,
    parse_date,
    tier_for_loss,
)

__all__ = [
    "LendingDesk",
    "LibraryRoom",
    "LibraryDesk",
    "LoanDesk",
    "ApprovalDesk",
    "LessonPlanDesk",
    "BorrowingDesk",
    "LendingError",
    "DEFAULT_TIER_LADDER",
    "normalize_ladder",
    "tier_for_loss",
    "normalize_application_request",
    "parse_date",
    "LENDING_SCHEMA",
    "BRANCH_SCHEMA",
    "BORROWER_SCHEMA",
    "COURSE_SCHEMA",
    "MATERIAL_SCHEMA",
    "PROFILE_SCHEMA",
    "APPLICATION_SCHEMA",
    "LOAN_SCHEMA",
    "RECEIPT_SCHEMA",
    "RESERVATION_SCHEMA",
    "EVENT_SCHEMA",
    "SCOPE_SCHEMA",
]
