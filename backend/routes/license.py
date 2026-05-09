"""License activation routes delegated to injectable handlers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import APIRouter

from backend.models import LicenseActivateRequest, LicenseStatusResponse


@dataclass(frozen=True)
class LicenseHandlers:
    get_status: Callable[[], object]
    activate: Callable[[LicenseActivateRequest], object]


def create_router(handlers: LicenseHandlers) -> APIRouter:
    router = APIRouter()

    @router.get("/license/status", response_model=LicenseStatusResponse)
    def get_status():
        return handlers.get_status()

    @router.post("/license/activate", response_model=LicenseStatusResponse)
    def activate(payload: LicenseActivateRequest):
        return handlers.activate(payload)

    return router
