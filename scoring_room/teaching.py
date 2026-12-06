"""教案生产端（teaching / lesson-plan production）命名兼容模块。

风险档从已完成评分批次建立的实现位于 :mod:`scoring_room.lending`。
"""

from __future__ import annotations

from .lending import LendingDesk, LessonPlanDesk

TeachingDesk = LessonPlanDesk
LessonPlanRoom = LessonPlanDesk

__all__ = ["TeachingDesk", "LessonPlanDesk", "LessonPlanRoom", "LendingDesk"]
