"""训练/体征/饮食记录数据访问 + 训练量口径。"""
from datetime import date
from unicodedata import normalize

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import BodyMetric, DietLog, Exercise, WorkoutExercise, WorkoutLog, WorkoutSetGroup
from app.storage import insert_for


def recorded_volume(workout: WorkoutLog) -> float | None:
    """负重总量 = Σ weight×sets×reps。缺少完整组次时返回 None。"""
    total = None
    for exercise in workout.details:
        for group in exercise.groups:
            if group.weight is not None and group.sets is not None and group.reps is not None:
                total = (total or 0.0) + group.weight * group.sets * group.reps
    return total


def normalize_exercise(name: str) -> str:
    return normalize("NFKC", name).strip().casefold()


def resolve_exercise(db: Session, user_id: int, name: str) -> Exercise:
    key = normalize_exercise(name)
    db.execute(insert_for(db, Exercise).values(user_id=user_id, key=key, name=name)
               .on_conflict_do_nothing(index_elements=["user_id", "key"]))
    return db.scalars(select(Exercise).where(Exercise.user_id == user_id, Exercise.key == key)).one()


def max_weights(db: Session, user_id: int, end: date, exercise_ids: set[int]) -> dict[int, float]:
    if not exercise_ids:
        return {}
    rows = db.execute(
        select(WorkoutExercise.exercise_id, func.max(WorkoutSetGroup.weight))
        .join(WorkoutLog, WorkoutLog.id == WorkoutExercise.workout_id)
        .join(WorkoutSetGroup, WorkoutSetGroup.workout_exercise_id == WorkoutExercise.id)
        .where(WorkoutLog.user_id == user_id, WorkoutLog.date <= end,
               WorkoutExercise.exercise_id.in_(exercise_ids), WorkoutSetGroup.weight.is_not(None))
        .group_by(WorkoutExercise.exercise_id)
    )
    return {exercise_id: weight for exercise_id, weight in rows}


def workout_rows(
    db: Session, user_id: int, start: date | None = None, end: date | None = None, *, limit: int | None = None,
) -> list[WorkoutLog]:
    stmt = select(WorkoutLog).where(WorkoutLog.user_id == user_id)
    if start is not None:
        stmt = stmt.where(WorkoutLog.date >= start)
    if end is not None:
        stmt = stmt.where(WorkoutLog.date <= end)
    stmt = stmt.order_by(WorkoutLog.date.desc(), WorkoutLog.id.desc())
    return db.scalars(stmt.limit(limit)).all()


def metric_rows(
    db: Session,
    user_id: int,
    start: date | None = None,
    end: date | None = None,
    *,
    weight_only: bool = True,
) -> list[BodyMetric]:
    """按日期和记录 ID 升序读取，可选只返回含体重的记录。"""
    stmt = select(BodyMetric).where(BodyMetric.user_id == user_id)
    if weight_only:
        stmt = stmt.where(BodyMetric.weight.is_not(None))
    if start is not None:
        stmt = stmt.where(BodyMetric.date >= start)
    if end is not None:
        stmt = stmt.where(BodyMetric.date <= end)
    return db.scalars(stmt.order_by(BodyMetric.date.asc(), BodyMetric.id.asc())).all()


def weight_change(rows: list[BodyMetric]) -> float | None:
    """按已排序的记录计算区间首末称重差。"""
    weights = [row.weight for row in rows if row.weight is not None]
    return round(weights[-1] - weights[0], 1) if len(weights) >= 2 else None


def any_metric(db: Session, user_id: int) -> bool:
    return db.scalar(select(BodyMetric.id).where(BodyMetric.user_id == user_id).limit(1)) is not None


def any_diet(db: Session, user_id: int) -> bool:
    return db.scalar(select(DietLog.id).where(DietLog.user_id == user_id).limit(1)) is not None


def latest_weight_metric(db: Session, user_id: int, end: date) -> BodyMetric | None:
    return db.scalar(
        select(BodyMetric)
        .where(BodyMetric.user_id == user_id, BodyMetric.weight.is_not(None), BodyMetric.date <= end)
        .order_by(BodyMetric.date.desc(), BodyMetric.id.desc())
        .limit(1)
    )


def latest_soreness_metric(db: Session, user_id: int, end: date) -> BodyMetric | None:
    return db.scalar(
        select(BodyMetric)
        .where(BodyMetric.user_id == user_id, BodyMetric.soreness.is_not(None), BodyMetric.date <= end)
        .order_by(BodyMetric.date.desc(), BodyMetric.id.desc())
        .limit(1)
    )


def diet_rows(
    db: Session, user_id: int, start: date | None = None, end: date | None = None
) -> list[DietLog]:
    stmt = select(DietLog).where(DietLog.user_id == user_id)
    if start is not None:
        stmt = stmt.where(DietLog.date >= start)
    if end is not None:
        stmt = stmt.where(DietLog.date <= end)
    return db.scalars(stmt.order_by(DietLog.date.desc(), DietLog.id.desc())).all()
