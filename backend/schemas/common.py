# backend/schemas/common.py

from pydantic import BaseModel
from typing import Optional, Any


class BaseSchema(BaseModel):
    class Config:
        from_attributes = True


# 👇 Ye add karo (ya agar pehle se kisi aur naam se hai to usse rename karo)
class MessageResponse(BaseSchema):
    message: str
    success: bool = True
    data: Optional[Any] = None
