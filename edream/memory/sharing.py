from __future__ import annotations

import math
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from edream.core.access import AccessContext, MemoryRecordView
from edream.memory.migrations import run_migrations


class SharingGrantStore:
    """显式记忆分享授权。授权不改变原记忆，检索时实时检查撤销状态。"""

    def __init__(self, db_path: str | Path):
        self.db = sqlite3.connect(
            str(Path(db_path).expanduser()), check_same_thread=False
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        run_migrations(self.db)
        self._pending: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        self._pending.clear()
        self.db.close()

    def _validate_request(
        self,
        *,
        grantor_principal_id: str,
        recipient_principal_id: str,
        memory_id: str,
        purpose: str,
        expires_at: float,
        now: float,
    ) -> sqlite3.Row:
        if (
            not grantor_principal_id
            or not recipient_principal_id
            or grantor_principal_id == recipient_principal_id
        ):
            raise ValueError("授权主体或接收人无效")
        if purpose not in ("reply", "proactive"):
            raise ValueError("授权用途无效")
        if not math.isfinite(float(expires_at)) or not float(expires_at) > now:
            raise ValueError("授权到期时间必须是晚于当前时间的有限值")
        row = self.db.execute(
            """SELECT source_principal_id, scope_type, scope_id, sensitivity, status,
            memory_type, epistemic_status FROM memory_records WHERE memory_id=?""",
            (memory_id,),
        ).fetchone()
        if row is None or row["status"] != "active":
            raise ValueError("记忆不存在或已失效")
        if row["source_principal_id"] != grantor_principal_id:
            raise ValueError("只能授权自己的记忆")
        if (
            row["scope_type"] not in ("principal", "shared")
            or row["sensitivity"] == "sensitive"
        ):
            raise ValueError("该作用域或敏感等级不允许分享")
        if (
            row["scope_id"] != grantor_principal_id
            or row["memory_type"] != "fact"
            or row["epistemic_status"] != "SELF_REPORTED"
        ):
            raise ValueError("只允许分享本人作用域内的自述事实")
        if self.db.execute(
            """SELECT 1 FROM memory_subjects
            WHERE memory_id=? AND principal_id<>'' AND principal_id<>? LIMIT 1""",
            (memory_id, grantor_principal_id),
        ).fetchone():
            raise ValueError("只能分享仅涉及本人的记忆")
        if not self.db.execute(
            "SELECT 1 FROM principals WHERE principal_id=? AND status='active'",
            (grantor_principal_id,),
        ).fetchone():
            raise ValueError("授权人主体未注册")
        if not self.db.execute(
            "SELECT 1 FROM principals WHERE principal_id=? AND status='active'",
            (recipient_principal_id,),
        ).fetchone():
            raise ValueError("接收人主体未注册")
        return row

    def create(
        self,
        *,
        grantor_principal_id: str,
        recipient_principal_id: str,
        memory_id: str,
        purpose: str,
        expires_at: float,
        confirmed: bool = False,
        now: float | None = None,
    ) -> str:
        category = "self_reported_fact"
        at = time.time() if now is None else float(now)
        if confirmed is not True:
            raise ValueError("分享必须由授权人明确确认")
        self.expire(now=at)
        with self.db:
            self._validate_request(
                grantor_principal_id=grantor_principal_id,
                recipient_principal_id=recipient_principal_id,
                memory_id=memory_id,
                purpose=purpose,
                expires_at=expires_at,
                now=at,
            )
            existing = self.db.execute(
                """SELECT grant_id FROM sharing_grants
                WHERE grantor_principal_id=? AND recipient_principal_id=? AND memory_id=?
                AND category=? AND purpose=? AND status='active' AND expires_at>? LIMIT 1""",
                (
                    grantor_principal_id,
                    recipient_principal_id,
                    memory_id,
                    category,
                    purpose,
                    at,
                ),
            ).fetchone()
            if existing is not None:
                self.db.execute(
                    "UPDATE memory_records SET scope_type='shared',scope_id=? WHERE memory_id=?",
                    (grantor_principal_id, memory_id),
                )
                return str(existing["grant_id"])
            grant_id = "sg_" + uuid.uuid4().hex
            self.db.execute(
                """INSERT INTO sharing_grants
                (grant_id,grantor_principal_id,recipient_principal_id,memory_id,category,purpose,
                 granted_at,expires_at) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    grant_id,
                    grantor_principal_id,
                    recipient_principal_id,
                    memory_id,
                    category,
                    purpose,
                    at,
                    expires_at,
                ),
            )
            self.db.execute(
                "UPDATE memory_records SET scope_type='shared',scope_id=? WHERE memory_id=?",
                (grantor_principal_id, memory_id),
            )
            self._audit(
                grant_id, grantor_principal_id, "granted", "explicit_confirmation", at
            )
        return grant_id

    def prepare(
        self,
        *,
        grantor_principal_id: str,
        recipient_principal_id: str,
        memory_id: str,
        purpose: str,
        expires_at: float,
        now: float | None = None,
        ttl_seconds: float = 300.0,
    ) -> str:
        """生成一次性确认码；真正写库要等授权人本人在私聊里 confirm。"""
        at = time.time() if now is None else float(now)
        if not math.isfinite(float(ttl_seconds)) or float(ttl_seconds) <= 0:
            raise ValueError("确认码有效期无效")
        self.expire(now=at)
        self._validate_request(
            grantor_principal_id=grantor_principal_id,
            recipient_principal_id=recipient_principal_id,
            memory_id=memory_id,
            purpose=purpose,
            expires_at=expires_at,
            now=at,
        )
        for token, item in list(self._pending.items()):
            if float(item["confirm_before"]) <= at:
                self._pending.pop(token, None)
        code = "sgc_" + secrets.token_hex(6)
        while code in self._pending:
            code = "sgc_" + secrets.token_hex(6)
        self._pending[code] = {
            "grantor_principal_id": grantor_principal_id,
            "recipient_principal_id": recipient_principal_id,
            "memory_id": memory_id,
            "purpose": purpose,
            "expires_at": float(expires_at),
            "confirm_before": at + float(ttl_seconds),
        }
        return code

    def confirm(
        self, code: str, *, grantor_principal_id: str, now: float | None = None
    ) -> str:
        """消费确认码并创建授权；确认码只能由发起它的授权人本人在有效期内使用。"""
        at = time.time() if now is None else float(now)
        token = str(code or "").strip()
        item = self._pending.get(token)
        if item is None:
            raise ValueError("确认码无效或已过期")
        if item["grantor_principal_id"] != grantor_principal_id:
            raise ValueError("确认码不属于当前用户")
        if at >= float(item["confirm_before"]):
            self._pending.pop(token, None)
            raise ValueError("确认码无效或已过期")
        self._pending.pop(token, None)
        return self.create(
            grantor_principal_id=grantor_principal_id,
            recipient_principal_id=str(item["recipient_principal_id"]),
            memory_id=str(item["memory_id"]),
            purpose=str(item["purpose"]),
            expires_at=float(item["expires_at"]),
            confirmed=True,
            now=at,
        )

    def revoke(
        self, grant_id: str, actor_principal_id: str, *, now: float | None = None
    ) -> bool:
        at = time.time() if now is None else float(now)
        with self.db:
            cursor = self.db.execute(
                """UPDATE sharing_grants SET status='revoked',revoked_at=?
                WHERE grant_id=? AND grantor_principal_id=? AND status='active'""",
                (at, grant_id, actor_principal_id),
            )
            if cursor.rowcount:
                row = self.db.execute(
                    "SELECT memory_id,grantor_principal_id FROM sharing_grants WHERE grant_id=?",
                    (grant_id,),
                ).fetchone()
                active = self.db.execute(
                    "SELECT 1 FROM sharing_grants WHERE memory_id=? AND status='active' AND expires_at>? LIMIT 1",
                    (row["memory_id"], at),
                ).fetchone()
                if active is None:
                    self.db.execute(
                        "UPDATE memory_records SET scope_type='principal',scope_id=? WHERE memory_id=? AND scope_type='shared'",
                        (row["grantor_principal_id"], row["memory_id"]),
                    )
                self._audit(
                    grant_id, actor_principal_id, "revoked", "grantor_revoked", at
                )
                return True
        return False

    def _audit(
        self, grant_id: str, actor: str, action: str, reason: str, at: float
    ) -> None:
        self.db.execute(
            "INSERT INTO sharing_audit VALUES (?,?,?,?,?,?)",
            ("sa_" + uuid.uuid4().hex, grant_id, actor, action, reason, at),
        )

    def expire(self, *, now: float | None = None) -> int:
        at = time.time() if now is None else float(now)
        with self.db:
            expired = self.db.execute(
                "SELECT grant_id,grantor_principal_id,memory_id FROM sharing_grants WHERE status='active' AND expires_at<=?",
                (at,),
            ).fetchall()
            count = self.db.execute(
                "UPDATE sharing_grants SET status='revoked',revoked_at=? WHERE status='active' AND expires_at<=?",
                (at, at),
            ).rowcount
            for row in expired:
                self._audit(
                    str(row["grant_id"]),
                    str(row["grantor_principal_id"]),
                    "revoked",
                    "expired",
                    at,
                )
            for memory_id, grantor in {
                (str(item["memory_id"]), str(item["grantor_principal_id"]))
                for item in expired
            }:
                if not self.db.execute(
                    "SELECT 1 FROM sharing_grants WHERE memory_id=? AND status='active' AND expires_at>? LIMIT 1",
                    (memory_id, at),
                ).fetchone():
                    self.db.execute(
                        "UPDATE memory_records SET scope_type='principal',scope_id=? WHERE memory_id=? AND scope_type='shared'",
                        (grantor, memory_id),
                    )
        return count

    def list_for_grantor(self, grantor: str) -> list[dict]:
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT * FROM sharing_grants WHERE grantor_principal_id=? ORDER BY granted_at DESC",
                (grantor,),
            )
        ]

    def allows(
        self, record: MemoryRecordView, ctx: AccessContext, *, category: str
    ) -> bool:
        requester = ctx.requester_principal_id
        if not requester or not record.memory_id or record.sensitivity == "sensitive":
            return False
        if requester == record.source_principal_id and ctx.space_type == "private":
            return True
        audience = tuple(
            dict.fromkeys(x for x in ctx.audience_principal_ids if x and x != requester)
        )
        if ctx.space_type != "private":
            if not ctx.audience_complete or not audience:
                return False
            recipients = set(audience)
        else:
            recipients = {requester}
        now = float(ctx.now or time.time())
        if category != "self_reported_fact":
            return False
        for recipient in recipients:
            rows = self.db.execute(
                """SELECT 1 FROM sharing_grants
                WHERE grantor_principal_id=? AND recipient_principal_id=? AND memory_id=?
                AND category='self_reported_fact' AND purpose=? AND status='active'
                AND granted_at<=? AND expires_at>? LIMIT 1""",
                (
                    record.source_principal_id,
                    recipient,
                    record.memory_id,
                    ctx.purpose,
                    now,
                    now,
                ),
            ).fetchone()
            if rows is None:
                return False
        return True

    def authorized_ids(self, hits: list, ctx: AccessContext) -> tuple[str, ...]:
        return tuple(
            hit.memory_id
            for hit in hits
            if hit.scope_type == "shared"
            and self.allows(
                MemoryRecordView(
                    memory_id=hit.memory_id,
                    source_principal_id=hit.source_principal_id,
                    subject_ids=tuple(hit.subject_ids),
                    scope_type=hit.scope_type,
                    scope_id=hit.scope_id,
                    sensitivity=hit.sensitivity,
                    status=hit.status,
                    expires_at=hit.expires_at,
                    valid_until=hit.valid_until,
                ),
                ctx,
                category="self_reported_fact",
            )
        )

    def filter_hits(self, hits: list, ctx: AccessContext) -> list:
        authorized = set(self.authorized_ids(hits, ctx))
        return [
            hit
            for hit in hits
            if hit.scope_type != "shared" or hit.memory_id in authorized
        ]
