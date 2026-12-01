"""``captionspot.delivery.contracts`` 兼容别名，实现见 delivery_checklist.contracts。"""

from ..delivery_checklist.contracts import *  # noqa: F401,F403
from ..delivery_checklist.contracts import (  # noqa: F401
    RETAIN, WAIT, REMOVE, LABELS, release_terms,
    changed_release_fields, changed_other_fields, basis_text,
)
