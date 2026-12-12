from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator

class ConsentRequest(BaseModel):
    learning_enabled: bool
    allow_connected_users: bool = False


class SpiritSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    availability_mode: Optional[Literal["offline_only", "manual", "always"]] = None
    manually_available: Optional[bool] = None


class LearnRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)



class MemorySharingUpdate(BaseModel):
    is_shareable: bool


class SpiritChatRequest(BaseModel):
    spirit_owner_id: int = Field(gt=0)
    message: str = Field(min_length=1, max_length=4000)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value):
        value = value.strip()

        if not value:
            raise ValueError("Message cannot be empty.")

        return value


