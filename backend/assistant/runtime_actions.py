"""Runtime-domain assistant actions."""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from ._compat import api_public

ActionResult = Tuple[str, Dict[str, Any], List[dict]]


def _module():
    return api_public()


def apply_play_task_intent(text: str, slots: dict) -> ActionResult:
    module = _module()
    return module._apply_runtime_task_state_change(
        "play_task",
        text,
        slots,
        state_value=1,
        action_name="play_task",
        action_text="执行",
        check_terminal_status=True,
    )


def apply_stop_task_intent(text: str, slots: dict) -> ActionResult:
    module = _module()
    return module._apply_runtime_task_state_change(
        "stop_task",
        text,
        slots,
        state_value=0,
        action_name="stop_task",
        action_text="停止",
    )


def apply_task_pause_intent(text: str, slots: dict) -> ActionResult:
    module = _module()
    return module._apply_runtime_task_state_change(
        "task_pause",
        text,
        slots,
        state_value=2,
        action_name="task_pause",
        action_text="暂停",
    )


def apply_task_resume_intent(text: str, slots: dict) -> ActionResult:
    module = _module()
    return module._apply_runtime_task_state_change(
        "task_resume",
        text,
        slots,
        state_value=3,
        action_name="task_resume",
        action_text="恢复",
    )


def apply_play_media_intent(text: str, slots: dict) -> ActionResult:
    return _module()._apply_play_media_intent(text, slots)


def apply_replace_media_intent(text: str, slots: dict) -> ActionResult:
    return _module()._apply_replace_media_intent(text, slots)


def apply_query_task_intent(text: str, slots: dict) -> ActionResult:
    return _module()._apply_query_task_intent(text, slots)


def apply_adjust_volume_intent(text: str, slots: dict) -> ActionResult:
    return _module()._apply_adjust_volume_intent(text, slots)


__all__ = [
    "apply_adjust_volume_intent",
    "apply_play_media_intent",
    "apply_play_task_intent",
    "apply_query_task_intent",
    "apply_replace_media_intent",
    "apply_stop_task_intent",
    "apply_task_pause_intent",
    "apply_task_resume_intent",
]
