"""``captionspot.delivery.service`` 兼容别名，实现见 delivery_checklist.service。"""

from ..delivery_checklist.service import (  # noqa: F401
    build_checklist, adjudicate_row, build_checklist as deliver,
)
