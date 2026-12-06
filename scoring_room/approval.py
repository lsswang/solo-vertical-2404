"""教案审批（approval）命名兼容模块；实现见 :mod:`scoring_room.lending`。"""

from __future__ import annotations

from .lending import ApprovalDesk, LendingDesk, LendingError

ApprovalRoom = ApprovalDesk

__all__ = ["ApprovalDesk", "ApprovalRoom", "LendingDesk", "LendingError"]
