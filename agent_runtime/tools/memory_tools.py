"""Memory editing tools wired to a bot's workspace and Zone C delta queue."""

from __future__ import annotations

from typing import Any


class MemoryTools:
    def __init__(self, workspace: Any, store: Any | None = None) -> None:
        self.workspace = workspace
        self.store = store

    def _record_delta(self, delta: str) -> None:
        if self.store is not None:
            self.store.add_zone_c_delta(delta)

    async def read_memory(self) -> dict[str, Any]:
        return {
            "ok": True,
            "memory": self.workspace.read_memory_md(),
            "user": self.workspace.read_user_md(),
        }

    async def append_memory(self, entry: str) -> dict[str, Any]:
        delta = self.workspace.append_memory(entry)
        self._record_delta(delta)
        return {"ok": True, "delta": delta}

    async def update_memory_section(
        self, section: str, content: str
    ) -> dict[str, Any]:
        delta = self.workspace.update_memory_section(section, content)
        self._record_delta(delta)
        return {"ok": True, "delta": delta}

    async def update_user_profile(self, content: str) -> dict[str, Any]:
        delta = self.workspace.update_user_profile(content)
        self._record_delta(delta)
        return {"ok": True, "delta": delta}


__all__ = ["MemoryTools"]
