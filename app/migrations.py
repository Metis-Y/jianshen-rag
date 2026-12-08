"""SQLite 版本迁移。升级旧库前备份，每项迁移独立提交。"""

import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import inspect, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from app.db import Base, FitnessGoal, FoodCatalog, Preference, WorkoutLog
from app.diet_migration import upgrade_diet_items
from app.food_catalog import CATALOG_CSV, import_catalog, read_catalog
from app.repositories.records import resolve_exercise
from app.schemas import ExerciseIn, PositiveWeight
from app.services.records import workout_details

log = logging.getLogger("app")


def _columns(conn: Connection, table: str) -> set[str]:
    return {column["name"] for column in inspect(conn).get_columns(table)}


def _upgrade_workouts(conn: Connection) -> None:
    if "version" not in _columns(conn, "workout_log"):
        conn.exec_driver_sql("ALTER TABLE workout_log ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    with Session(conn) as db:
        for row in db.scalars(select(WorkoutLog).execution_options(yield_per=100)):
            try:
                exercises = [ExerciseIn.model_validate(exercise) for exercise in row.exercises or []]
            except ValidationError as exc:
                raise ValueError(f"旧训练记录 #{row.id} 的动作数据无法迁移") from exc
            if not row.details:
                row.details = workout_details(db, row.user_id, exercises)
        db.flush()


def _upgrade_goals(conn: Connection) -> None:
    validate_target = TypeAdapter(PositiveWeight).validate_python
    with Session(conn) as db:
        for row in db.scalars(select(Preference).execution_options(yield_per=100)):
            targets = row.targets or {}
            if targets.get("weight") is not None:
                db.add(FitnessGoal(user_id=row.user_id, kind="weight", target=validate_target(targets["weight"])))
            strength = targets.get("strength") or []
            if isinstance(strength, dict):
                strength = [strength]
            if not strength and targets.get("squat") is not None:
                strength = [{"name": "深蹲", "value": targets["squat"]}]
            seen = set()
            for item in strength:
                if item.get("value") is None:
                    continue
                name = (item.get("name") or "").strip() or "深蹲"
                exercise = resolve_exercise(db, row.user_id, name)
                db.add(FitnessGoal(
                    user_id=row.user_id, kind="strength", exercise_id=exercise.id,
                    target=validate_target(item["value"]),
                    archived_at=row.updated_at if exercise.id in seen else None,
                ))
                seen.add(exercise.id)
        db.flush()


def _upgrade_food_catalog(conn: Connection) -> None:
    columns = _columns(conn, FoodCatalog.__tablename__)
    for name in ("active", "raw_ingredient"):
        if name not in columns:
            conn.exec_driver_sql(f"ALTER TABLE food_catalog ADD COLUMN {name} BOOLEAN NOT NULL DEFAULT 0")
    with Session(conn) as db:
        import_catalog(db, read_catalog(CATALOG_CSV))
        db.flush()


_STEPS = (
    ("01-workout-groups", _upgrade_workouts),
    ("02-independent-goals", _upgrade_goals),
    ("03-food-catalog", _upgrade_food_catalog),
    ("04-diet-item-snapshots", upgrade_diet_items),
)


def backup_sqlite(path: Path, reason: str) -> Path:
    path = path.resolve()
    backup = path.with_name(f"{path.name}.{reason}-{datetime.now():%Y%m%d-%H%M%S-%f}.bak")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(backup)) as target:
            source.backup(target)
            if target.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("SQLite 备份校验失败")
    return backup


def initialize_database(engine: Engine, *, backup: bool = False) -> Path | None:
    if engine.dialect.name == "postgresql":
        _initialize_postgres(engine)
        return None
    backup_path = None
    backup_checked = False
    # SQLite 的旧版事务模式不会为 DDL 自动开启事务，显式开启写事务。
    for index, (version, upgrade) in enumerate(_STEPS):
        with engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            tables = inspect(conn).get_table_names()
            applied = set()
            if "schema_migration" in tables:
                applied = set(conn.exec_driver_sql("SELECT version FROM schema_migration").scalars())
            if version in applied:
                continue
            if not backup_checked:
                backup_checked = True
                filename = engine.url.database
                if tables and backup and filename and filename != ":memory:" and not filename.startswith("file:"):
                    backup_path = backup_sqlite(Path(filename), "pre-migration")
                    log.info("SQLite 迁移前备份：%s", backup_path)
            if index == 0:
                Base.metadata.create_all(conn)
                conn.exec_driver_sql(
                    "CREATE TABLE IF NOT EXISTS schema_migration (version TEXT PRIMARY KEY, "
                    "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
                )
            upgrade(conn)
            conn.exec_driver_sql("INSERT INTO schema_migration(version) VALUES (?)", (version,))
            log.info("SQLite 迁移完成：%s", version)
    return backup_path


def _initialize_postgres(engine: Engine) -> None:
    from app.repositories.knowledge_postgres import create_indexes

    with engine.begin() as conn:
        conn.exec_driver_sql("SELECT pg_advisory_xact_lock(hashtext('fitpal-schema'))")
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pg_search")
        Base.metadata.create_all(conn)
        create_indexes(conn)
        if conn.scalar(select(FoodCatalog.id).limit(1)) is None:
            with Session(conn) as db:
                import_catalog(db, read_catalog(CATALOG_CSV))
