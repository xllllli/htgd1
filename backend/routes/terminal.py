"""Terminal-facing routes delegated to injectable handlers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import APIRouter, Body


@dataclass(frozen=True)
class TerminalHandlers:
    get_terminalinfo: Callable[[bool], object]
    get_terminal_zones: Callable[[bool], object]
    get_terminals_by_zone: Callable[[str], object]
    get_all_terminal_data: Callable[[bool], object]
    move_terminal_zone: Callable[[dict], object]
    set_volume: Callable[[dict], object]


def create_router(handlers: TerminalHandlers) -> APIRouter:
    router = APIRouter()

    @router.get("/terminal/terminalinfo")
    def get_terminalinfo(force: bool = False):
        return handlers.get_terminalinfo(force)

    @router.get("/terminal/terzone")
    def get_terminal_zones(force: bool = False):
        return handlers.get_terminal_zones(force)

    @router.get("/terminal/zoneterminal/{zone_id}")
    @router.get("/terminal/terzoneterminal/{zone_id}")
    def get_terminals_by_zone(zone_id: str):
        return handlers.get_terminals_by_zone(zone_id)

    @router.get("/terminal/alldata")
    def get_all_terminal_data(force: bool = False):
        return handlers.get_all_terminal_data(force)

    @router.post("/terminal/move")
    def move_terminal_zone(payload: dict = Body(...)):
        return handlers.move_terminal_zone(payload)

    @router.post("/setvolume")
    def set_volume(payload: dict = Body(...)):
        return handlers.set_volume(payload)

    return router
