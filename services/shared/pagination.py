from __future__ import annotations

import math
from pydantic import BaseModel, Field


class PageMeta(BaseModel):
    page: int = Field(..., ge=0)
    size: int = Field(..., ge=1, le=100)
    totalElements: int = Field(..., ge=0)
    totalPages: int = Field(..., ge=0)


def build_page_meta(page: int, size: int, total_elements: int) -> PageMeta:
    total_pages = math.ceil(total_elements / size) if total_elements > 0 else 0
    return PageMeta(
        page=page,
        size=size,
        totalElements=total_elements,
        totalPages=total_pages,
    )
