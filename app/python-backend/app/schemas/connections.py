
from typing import Literal

from pydantic import BaseModel, Field


class ApplicationRegistrationRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    description: str = Field(default="", max_length=500)

    connection_types: list[
        Literal["rest", "mcp"]
    ] = Field(min_length=1)

    permissions: list[
        Literal[
            "catalog:read",
            "audit:read",
            "proposals:read",
            "proposals:write",
            "tasks:read",
            "tasks:confirm",
            "images:write",
        ]
    ] = Field(min_length=1)


class ApplicationRegistrationResponse(BaseModel):
    application_id: str
    name: str
    description: str
    connection_types: list[str]
    permissions: list[str]
    api_key: str
    status: str


class ApplicationStatusRequest(BaseModel):
    status: Literal["active", "inactive"]

