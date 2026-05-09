"""Registry-based assistant dispatch wrappers."""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from src.runtime_intent_normalization import normalize_runtime_play_intent

from ._compat import api_public
from .pending import handle_pending_action
from .runtime_actions import (
    apply_adjust_volume_intent,
    apply_play_media_intent,
    apply_play_task_intent,
    apply_query_task_intent,
    apply_replace_media_intent,
    apply_stop_task_intent,
    apply_task_pause_intent,
    apply_task_resume_intent,
)
from .schedule_actions import (
    apply_cancel_schedule_intent,
    apply_create_scheme_intent,
    apply_create_scheme_intent_for_assistant,
    apply_delete_schedule_intent,
    apply_disable_schedule_intent,
    apply_enable_schedule_intent,
    apply_move_schedule_intent,
    apply_replace_media_in_task_intent,
    apply_shift_schedule_earlier_intent,
    apply_shift_schedule_later_intent,
    apply_swap_schedule_intent,
)
from .terminal_actions import (
    apply_add_terminal_to_task_intent,
    apply_add_terminal_to_zone_intent,
    apply_check_terminal_intent,
    apply_create_zone_intent,
    apply_delete_zone_intent,
    apply_disable_terminal_intent,
    apply_enable_terminal_intent,
    apply_query_terminal_intent,
    apply_remove_terminal_from_task_intent,
    apply_remove_terminal_from_zone_intent,
    apply_sync_terminal_time_intent,
)

ActionResult = Tuple[str, Dict[str, Any], List[dict]]
ActionHandler = Callable[[str, dict], ActionResult]
Phase1ActionHandler = Callable[[str, str, dict], Optional[ActionResult]]

PHASE1_INTENT_DISPATCH: Dict[str, ActionHandler] = {
    "move_schedule": apply_move_schedule_intent,
    "swap_schedule": apply_swap_schedule_intent,
    "cancel_schedule": apply_cancel_schedule_intent,
    "create_schedule": apply_create_scheme_intent,
    "create_scheme": apply_create_scheme_intent,
    "broadcast_emergency": apply_play_task_intent,
    "play_task": apply_play_task_intent,
    "stop_task": apply_stop_task_intent,
    "task_pause": apply_task_pause_intent,
    "pause_task": apply_task_pause_intent,
    "task_resume": apply_task_resume_intent,
    "resume_task": apply_task_resume_intent,
    "play_media": apply_play_media_intent,
    "replace_media": apply_replace_media_intent,
    "enable_schedule": apply_enable_schedule_intent,
    "disable_schedule": apply_disable_schedule_intent,
    "shift_schedule_later": apply_shift_schedule_later_intent,
    "shift_schedule_earlier": apply_shift_schedule_earlier_intent,
    "delete_schedule": apply_delete_schedule_intent,
    "replace_media_in_task": apply_replace_media_in_task_intent,
    "query_terminal": apply_query_terminal_intent,
    "enable_terminal": apply_enable_terminal_intent,
    "disable_terminal": apply_disable_terminal_intent,
    "sync_terminal_time": apply_sync_terminal_time_intent,
    "check_terminal": apply_check_terminal_intent,
    "create_zone": apply_create_zone_intent,
    "delete_zone": apply_delete_zone_intent,
    "add_terminal_to_zone": apply_add_terminal_to_zone_intent,
    "remove_terminal_from_zone": apply_remove_terminal_from_zone_intent,
    "add_terminal_to_task": apply_add_terminal_to_task_intent,
    "remove_terminal_from_task": apply_remove_terminal_from_task_intent,
    "query_task": apply_query_task_intent,
    "adjust_volume": apply_adjust_volume_intent,
}

ASSISTANT_PHASE1_INTENT_DISPATCH: Dict[str, ActionHandler] = dict(PHASE1_INTENT_DISPATCH)
ASSISTANT_PHASE1_INTENT_DISPATCH["create_schedule"] = apply_create_scheme_intent_for_assistant
ASSISTANT_PHASE1_INTENT_DISPATCH["create_scheme"] = apply_create_scheme_intent_for_assistant

ACTION_DISPATCH = PHASE1_INTENT_DISPATCH


def _normalize_runtime_play_intent(result: dict) -> Tuple[str, dict]:
    module = api_public()
    intent = module._normalize_intent_label(result.get("intent", ""))
    slots = result.get("slots") or {}
    if not isinstance(slots, dict):
        slots = {}
    normalized_intent, normalized_slots = normalize_runtime_play_intent(intent, slots)
    if normalized_intent != intent:
        module.LOGGER.debug(
            "runtime play intent corrected from %s to %s (has_media_signal=%s)",
            intent,
            normalized_intent,
            normalized_intent == "play_media",
        )
    return normalized_intent, normalized_slots


def apply_phase1_intent(intent: str, text: str, slots: dict) -> Optional[ActionResult]:
    handler = PHASE1_INTENT_DISPATCH.get(intent)
    if handler is None:
        return None
    return handler(text, slots)


def apply_phase1_intent_for_assistant(intent: str, text: str, slots: dict) -> Optional[ActionResult]:
    handler = ASSISTANT_PHASE1_INTENT_DISPATCH.get(intent)
    if handler is None:
        return None
    return handler(text, slots)


def _apply_action_with_phase1(text: str, result: dict, phase1_runner: Phase1ActionHandler) -> Optional[ActionResult]:
    module = api_public()
    pending_reply = handle_pending_action(text)
    if pending_reply:
        return pending_reply

    intent, slots = _normalize_runtime_play_intent(result)
    result["intent"] = intent
    result["slots"] = slots

    if intent in module.PHASE1_INTENTS:
        return phase1_runner(intent, text, slots)

    legacy_intents = {
        "set_task",
        "task_cancel",
        "task_migrate",
        "add_scope",
        "play_now",
        "terminal_pause",
        "terminal_resume",
        "volume_adjust",
    }
    if intent in legacy_intents:
        return (
            f"Intent `{intent}` is deprecated and has been removed. Use the new intent set.",
            {"missing_slots": []},
            [],
        )

    if result.get("status") != "success":
        return None

    return None


def apply_action(text: str, result: dict) -> Optional[ActionResult]:
    return _apply_action_with_phase1(text, result, apply_phase1_intent)


def apply_action_for_assistant(text: str, result: dict) -> Optional[ActionResult]:
    return _apply_action_with_phase1(text, result, apply_phase1_intent_for_assistant)


__all__ = [
    "ACTION_DISPATCH",
    "ASSISTANT_PHASE1_INTENT_DISPATCH",
    "ActionHandler",
    "ActionResult",
    "PHASE1_INTENT_DISPATCH",
    "Phase1ActionHandler",
    "apply_action",
    "apply_action_for_assistant",
    "apply_phase1_intent",
    "apply_phase1_intent_for_assistant",
]
