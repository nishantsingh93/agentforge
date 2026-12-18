"""Transactional local queue. SQLite stores metadata, never executable instructions."""

import json
import os
import sqlite3
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentforge.api.schemas import RunConfiguration, RunCreated, RunDetail, RunRequest


class ServiceError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def now() -> str:
    return datetime.now(UTC).isoformat()


def updated(detail: RunDetail, **changes: Any) -> RunDetail:
    return RunDetail.model_validate_json(json.dumps(detail.model_dump(mode="json") | changes))


class RunStore:
    def __init__(self, directory: Path, *, capacity: int = 100) -> None:
        if not 1 <= capacity <= 1000:
            raise ValueError("queue capacity must be between 1 and 1000")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("state directory must be an owned directory")
        self.directory = directory.resolve()
        self.database = self.directory / "queue.sqlite3"
        self.artifacts = self.directory / "artifacts"
        self.artifacts.mkdir(exist_ok=True, mode=0o700)
        if self.artifacts.is_symlink():
            raise ValueError("artifact directory must not be a symlink")
        self.capacity = capacity
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS metadata (version INTEGER NOT NULL)")
            versions = db.execute("SELECT version FROM metadata").fetchall()
            if not versions:
                db.execute("INSERT INTO metadata VALUES (1)")
            elif [r[0] for r in versions] != [1]:
                raise ValueError("unsupported queue schema; no automatic migration")
            db.execute("""CREATE TABLE IF NOT EXISTS submissions (
                key TEXT PRIMARY KEY, request TEXT NOT NULL, response TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                ordinal INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
                group_id TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL,
                binding TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0)""")
        os.chmod(self.database, 0o600)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self.database.exists() or self.database.is_symlink():
            info = self.database.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("queue database must be a regular owned file")
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def replay(db: sqlite3.Connection, request: RunRequest) -> RunCreated | None:
        row = db.execute(
            "SELECT * FROM submissions WHERE key=?", (request.idempotency_key,)
        ).fetchone()
        if row is None:
            return None
        if RunRequest.model_validate_json(row["request"]) != request:
            raise ServiceError("CONFLICT", "Idempotency key is already bound to another request.")
        return RunCreated.model_validate_json(row["response"])

    def previous(self, request: RunRequest) -> RunCreated | None:
        with self.transaction() as db:
            return self.replay(db, request)

    def enqueue(
        self,
        request: RunRequest,
        configurations: tuple[RunConfiguration, ...],
        bindings: tuple[str, ...],
    ) -> RunCreated:
        with self.transaction() as db:
            previous = self.replay(db, request)
            if previous is not None:
                return previous
            pending = db.execute(
                "SELECT count(*) FROM runs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            if pending + len(configurations) > self.capacity:
                raise ServiceError("UNAVAILABLE", "Run queue is full.")
            created = RunCreated(
                schema_version="1",
                run_group_id="group-" + uuid.uuid4().hex,
                run_ids=tuple("run-" + uuid.uuid4().hex for _ in configurations),
                status="queued",
            )
            for run_id, config, binding in zip(
                created.run_ids, configurations, bindings, strict=True
            ):
                detail = RunDetail.model_validate_json(
                    json.dumps(
                        dict(
                            schema_version="1",
                            run_id=run_id,
                            run_group_id=created.run_group_id,
                            configuration=config.model_dump(mode="json"),
                            status="queued",
                            created_at=now(),
                            started_at=None,
                            finished_at=None,
                            failure_reason=None,
                            artifacts=[],
                            report=None,
                            judge_coverage=dict(
                                status="UNKNOWN", known_dimensions=0, reason="Not judged."
                            ),
                            usage=dict(
                                status="UNKNOWN",
                                input_tokens=None,
                                output_tokens=None,
                                cost_usd=None,
                            ),
                        )
                    )
                )
                db.execute(
                    "INSERT INTO runs(id,group_id,status,detail,binding) VALUES(?,?,?,?,?)",
                    (run_id, created.run_group_id, "queued", detail.model_dump_json(), binding),
                )
            db.execute(
                "INSERT INTO submissions VALUES(?,?,?)",
                (request.idempotency_key, request.model_dump_json(), created.model_dump_json()),
            )
            return created

    @staticmethod
    def row(db: sqlite3.Connection, run_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Run not found.")
        assert isinstance(row, sqlite3.Row)
        return row

    @staticmethod
    def save(db: sqlite3.Connection, detail: RunDetail) -> None:
        db.execute(
            "UPDATE runs SET status=?,detail=? WHERE id=?",
            (detail.status, detail.model_dump_json(), detail.run_id),
        )

    def get(self, run_id: str) -> RunDetail:
        with self.transaction() as db:
            return RunDetail.model_validate_json(self.row(db, run_id)["detail"])

    def page(
        self, after: int, limit: int, scenario: str | None, status: str | None
    ) -> tuple[list[RunDetail], int | None]:
        with self.transaction() as db:
            rows = db.execute(
                "SELECT ordinal,detail FROM runs WHERE ordinal>? "
                "AND (? IS NULL OR json_extract(detail,'$.configuration.scenario_id')=?) "
                "AND (? IS NULL OR status=?) ORDER BY ordinal LIMIT ?",
                (after, scenario, scenario, status, status, limit + 1),
            ).fetchall()
        return (
            [RunDetail.model_validate_json(r["detail"]) for r in rows[:limit]],
            rows[limit - 1]["ordinal"] if len(rows) > limit else None,
        )

    def claim(self) -> tuple[RunDetail, str] | None:
        """Called only while holding the process-wide exclusive worker lock."""
        with self.transaction() as db:
            # Also protect callers against two claims before finishing the first.
            if db.execute("SELECT 1 FROM runs WHERE status='running'").fetchone():
                return None
            row = db.execute(
                "SELECT * FROM runs WHERE status='queued' ORDER BY ordinal LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            detail = updated(
                RunDetail.model_validate_json(row["detail"]), status="running", started_at=now()
            )
            self.save(db, detail)
            return detail, row["binding"]

    def finish(self, detail: RunDetail, *, stop_group: bool = False) -> None:
        with self.transaction() as db:
            row = self.row(db, detail.run_id)
            if row["status"] != "running":
                raise ServiceError("CONFLICT", "Run is no longer active.")
            if row["cancel_requested"]:
                detail = updated(
                    detail,
                    status="unknown",
                    failure_reason=(
                        "Cancellation requested; active evaluation drained before stopping."
                    ),
                )
            self.save(db, detail)
            if stop_group:
                self.stop_group(db, detail.run_group_id)

    @classmethod
    def stop_group(cls, db: sqlite3.Connection, group_id: str) -> None:
        for row in db.execute(
            "SELECT detail FROM runs WHERE group_id=? AND status='queued'", (group_id,)
        ).fetchall():
            cls.save(
                db,
                updated(
                    RunDetail.model_validate_json(row["detail"]),
                    status="failed",
                    finished_at=now(),
                    failure_reason="Group stopped after an execution error; not run.",
                ),
            )

    def recover(self) -> bool:
        """Exclusive worker startup only: never retry unconfirmed execution."""
        with self.transaction() as db:
            interrupted = db.execute("SELECT detail FROM runs WHERE status='running'").fetchall()
            for row in interrupted:
                detail = updated(
                    RunDetail.model_validate_json(row["detail"]),
                    status="unknown",
                    finished_at=now(),
                    failure_reason=(
                        "Worker interrupted; execution and cleanup are unconfirmed. No retry."
                    ),
                )
                self.save(db, detail)
                self.stop_group(db, detail.run_group_id)
            return bool(interrupted)

    def cancel(self, run_id: str) -> RunDetail:
        with self.transaction() as db:
            row = self.row(db, run_id)
            detail = RunDetail.model_validate_json(row["detail"])
            if detail.status == "queued":
                detail = updated(
                    detail,
                    status="failed",
                    finished_at=now(),
                    failure_reason="Cancelled before execution.",
                )
                self.save(db, detail)
            elif detail.status == "running":
                db.execute("UPDATE runs SET cancel_requested=1 WHERE id=?", (run_id,))
            return detail
