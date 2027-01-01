"""身份域：Principal / IdentityBinding / ChatSpace / SpaceMembership（0.7.0）。

跨平台同 user_id 不碰撞：平台账号先登记为 binding，再由 binding 指向内部 principal。
默认不自动跨平台合并，合并只能显式调用 ``merge_principals``。
旧库数据由 ``memory.migrations`` 的 v2 迁移回填为 legacy principal，这里只负责新增与查询。

列映射约定：``platform`` 列存平台类型（适配器类型，空时用实例 id 兜底），
``adapter_instance_id`` 列存平台实例 id；与 ``AgentCore._principal_of`` 的
``(platform_type, platform, user_id)`` 解析顺序一致。
"""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from edream.memory.migrations import run_migrations

logger = logging.getLogger("edream.core")

_PRINCIPAL_PREFIX = "pr_"
_BINDING_PREFIX = "ib_"
_SPACE_PREFIX = "sp_"


def _new_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex}"


@dataclass(frozen=True)
class Principal:
    principal_id: str
    principal_type: str = "person"
    display_name: str = ""
    status: str = "active"
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass(frozen=True)
class Binding:
    binding_id: str
    principal_id: str
    platform: str
    adapter_instance_id: str
    platform_account_id: str
    verified_at: float | None = None
    status: str = "active"
    created_at: float = 0.0
    revoked_at: float | None = None


@dataclass(frozen=True)
class Space:
    space_id: str
    platform: str
    adapter_instance_id: str
    external_space_id: str
    space_type: str = "group"
    policy_id: str | None = None
    retention_policy: str | None = None
    created_at: float = 0.0


@dataclass(frozen=True)
class Membership:
    space_id: str
    principal_id: str
    membership_role: str = "member"
    joined_at: float | None = None
    left_at: float | None = None


def _principal_from_row(row: tuple) -> Principal:
    return Principal(
        principal_id=str(row[0]),
        principal_type=str(row[1]),
        display_name=str(row[2] or ""),
        status=str(row[3]),
        created_at=float(row[4]),
        updated_at=float(row[5]),
    )


def _binding_from_row(row: tuple) -> Binding:
    return Binding(
        binding_id=str(row[0]),
        principal_id=str(row[1]),
        platform=str(row[2]),
        adapter_instance_id=str(row[3]),
        platform_account_id=str(row[4]),
        verified_at=None if row[5] is None else float(row[5]),
        status=str(row[6]),
        created_at=float(row[7]),
        revoked_at=None if row[8] is None else float(row[8]),
    )


def _space_from_row(row: tuple) -> Space:
    return Space(
        space_id=str(row[0]),
        platform=str(row[1]),
        adapter_instance_id=str(row[2]),
        external_space_id=str(row[3]),
        space_type=str(row[4]),
        policy_id=row[5],
        retention_policy=row[6],
        created_at=float(row[7]),
    )


def _membership_from_row(row: tuple) -> Membership:
    return Membership(
        space_id=str(row[0]),
        principal_id=str(row[1]),
        membership_role=str(row[2]),
        joined_at=None if row[3] is None else float(row[3]),
        left_at=None if row[4] is None else float(row[4]),
    )


def _platform_key(platform: str, platform_type: str) -> tuple[str, str]:
    """返回 (platform 列, adapter_instance_id 列)；平台类型缺失时用实例 id 兜底。"""
    instance = str(platform or "").strip()
    kind = str(platform_type or "").strip() or instance
    if not instance or not kind:
        raise ValueError("platform 与 platform_type 不能同时为空")
    return kind, instance


class IdentityStore:
    """身份域存储：与记忆库共用同一个 SQLite 文件（自动跑迁移）。"""

    def __init__(self, db_path: str | Path) -> None:
        raw = str(db_path)
        if raw != ":memory:":
            path = Path(db_path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = str(path)
        self._conn = sqlite3.connect(raw, check_same_thread=False)
        run_migrations(self._conn)

    def close(self) -> None:
        self._conn.close()

    # ---------- Principal ----------

    def get_principal(self, principal_id: str) -> Principal | None:
        row = self._conn.execute(
            "SELECT principal_id, principal_type, display_name, status, created_at, updated_at "
            "FROM principals WHERE principal_id = ?",
            (principal_id,),
        ).fetchone()
        return _principal_from_row(row) if row else None

    def list_principals(self, limit: int = 100, offset: int = 0) -> list[Principal]:
        rows = self._conn.execute(
            "SELECT principal_id, principal_type, display_name, status, created_at, updated_at "
            "FROM principals ORDER BY created_at, principal_id LIMIT ? OFFSET ?",
            (max(0, limit), max(0, offset)),
        ).fetchall()
        return [_principal_from_row(row) for row in rows]

    def _create_principal(
        self, principal_type: str = "person", display_name: str = ""
    ) -> Principal:
        now = time.time()
        principal = Principal(
            principal_id=_new_id(_PRINCIPAL_PREFIX),
            principal_type=principal_type,
            display_name=display_name,
            status="active",
            created_at=now,
            updated_at=now,
        )
        self._conn.execute(
            "INSERT INTO principals "
            "(principal_id, principal_type, display_name, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                principal.principal_id,
                principal.principal_type,
                principal.display_name,
                principal.status,
                principal.created_at,
                principal.updated_at,
            ),
        )
        self._conn.commit()
        return principal

    # ---------- Binding ----------

    def get_binding(self, binding_id: str) -> Binding | None:
        row = self._conn.execute(
            "SELECT binding_id, principal_id, platform, adapter_instance_id, "
            "platform_account_id, verified_at, status, created_at, revoked_at "
            "FROM identity_bindings WHERE binding_id = ?",
            (binding_id,),
        ).fetchone()
        return _binding_from_row(row) if row else None

    def list_bindings(self, principal_id: str | None = None) -> list[Binding]:
        base = (
            "SELECT binding_id, principal_id, platform, adapter_instance_id, "
            "platform_account_id, verified_at, status, created_at, revoked_at "
            "FROM identity_bindings"
        )
        if principal_id:
            rows = self._conn.execute(
                base + " WHERE principal_id = ? ORDER BY created_at, binding_id",
                (principal_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(base + " ORDER BY created_at, binding_id").fetchall()
        return [_binding_from_row(row) for row in rows]

    def find_active_binding(
        self, platform: str, platform_type: str, account_id: str
    ) -> Binding | None:
        kind, instance = _platform_key(platform, platform_type)
        row = self._conn.execute(
            "SELECT binding_id, principal_id, platform, adapter_instance_id, "
            "platform_account_id, verified_at, status, created_at, revoked_at "
            "FROM identity_bindings "
            "WHERE platform = ? AND adapter_instance_id = ? AND platform_account_id = ? "
            "AND status = 'active'",
            (kind, instance, str(account_id)),
        ).fetchone()
        return _binding_from_row(row) if row else None

    def get_or_create_binding(
        self, platform: str, platform_type: str, account_id: str
    ) -> Binding:
        """按 (平台类型, 实例, 账号) 取有效 binding；没有则建 person principal + active binding。

        不跨平台合并：不同平台即使 account_id 相同也各自是独立 principal。
        """
        account = str(account_id or "").strip()
        if not account:
            raise ValueError("platform_account_id 不能为空")
        kind, instance = _platform_key(platform, platform_type)
        existing = self.find_active_binding(instance, kind, account)
        if existing is not None:
            return existing
        principal = self._create_principal("person", display_name=account)
        now = time.time()
        binding_id = _new_id(_BINDING_PREFIX)
        try:
            self._conn.execute(
                "INSERT INTO identity_bindings "
                "(binding_id, principal_id, platform, adapter_instance_id, "
                "platform_account_id, verified_at, status, created_at, revoked_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, 'active', ?, NULL)",
                (binding_id, principal.principal_id, kind, instance, account, now),
            )
            self._conn.commit()
        except sqlite3.IntegrityError:
            # 并发下另一个调用先插入了同一账号：回滚后用已有有效 binding
            self._conn.rollback()
            self._conn.execute(
                "DELETE FROM principals WHERE principal_id = ? AND status = 'active'",
                (principal.principal_id,),
            )
            self._conn.commit()
            existing = self.find_active_binding(instance, kind, account)
            if existing is None:
                raise
            return existing
        return Binding(
            binding_id=binding_id,
            principal_id=principal.principal_id,
            platform=kind,
            adapter_instance_id=instance,
            platform_account_id=account,
            verified_at=None,
            status="active",
            created_at=now,
            revoked_at=None,
        )

    def resolve_principal(self, binding: Binding) -> Principal | None:
        """binding 当前指向的 principal（重新查库，合并后旧 binding 也能解析到新主）。"""
        row = self._conn.execute(
            "SELECT principal_id FROM identity_bindings WHERE binding_id = ?",
            (binding.binding_id,),
        ).fetchone()
        principal_id = str(row[0]) if row else binding.principal_id
        return self.get_principal(principal_id)

    def bind(self, binding_id: str, principal_id: str, verified_by: str = "") -> Binding:
        """人工确认：把 binding 指向指定 principal，并记下验证时间。

        ``verified_by`` 只用于日志（表结构没有 verified_by 列），不落库。
        """
        if self.get_binding(binding_id) is None:
            raise ValueError(f"binding 不存在: {binding_id!r}")
        if self.get_principal(principal_id) is None:
            raise ValueError(f"principal 不存在: {principal_id!r}")
        now = time.time()
        try:
            self._conn.execute(
                "UPDATE identity_bindings SET principal_id = ?, verified_at = ?, status = 'active' "
                "WHERE binding_id = ?",
                (principal_id, now, binding_id),
            )
            self._conn.commit()
        except sqlite3.IntegrityError as exc:
            self._conn.rollback()
            raise ValueError("该平台账号已有生效绑定，请先撤销") from exc
        logger.info("身份绑定已确认: binding=%s has_verifier=%s", binding_id, bool(verified_by))
        binding = self.get_binding(binding_id)
        assert binding is not None
        return binding

    def revoke(self, binding_id: str) -> Binding | None:
        """撤销 binding：之后同一账号重新入站会新建 binding 与 principal。"""
        binding = self.get_binding(binding_id)
        if binding is None:
            return None
        if binding.status == "revoked":
            return binding
        now = time.time()
        self._conn.execute(
            "UPDATE identity_bindings SET status = 'revoked', revoked_at = ? WHERE binding_id = ?",
            (now, binding_id),
        )
        self._conn.commit()
        return self.get_binding(binding_id)

    def merge_principals(self, primary_id: str, other_id: str) -> Principal:
        """显式合并：other 的 binding 全部改指 primary，other 标记为 merged。

        不自动改 memories / user_profiles 里的旧 principal_id（头像/画像表有唯一索引，
        强行迁移会冲突）；旧归属保留，需要时由调用方按业务处理。
        """
        if primary_id == other_id:
            raise ValueError("不能把 principal 合并到自己")
        primary = self.get_principal(primary_id)
        other = self.get_principal(other_id)
        if primary is None or other is None:
            raise ValueError("principal 不存在")
        now = time.time()
        self._conn.execute(
            "UPDATE identity_bindings SET principal_id = ? WHERE principal_id = ?",
            (primary_id, other_id),
        )
        self._conn.execute(
            "UPDATE principals SET status = 'merged', updated_at = ? WHERE principal_id = ?",
            (now, other_id),
        )
        self._conn.commit()
        merged = self.get_principal(primary_id)
        assert merged is not None
        return merged

    # ROADMAP 原文拼写为 merge_principled，保留别名便于按文档调用
    merge_principled = merge_principals

    # ---------- Space / Membership ----------

    def get_space_by_external(
        self, platform: str, platform_type: str, external_id: str
    ) -> Space | None:
        kind, instance = _platform_key(platform, platform_type)
        row = self._conn.execute(
            "SELECT space_id, platform, adapter_instance_id, external_space_id, "
            "space_type, policy_id, retention_policy, created_at "
            "FROM chat_spaces WHERE platform = ? AND adapter_instance_id = ? "
            "AND external_space_id = ?",
            (kind, instance, str(external_id)),
        ).fetchone()
        return _space_from_row(row) if row else None

    def get_or_create_space(
        self,
        platform: str,
        platform_type: str,
        external_id: str,
        space_type: str = "group",
    ) -> Space:
        """按 (平台类型, 实例, 外部空间 id) 取空间；没有则建一条。"""
        external = str(external_id or "").strip()
        if not external:
            raise ValueError("external_space_id 不能为空")
        kind, instance = _platform_key(platform, platform_type)
        existing = self.get_space_by_external(instance, kind, external)
        if existing is not None:
            return existing
        now = time.time()
        space = Space(
            space_id=_new_id(_SPACE_PREFIX),
            platform=kind,
            adapter_instance_id=instance,
            external_space_id=external,
            space_type=str(space_type or "group"),
            created_at=now,
        )
        try:
            self._conn.execute(
                "INSERT INTO chat_spaces "
                "(space_id, platform, adapter_instance_id, external_space_id, "
                "space_type, policy_id, retention_policy, created_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)",
                (
                    space.space_id,
                    space.platform,
                    space.adapter_instance_id,
                    space.external_space_id,
                    space.space_type,
                    space.created_at,
                ),
            )
            self._conn.commit()
        except sqlite3.IntegrityError:
            self._conn.rollback()
            existing = self.get_space_by_external(instance, kind, external)
            if existing is None:
                raise
            return existing
        return space

    def get_space(self, space_id: str) -> Space | None:
        row = self._conn.execute(
            "SELECT space_id, platform, adapter_instance_id, external_space_id, "
            "space_type, policy_id, retention_policy, created_at "
            "FROM chat_spaces WHERE space_id = ?",
            (space_id,),
        ).fetchone()
        return _space_from_row(row) if row else None

    def join_space(
        self, space_id: str, principal_id: str, membership_role: str = "member"
    ) -> Membership:
        """登记成员关系；已存在则刷新角色并清掉离开时间（重新加入）。"""
        now = time.time()
        self._conn.execute(
            "INSERT INTO space_memberships "
            "(space_id, principal_id, membership_role, joined_at, left_at) "
            "VALUES (?, ?, ?, ?, NULL) "
            "ON CONFLICT(space_id, principal_id) DO UPDATE SET "
            "membership_role = excluded.membership_role, left_at = NULL",
            (space_id, principal_id, str(membership_role or "member"), now),
        )
        self._conn.commit()
        membership = self.get_membership(space_id, principal_id)
        assert membership is not None
        return membership

    def leave_space(self, space_id: str, principal_id: str) -> Membership | None:
        membership = self.get_membership(space_id, principal_id)
        if membership is None:
            return None
        if membership.left_at is None:
            self._conn.execute(
                "UPDATE space_memberships SET left_at = ? "
                "WHERE space_id = ? AND principal_id = ?",
                (time.time(), space_id, principal_id),
            )
            self._conn.commit()
        return self.get_membership(space_id, principal_id)

    def get_membership(self, space_id: str, principal_id: str) -> Membership | None:
        row = self._conn.execute(
            "SELECT space_id, principal_id, membership_role, joined_at, left_at "
            "FROM space_memberships WHERE space_id = ? AND principal_id = ?",
            (space_id, principal_id),
        ).fetchone()
        return _membership_from_row(row) if row else None

    def list_members(self, space_id: str, active_only: bool = True) -> list[Membership]:
        base = (
            "SELECT space_id, principal_id, membership_role, joined_at, left_at "
            "FROM space_memberships WHERE space_id = ?"
        )
        if active_only:
            base += " AND left_at IS NULL"
        rows = self._conn.execute(base + " ORDER BY joined_at, principal_id", (space_id,)).fetchall()
        return [_membership_from_row(row) for row in rows]
