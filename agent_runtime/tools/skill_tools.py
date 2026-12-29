"""Skill governance tools delegating to :class:`SkillManager` with audit logs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class SkillTools:
    def __init__(self, skill_manager: Any, store: Any | None = None) -> None:
        self.skill_manager = skill_manager
        self.store = store

    def _audit(self, operation: str, args: dict[str, Any], result: Any) -> None:
        if self.store is None:
            return
        detail: dict[str, Any] = {"operation": operation}
        for key in ("slug", "action", "supersede_slug", "user_requested"):
            if key in args:
                detail[key] = args.get(key)
        if isinstance(result, Mapping):
            for key in ("status", "version", "reason", "code"):
                if key in result:
                    detail[key] = result.get(key)
        self.store.record_audit("skill_op", detail=detail)

    async def list_skills(self) -> dict[str, Any]:
        skills = self.skill_manager.list_skills()
        result = {"ok": True, "skills": skills}
        self._audit("list_skills", {}, result)
        return result

    async def read_skill(self, slug: str) -> dict[str, Any]:
        content = self.skill_manager.read_skill(slug)
        if content is None:
            result = {
                "ok": False,
                "error": "skill_not_found",
                "slug": slug,
                "message": "技能不存在或未激活",
            }
        else:
            result = {"ok": True, "slug": slug, "content": content}
        self._audit("read_skill", {"slug": slug}, result)
        return result

    async def upsert_skill(
        self,
        action: str,
        slug: str,
        title: str,
        summary: str,
        tags: list[str] | None,
        triggers: list[str] | None,
        non_triggers: list[str] | None = None,
        body: str = "",
        user_requested: bool = False,
        supersede_slug: str | None = None,
    ) -> dict[str, Any]:
        args = {
            "action": action,
            "slug": slug,
            "supersede_slug": supersede_slug,
            "user_requested": user_requested,
        }
        result = self.skill_manager.upsert_skill(
            action=action,
            slug=slug,
            title=title,
            summary=summary,
            tags=tags,
            triggers=triggers,
            non_triggers=non_triggers,
            body=body,
            user_requested=user_requested,
            supersede_slug=supersede_slug,
        )
        self._audit("upsert_skill", args, result)
        return result

    async def archive_skill(
        self, slug: str, reason: str = ""
    ) -> dict[str, Any]:
        result = self.skill_manager.archive_skill(slug, reason)
        self._audit("archive_skill", {"slug": slug}, result)
        return result

    async def audit_skills(self) -> dict[str, Any]:
        report = self.skill_manager.audit_skills()
        result = {"ok": True, "report": report, **report}
        result["ok"] = True
        self._audit("audit_skills", {}, {"status": "ok"})
        return result


__all__ = ["SkillTools"]
