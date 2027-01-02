import math
import sqlite3
import time
import uuid
from pathlib import Path

from edream.memory.migrations import run_migrations


class SocialStore:
    def __init__(self, db_path: str | Path):
        self.db = sqlite3.connect(Path(db_path).expanduser())
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        run_migrations(self.db)

    def close(self):
        self.db.close()

    def _principal(self, principal: str):
        if not self.db.execute(
            "SELECT 1 FROM principals WHERE principal_id=? AND status='active'",
            (principal,),
        ).fetchone():
            raise ValueError("主体不存在或已失效")

    def _evidence(self, evidence_id, space_id, speaker):
        self._principal(speaker)
        if not space_id or not evidence_id:
            raise ValueError("必须指定空间和证据")
        now = time.time()
        row = self.db.execute(
            """
            SELECT content FROM events WHERE event_id=? AND space_id=? AND source_principal_id=?
            UNION ALL
            SELECT content FROM memory_records WHERE memory_id=? AND scope_type='space'
              AND scope_id=? AND source_principal_id=? AND status='active'
              AND memory_type='fact' AND epistemic_status='SELF_REPORTED' AND sensitivity='normal'
              AND (expires_at IS NULL OR expires_at>?) AND (valid_until IS NULL OR valid_until>?)
        """,
            (evidence_id, space_id, speaker, evidence_id, space_id, speaker, now, now),
        ).fetchall()
        if len(row) != 1 or not row[0][0]:
            raise ValueError("证据与陈述人或空间不符")
        return row[0][0].strip().rstrip("。")

    def add(
        self,
        *,
        source_principal_id,
        target_principal_id,
        perspective_principal_id,
        space_id,
        relation_type,
        evidence_id,
        confirmed=False,
        confidence=1.0,
        valid_until=None,
    ):
        now = time.time()
        if (
            confirmed is not True
            or perspective_principal_id != source_principal_id
            or source_principal_id == target_principal_id
        ):
            raise ValueError("只接受已确认的本人单向陈述")
        if not 0 <= confidence <= 1 or (
            valid_until is not None
            and (not math.isfinite(valid_until) or valid_until <= now)
        ):
            raise ValueError("置信度或有效时间无效")
        if relation_type not in ("朋友", "同事", "同学"):
            raise ValueError("不支持的关系类型")
        rid = "rel_" + uuid.uuid4().hex
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._principal(target_principal_id)
            text = self._evidence(evidence_id, space_id, perspective_principal_id)
            targets = {target_principal_id}
            targets.update(
                row[0]
                for row in self.db.execute(
                    """
                SELECT b.platform_account_id FROM identity_bindings b JOIN chat_spaces s
                ON b.platform=s.platform AND b.adapter_instance_id=s.adapter_instance_id
                WHERE s.space_id=? AND b.principal_id=? AND b.status='active'
            """,
                    (space_id, target_principal_id),
                )
            )
            if not any(
                text
                in (f"{name}是我的{relation_type}", f"@{name}是我的{relation_type}")
                for name in targets
                if name not in ("他", "她", "它", "对方", "某人")
            ):
                raise ValueError("缺少对该对象的明确陈述")
            self.db.execute(
                """INSERT INTO relations (relation_id, source_principal_id, target_principal_id,
                perspective_principal_id, relation_type, confidence, valid_from, valid_until, space_id)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    rid,
                    source_principal_id,
                    target_principal_id,
                    perspective_principal_id,
                    relation_type,
                    confidence,
                    now,
                    valid_until,
                    space_id,
                ),
            )
            self.db.execute(
                "INSERT INTO relation_evidence VALUES (?,?)", (rid, evidence_id)
            )
        return rid

    def add_experience(
        self,
        *,
        space_id,
        title,
        occurred_at,
        participant_evidence,
        confirmed=False,
        valid_until=None,
    ):
        now = time.time()
        if confirmed is not True or not title.strip() or len(participant_evidence) < 2:
            raise ValueError("共同经历需要明确确认及至少两位参与者")
        if not 0 < occurred_at <= now or (
            valid_until is not None
            and (not math.isfinite(valid_until) or valid_until <= now)
        ):
            raise ValueError("经历时间无效")
        xid = "exp_" + uuid.uuid4().hex
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                """INSERT INTO shared_experiences
                (experience_id, space_id, title, occurred_at, valid_until) VALUES (?,?,?,?,?)""",
                (xid, space_id, title, occurred_at, valid_until),
            )
            for speaker, evidence in participant_evidence.items():
                if self._evidence(evidence, space_id, speaker) != f"我参加了{title}":
                    raise ValueError("缺少该参与者对本次经历的明确陈述")
                self.db.execute(
                    "INSERT INTO experience_participants VALUES (?,?)", (xid, speaker)
                )
                self.db.execute(
                    "INSERT INTO experience_evidence VALUES (?,?,?)",
                    (xid, speaker, evidence),
                )
        return xid

    def list_experiences(self, space_id, *, limit=100):
        result = []
        now = time.time()
        rows = self.db.execute(
            """SELECT * FROM shared_experiences WHERE space_id=?
            AND status='active' AND occurred_at<=? AND (valid_until IS NULL OR valid_until>?)
            ORDER BY occurred_at DESC LIMIT ?""",
            (space_id, now, now, limit),
        )
        for row in rows:
            participants = dict(
                self.db.execute(
                    """SELECT principal_id,evidence_id FROM experience_participants
                LEFT JOIN experience_evidence USING(experience_id,principal_id) WHERE experience_id=?""",
                    (row["experience_id"],),
                )
            )
            try:
                if len(participants) >= 2 and all(
                    self._evidence(e, space_id, p) == f"我参加了{row['title']}"
                    for p, e in participants.items()
                ):
                    result.append({**row, "participant_evidence": participants})
            except ValueError:
                continue
        return result

    def revoke_experience(self, space_id, experience_id):
        with self.db:
            return (
                self.db.execute(
                    "UPDATE shared_experiences SET status='revoked' WHERE experience_id=? AND space_id=? AND status='active'",
                    (experience_id, space_id),
                ).rowcount
                == 1
            )

    def list(self, space_id, *, relation_id=None, limit=100):
        now = time.time()
        rows = self.db.execute(
            """SELECT r.*, e.evidence_id FROM relations r JOIN relation_evidence e USING(relation_id)
            WHERE space_id=? AND status='active' AND valid_from<=? AND (valid_until IS NULL OR valid_until>?)
            AND (? IS NULL OR relation_id=?) ORDER BY valid_from DESC LIMIT ?""",
            (space_id, now, now, relation_id, relation_id, limit),
        )
        result = []
        for row in rows:
            try:
                self._principal(row["target_principal_id"])
                self._evidence(
                    row["evidence_id"], space_id, row["perspective_principal_id"]
                )
            except ValueError:
                continue
            result.append(dict(row))
        return result

    def get(self, space_id, relation_id):
        rows = self.list(space_id, relation_id=relation_id)
        return rows[0] if rows else None

    def revoke(self, space_id, relation_id):
        with self.db:
            return (
                self.db.execute(
                    "UPDATE relations SET status='revoked' WHERE relation_id=? AND space_id=? AND status='active'",
                    (relation_id, space_id),
                ).rowcount
                == 1
            )
