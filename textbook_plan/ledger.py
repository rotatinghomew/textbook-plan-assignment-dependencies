"""追加式事件账本。

所有交接动作先经规则引擎校验，再以不可变事件追加到账本；服务的内存
状态完全可以由账本重放得到。``command_id`` 用于并发/重放去重：同一
命令编号重复提交时返回首次结果，不会重复占用建设范围。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional, TypeVar

from .models import Event

T = TypeVar("T")


@dataclass
class CommandResult:
    """命令执行回执：是否命中幂等缓存，以及业务返回值。"""

    replayed: bool
    value: Any


class EventLedger:
    def __init__(self, clock: Optional[Callable[[], str]] = None) -> None:
        self._events: list[Event] = []
        self._commands: dict[str, Any] = {}
        self._clock = clock or (lambda: datetime.now(timezone.utc).isoformat())

    # -- 写入 ---------------------------------------------------------

    def run_command(
        self,
        command_id: str,
        catalog_id: str,
        kind: str,
        payload: dict[str, Any],
        action: Callable[[], T],
    ) -> CommandResult:
        """幂等执行一条命令。

        相同 ``command_id`` 再次到达时直接返回首次结果，不再执行
        ``action``，也不追加新事件，保证交样/解除并发时资料与承诺只记一次。
        """
        if command_id in self._commands:
            return CommandResult(replayed=True, value=self._commands[command_id])

        value = action()
        seq = len(self._events) + 1
        event = Event(
            seq=seq,
            ts=self._clock(),
            command_id=command_id,
            kind=kind,
            catalog_id=catalog_id,
            payload=dict(payload),
        )
        self._events.append(event)
        self._commands[command_id] = value
        return CommandResult(replayed=False, value=value)

    # -- 读取 ---------------------------------------------------------

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(self._events)

    def history(
        self, catalog_id: Optional[str] = None, kinds: Optional[set[str]] = None
    ) -> tuple[Event, ...]:
        result = self._events
        if catalog_id is not None:
            result = [event for event in result if event.catalog_id == catalog_id]
        if kinds is not None:
            result = [event for event in result if event.kind in kinds]
        return tuple(result)

    def has_command(self, command_id: str) -> bool:
        return command_id in self._commands

    def result_of(self, command_id: str) -> Any:
        return self._commands[command_id]

    def replay(self, apply: Callable[[Event], None]) -> None:
        """按序号把账本事件重放到 ``apply`` 上（用于校验可重建性）。"""
        for event in self._events:
            apply(event)
