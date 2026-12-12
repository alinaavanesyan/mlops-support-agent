from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

IdentityId = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[\w.-]+$")]


class Principal(BaseModel):
    """Trusted identity returned by NimbusDesk after bearer-token validation."""

    model_config = ConfigDict(extra="forbid", strict=True)
    user_id: IdentityId
    tenant_id: IdentityId
    role: Literal["user", "operator"]
