"""Pydantic v2 schemas for meal category listing."""

import uuid

from pydantic import BaseModel, ConfigDict


class MealCategoryResponse(BaseModel):
    """Public representation of an active meal category."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    description: str | None
