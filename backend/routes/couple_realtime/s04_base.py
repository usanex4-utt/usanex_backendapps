from __future__ import annotations
from ...services.access_control import (
    can_chat,
)


# =========================================================
# SANITY CHECK
# =========================================================

assert callable(can_chat), "access_control.can_chat must be imported"
