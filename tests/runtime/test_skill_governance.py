from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.config import SkillsPolicyConfig
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import (
    SkillManager,
    SkillSchema,
    jaccard_similarity,
    tokenize_for_similarity,
)


def _setup(
    tmp_path: Path,
    policy: SkillsPolicyConfig | None = None,
) -> tuple[BotWorkspace, SessionStore, SkillManager]:
    workspace = BotWorkspace(
        tmp_path / "bots" / "xiaohe",
        persona_template="tech_friend",
        display_name="小禾",
    )
    store = SessionStore(workspace.root)
    store.create_epoch("FROZEN", "", 0)
    manager = SkillManager(
        workspace,
        policy=policy or SkillsPolicyConfig(max_active_skills=30),
        store=store,
    )
    return workspace, store, manager


def _proposal(
    slug: str,
    *,
    title: str | None = None,
    summary: str | None = None,
    tags: list[str] | None = None,
    triggers: list[str] | None = None,
    non_triggers: list[str] | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    return {
        "action": "create",
        "slug": slug,
        "title": title or f"{slug} 的固定流程",
        "summary": summary
        or "排查异步测试事件循环冲突并隔离 SQLite 测试库的固定步骤说明",
        "tags": tags if tags is not None else ["python", "pytest", "asyncio"],
        "triggers": triggers if triggers is not None else ["运行异步测试报错", "编写集成测试"],
        "non_triggers": non_triggers if non_triggers is not None else ["单次普通问答"],
        "body": body or "第一步检查事件循环，第二步隔离数据库，第三步稳定复现并修复。",
        "user_requested": True,
    }


def _next_turn(store: SessionStore, manager: SkillManager | None = None) -> int:
    if manager is not None:
        return manager.begin_turn()
    return store.increment_turns()


def test_schema_and_path_validation(tmp_path: Path) -> None:
    workspace, store, manager = _setup(tmp_path)

    # Invalid slug / path traversal / schema violations are all rejected cleanly.
    bad_cases: list[dict[str, Any]] = [
        _proposal("../escape"),
        _proposal("a/b"),
        _proposal("UPPER-slug"),
        _proposal("ab"),
        _proposal("valid-slug", summary="太短"),
        _proposal("valid-slug", summary="很长" * 50),
        _proposal("valid-slug", tags=[]),
        _proposal("valid-slug", tags=["a", "b", "c", "d", "e", "f"]),
        _proposal("valid-slug", triggers=[]),
        _proposal("valid-slug", body="超长正文" * 1200),
        _proposal("valid-slug", body="x" * 4001),
    ]
    for proposal in bad_cases:
        result = manager.upsert_skill(**proposal)
        assert result["status"] not in {"created", "updated"}, proposal
        assert not (workspace.skills_dir / ".." / "escape").exists()

    assert manager.list_skills() == []
    # Nothing outside skills/ should have been created.
    assert not (workspace.root / "escape").exists()

    # Direct Schema checks.
    with pytest.raises(ValidationError):
        SkillSchema(
            slug="Bad Slug",
            title="t",
            summary="这是一个长度合格但是 slug 非法的技能摘要",
            tags=["a"],
            triggers=["x"],
            non_triggers=[],
            body="b",
            version=1,
            status="active",
        )
    with pytest.raises(ValidationError):
        SkillSchema(
            slug="valid-slug",
            title="t",
            summary="这是一个长度合格但是触发条件为空的技能摘要",
            tags=["a"],
            triggers=[],
            non_triggers=[],
            body="b",
            version=1,
            status="active",
        )
    with pytest.raises(ValidationError):
        SkillSchema(
            slug="valid-slug",
            title="t",
            summary="这是一个长度合格但是正文超长的技能摘要",
            tags=["a"],
            triggers=["x"],
            non_triggers=[],
            body="b" * 4001,
            version=1,
            status="active",
        )

    # Tokenization uses English words + Chinese 2-grams and Jaccard distance.
    tokens = tokenize_for_similarity("Python 异步测试 pytest")
    assert "python" in tokens
    assert "pytest" in tokens
    assert "异步" in tokens
    assert "步测" in tokens
    assert jaccard_similarity("Python pytest 异步测试", "python pytest 异步测试") == 1.0
    assert 0.0 <= jaccard_similarity("python pytest", "喝咖啡看电影") < 0.1
    store.close()


def test_skill_governance_anti_sprawl_and_dedup(tmp_path: Path) -> None:
    workspace, store, manager = _setup(
        tmp_path,
        SkillsPolicyConfig(
            max_active_skills=3,
            auto_create_cooldown_turns=20,
            auto_create_cooldown_hours=24,
            similarity_block_threshold=0.45,
        ),
    )

    # 1) Create a valid user-requested skill in turn 1.
    _next_turn(store, manager)
    first = manager.upsert_skill(
        action="create",
        slug="pytest-async-isolation",
        title="Pytest 异步测试隔离流程",
        summary="排查 pytest-asyncio 事件循环冲突并隔离 SQLite 测试库的固定步骤",
        tags=["python", "pytest", "asyncio"],
        triggers=["运行异步测试报 event loop closed", "编写 FastAPI 集成测试"],
        non_triggers=["单次普通问答"],
        body="检查事件循环 fixture，给每个用例隔离临时 SQLite 文件，最后复现并回归。",
        user_requested=True,
    )
    assert first["status"] == "created"
    assert first["version"] == 1
    assert first["slug"] == "pytest-async-isolation"
    skill_file = (
        workspace.skills_dir / "pytest-async-isolation" / "SKILL.md"
    )
    assert skill_file.exists()
    skill_text = skill_file.read_text(encoding="utf-8")
    assert "slug: pytest-async-isolation" in skill_text
    assert "Pytest 异步测试隔离流程" in skill_text
    assert "检查事件循环 fixture" in skill_text
    assert manager.list_skills()[0]["slug"] == "pytest-async-isolation"
    assert manager.list_skills()[0]["useCount"] == 0
    assert "pytest-async-isolation" in manager.render_zone_a_index()
    assert "SQLite" in manager.render_zone_a_index()
    assert len(store.get_zone_c_deltas()) == 1

    # 2) A highly similar new skill in the next turn is blocked and returns the
    # full conflicting skill content (not just its slug).
    _next_turn(store, manager)
    conflict = manager.upsert_skill(
        action="create",
        slug="pytest-asyncio-event-loop",
        title="Pytest 异步事件循环排查",
        summary="排查 pytest-asyncio 事件循环冲突并隔离 SQLite 测试库的固定步骤",
        tags=["python", "pytest", "asyncio"],
        triggers=["运行异步测试报 event loop closed", "编写 FastAPI 集成测试"],
        non_triggers=["单次普通问答"],
        body="另一套做法。",
        user_requested=True,
    )
    assert conflict["status"] == "conflict_detected"
    assert conflict["similarSkills"]
    conflicting = conflict["similarSkills"][0]
    assert conflicting["slug"] == "pytest-async-isolation"
    assert "检查事件循环 fixture" in conflicting["content"]
    assert conflicting["body"]
    assert conflicting["similarity"] >= 0.45
    assert not (workspace.skills_dir / "pytest-asyncio-event-loop").exists()
    # Rejected write does not consume the per-turn write quota.
    assert manager.list_skills()[0]["version"] == 1

    # 3) Same turn: use action="update" to merge into the existing skill.
    updated = manager.upsert_skill(
        action="update",
        slug="pytest-async-isolation",
        title="Pytest 异步测试隔离流程",
        summary="排查 pytest-asyncio 事件循环冲突并隔离 SQLite 测试库的固定步骤",
        tags=["python", "pytest", "asyncio"],
        triggers=["运行异步测试报 event loop closed", "编写 FastAPI 集成测试"],
        non_triggers=["单次普通问答"],
        body="更新版：先检查 fixture 作用域，再隔离 SQLite，并补充 event loop 回归。",
        user_requested=True,
    )
    assert updated["status"] == "updated"
    assert updated["version"] == 2
    skill_meta = manager.list_skills()[0]
    assert skill_meta["version"] == 2
    assert skill_meta["useCount"] == 0
    # New turn needed for the next write (single-turn write rate limit).
    blocked_same_turn = manager.upsert_skill(
        action="update",
        slug="pytest-async-isolation",
        title="Pytest 异步测试隔离流程",
        summary="排查 pytest-asyncio 事件循环冲突并隔离 SQLite 测试库的固定步骤",
        tags=["python", "pytest", "asyncio"],
        triggers=["运行异步测试报 event loop closed"],
        non_triggers=[],
        body="同轮第二次写应被限流。",
        user_requested=True,
    )
    assert blocked_same_turn["status"] == "rejected"

    # 4) supersede_slug archives the old version into _archive/<slug>-v<ver>/.
    _next_turn(store, manager)
    superseding = manager.upsert_skill(
        action="create",
        slug="pytest-async-isolation-v2",
        title="Pytest 异步测试隔离流程（新版）",
        summary="排查 pytest-asyncio 事件循环冲突并隔离 SQLite 测试库的固定步骤",
        tags=["python", "pytest", "asyncio"],
        triggers=["运行异步测试报 event loop closed", "编写 FastAPI 集成测试"],
        non_triggers=["单次普通问答"],
        body="全新版本：合并旧版并补齐异步清理顺序。",
        user_requested=True,
        supersede_slug="pytest-async-isolation",
    )
    assert superseding["status"] == "created"
    archive_dir = workspace.skills_dir / "_archive" / "pytest-async-isolation-v2"
    assert archive_dir.is_dir()
    assert (archive_dir / "SKILL.md").exists()
    assert not (workspace.skills_dir / "pytest-async-isolation").exists()
    registry = json.loads(
        (workspace.skills_dir / "registry.json").read_text(encoding="utf-8")
    )
    assert registry["schemaVersion"] == 1
    old_meta = registry["skills"]["pytest-async-isolation"]
    assert old_meta["status"] == "archived"
    assert old_meta["supersededBy"] == "pytest-async-isolation-v2"
    assert registry["skills"]["pytest-async-isolation-v2"]["status"] == "active"
    active_slugs = [s["slug"] for s in manager.list_skills()]
    assert active_slugs == ["pytest-async-isolation-v2"]

    # 5) Autonomous create cooldown: the first autonomous create is allowed,
    # then the next one is rejected; user_requested=True is exempt.
    _next_turn(store, manager)
    first_auto = manager.upsert_skill(
        action="create",
        slug="coffee-brewing-log",
        title="手冲咖啡记录",
        summary="记录不同咖啡豆产区烘焙度与冲煮风味的固定手冲笔记法",
        tags=["coffee", "notes"],
        triggers=["聊到手冲咖啡豆"],
        non_triggers=["速溶咖啡"],
        body="记录产区、烘焙日期和风味。",
        user_requested=False,
    )
    assert first_auto["status"] == "created"
    assert first_auto["version"] == 1

    _next_turn(store, manager)
    autonomous_blocked = manager.upsert_skill(
        action="create",
        slug="evening-walk-route",
        title="晚间散步路线记录",
        summary="记录适合晚间散步的安静路线与沿途灯光和便利店位置",
        tags=["walking", "city"],
        triggers=["晚上去哪散步"],
        non_triggers=["跑步训练"],
        body="记录起点、路程和沿途灯光。",
        user_requested=False,
    )
    assert autonomous_blocked["status"] == "rejected"
    assert "cooldown" in json.dumps(autonomous_blocked, ensure_ascii=False).lower()

    user_requested_allowed = manager.upsert_skill(
        action="create",
        slug="movie-night-list",
        title="周末电影清单",
        summary="整理周末电影片单并记录每个人想看的一部电影的协作方法",
        tags=["movie", "weekend"],
        triggers=["周末看什么电影"],
        non_triggers=["影评写作"],
        body="每人提一部，投票选出三部，记下观影时间。",
        user_requested=True,
    )
    assert user_requested_allowed["status"] == "created"
    assert user_requested_allowed["version"] == 1
    assert len(manager.list_skills()) == 3

    # 6) Active skill cap: max_active_skills=3 is now full -> next create must
    # be rejected by the cap.
    _next_turn(store, manager)

    _next_turn(store, manager)
    cap_blocked = manager.upsert_skill(
        action="create",
        slug="photo-framing-tips",
        title="拍照构图小抄",
        summary="日常拍照构图与光线取舍的三步快速检查清单和练习方法",
        tags=["photo", "tips"],
        triggers=["怎么拍照更好看"],
        non_triggers=["相机选购"],
        body="先找光，再找线，最后做减法。",
        user_requested=True,
    )
    assert cap_blocked["status"] == "rejected"
    assert len(manager.list_skills()) == 3

    # 7) read_skill increments useCount / lastUsedAt and returns full content.
    content = manager.read_skill("pytest-async-isolation-v2")
    assert content is not None
    assert "全新版本：合并旧版并补齐异步清理顺序" in content
    meta = next(
        s
        for s in manager.list_skills()
        if s["slug"] == "pytest-async-isolation-v2"
    )
    assert meta["useCount"] == 1
    assert meta["lastUsedAt"] is not None
    manager.read_skill("pytest-async-isolation-v2")
    meta = next(
        s
        for s in manager.list_skills()
        if s["slug"] == "pytest-async-isolation-v2"
    )
    assert meta["useCount"] == 2
    # Invalid / traversal reads are rejected without touching files.
    assert manager.read_skill("../registry") is None
    assert manager.read_skill("does-not-exist") is None

    # 8) archive_skill moves directory into _archive and marks archived.
    _next_turn(store, manager)
    archived = manager.archive_skill("movie-night-list", "过时了")
    assert archived["status"] == "archived"
    assert not (workspace.skills_dir / "movie-night-list").exists()
    assert (workspace.skills_dir / "_archive" / "movie-night-list-v1").is_dir()
    assert "movie-night-list" not in [
        s["slug"] for s in manager.list_skills()
    ]
    assert manager.archive_skill("movie-night-list", "again")["status"] in {
        "not_found",
        "rejected",
    }

    # 9) audit_skills finds filesystem/registry drift, zombies, and similar pairs.
    # Inject an orphan directory (on disk but not in registry).
    orphan_dir = workspace.skills_dir / "orphan-skill"
    orphan_dir.mkdir()
    (orphan_dir / "SKILL.md").write_text("orphan", encoding="utf-8")

    # Inject a broken registry link (registry entry with missing directory).
    registry_path = workspace.skills_dir / "registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["skills"]["broken-link"] = {
        "slug": "broken-link",
        "title": "失效索引",
        "summary": "索引存在但磁盘目录已经丢失的坏链技能条目",
        "tags": ["broken"],
        "triggers": ["测试坏链"],
        "nonTriggers": [],
        "version": 1,
        "status": "active",
        "useCount": 0,
        "createdAt": 1,
        "updatedAt": 1,
        "lastUsedAt": None,
        "supersededBy": None,
    }
    # Inject two duplicate-ish active skills directly to simulate legacy sprawl.
    for slug, summary, tags in (
        (
            "dup-skill-one",
            "整理旅行行李清单与出发前检查证件的固定流程方法",
            ["travel", "checklist"],
        ),
        (
            "dup-skill-two",
            "整理旅行行李清单与出发前检查证件的固定流程方法",
            ["travel", "checklist"],
        ),
    ):
        d = workspace.skills_dir / slug
        d.mkdir()
        (d / "SKILL.md").write_text(f"---\nslug: {slug}\n---\nbody", encoding="utf-8")
        registry["skills"][slug] = {
            "slug": slug,
            "title": slug,
            "summary": summary,
            "tags": tags,
            "triggers": ["出门旅行"],
            "nonTriggers": [],
            "version": 1,
            "status": "active",
            "useCount": 0,
            "createdAt": 1,
            "updatedAt": 1,
            "lastUsedAt": None,
            "supersededBy": None,
        }
    # Give one active skill a usage count so it is not a zombie.
    registry["skills"]["pytest-async-isolation-v2"]["useCount"] = 3
    registry_path.write_text(
        json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    report = manager.audit_skills()
    assert "orphan-skill" in report["orphanDirs"]
    assert "orphan-skill" in report["orphan_dirs"]
    assert "broken-link" in report["brokenLinks"]
    assert "broken-link" in report["broken_links"]
    assert "coffee-brewing-log" in report["zombieSkills"]
    assert "coffee-brewing-log" in report["zombie_skills"]
    assert "photo-framing-tips" not in report["zombieSkills"]
    assert "pytest-async-isolation-v2" not in report["zombieSkills"]
    pair_slugs = set()
    for pair in report["similarPairs"]:
        pair_slugs.add(frozenset((pair["a"], pair["b"])))
    assert frozenset(("dup-skill-one", "dup-skill-two")) in pair_slugs
    assert report["similar_pairs"] == report["similarPairs"]

    # Delete removes both directory and registry entry.
    deleted = manager.delete_skill("dup-skill-one")
    assert deleted["status"] == "deleted"
    assert not (workspace.skills_dir / "dup-skill-one").exists()
    assert "dup-skill-one" not in json.loads(
        registry_path.read_text(encoding="utf-8")
    )["skills"]
    assert manager.delete_skill("../escape")["status"] != "deleted"
    store.close()
