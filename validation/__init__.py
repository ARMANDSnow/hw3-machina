"""独立复核机加工计划。只依赖业务输入和排程明细，不导入求解器。"""

from .audit import compare, validate

__all__ = ["compare", "validate"]
