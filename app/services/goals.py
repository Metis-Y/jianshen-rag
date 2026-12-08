"""独立目标的保存、归档和进度，供记录页、兼容接口和 Agent 共用。"""

from datetime import date, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import FitnessGoal
from app.repositories import records
from app.schemas import GoalDirection, GoalIn, GoalUpdate, StrengthGoalIn
from app.services.records import owned_record
from app.storage import begin_user_write


def goal_rows(db: Session, user_id: int, *, include_archived: bool = False) -> list[FitnessGoal]:
    stmt = select(FitnessGoal).where(FitnessGoal.user_id == user_id)
    if not include_archived:
        stmt = stmt.where(FitnessGoal.archived_at.is_(None))
    return list(db.scalars(stmt.order_by(FitnessGoal.kind.desc(), FitnessGoal.id)))


def commit_goals(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if name in ("uq_goal_weight_active", "uq_goal_strength_active") or (
            "UNIQUE constraint failed: fitness_goal.user_id" in str(exc.orig)
        ):
            raise HTTPException(409, "已有同类目标，请编辑或归档原目标") from exc
        raise


def create_goal(db: Session, user_id: int, body: GoalIn) -> FitnessGoal:
    begin_user_write(db, user_id)
    exercise = records.resolve_exercise(db, user_id, body.exercise_name) if body.exercise_name else None
    row = FitnessGoal(user_id=user_id, kind=body.kind, target=body.target,
                      direction=body.direction, exercise=exercise)
    db.add(row)
    commit_goals(db)
    return row


def edit_goal(db: Session, user_id: int, goal_id: int, body: GoalUpdate) -> FitnessGoal:
    begin_user_write(db, user_id)
    row = owned_record(db, FitnessGoal, user_id, goal_id)
    if row.archived_at is not None:
        raise HTTPException(409, "目标已归档")
    fields = body.model_fields_set
    if "target" in fields:
        if body.target is None:
            raise HTTPException(400, "请填写目标重量")
        row.target = body.target
    if "direction" in fields:
        if row.kind != "weight" or body.direction is None:
            raise HTTPException(400, "体重目标需要有效的达标方向")
        row.direction = body.direction
    if "exercise_name" in fields:
        if row.kind != "strength" or body.exercise_name is None:
            raise HTTPException(400, "力量目标需要填写动作名")
        row.exercise = records.resolve_exercise(db, user_id, body.exercise_name)
    commit_goals(db)
    return row


def archive_goal(db: Session, user_id: int, goal_id: int) -> FitnessGoal:
    begin_user_write(db, user_id)
    row = owned_record(db, FitnessGoal, user_id, goal_id)
    if row.archived_at is None:
        row.archived_at = datetime.now()
    commit_goals(db)
    return row


def sync_goals(
    db: Session, user_id: int, *,
    weight_provided: bool = False, target_weight: float | None = None, direction: GoalDirection | None = None,
    strength_goals: list[StrengthGoalIn] | None = None, replace_strength: bool = False,
    require_weight_direction: bool = False,
) -> None:
    """旧表单可显式替换力量目标列表，Agent 按动作逐项更新。调用者提交事务。"""
    begin_user_write(db, user_id)
    current = goal_rows(db, user_id)
    weight = next((row for row in current if row.kind == "weight"), None)
    if weight_provided:
        if target_weight is None:
            if weight:
                weight.archived_at = datetime.now()
        else:
            direction = direction or (weight.direction if weight else None)
            if require_weight_direction and direction is None:
                raise HTTPException(400, "请确认目标体重是达到或低于，还是达到或高于该数值")
            if weight is None:
                weight = FitnessGoal(user_id=user_id, kind="weight")
                db.add(weight)
            weight.target = target_weight
            weight.direction = direction
    elif direction is not None:
        if weight is None:
            raise HTTPException(400, "请先设置目标体重")
        weight.direction = direction

    if strength_goals is not None:
        strength = {row.exercise_id: row for row in current if row.kind == "strength"}
        incoming = {}
        for goal in strength_goals:
            exercise = records.resolve_exercise(db, user_id, goal.name)
            if exercise.id in incoming:
                raise HTTPException(400, "同一动作只能提交一个力量目标")
            incoming[exercise.id] = goal.value
        if replace_strength:
            for exercise_id in strength.keys() - incoming.keys():
                strength[exercise_id].archived_at = datetime.now()
        for exercise_id, target in incoming.items():
            row = strength.get(exercise_id)
            if row is None:
                row = FitnessGoal(user_id=user_id, kind="strength", exercise_id=exercise_id)
                db.add(row)
            row.target = target


def goal_progress(db: Session, user_id: int, rows: list[FitnessGoal], today: date) -> list[dict]:
    active = [row for row in rows if row.archived_at is None]
    metric = records.latest_weight_metric(db, user_id, today) if any(row.kind == "weight" for row in active) else None
    maxima = records.max_weights(db, user_id, today, {row.exercise_id for row in active if row.exercise_id is not None})
    result = []
    for row in rows:
        value = (metric.weight if metric else None) if row.kind == "weight" else maxima.get(row.exercise_id)
        if row.archived_at is not None:
            status, value = "archived", None
        elif row.kind == "weight" and row.direction is None:
            status = "needs_direction"
        elif value is not None and (value <= row.target if row.direction == "at_most" else value >= row.target):
            status = "achieved"
        else:
            status = "active"
        if value is None:
            remaining = None
        elif row.kind == "weight" and row.direction is None:
            remaining = round(abs(value - row.target), 2)
        else:
            difference = value - row.target if row.direction == "at_most" else row.target - value
            remaining = round(max(0.0, difference), 2)
        result.append({
            "id": row.id, "kind": row.kind, "target": row.target, "direction": row.direction,
            "exerciseId": row.exercise_id, "exerciseName": row.exercise.name if row.exercise else None,
            "status": status, "current": value, "remaining": remaining,
            "archivedAt": row.archived_at.isoformat() if row.archived_at else None,
        })
    return result


def archive_named_goal(db: Session, user_id: int, kind: str, exercise_name: str | None) -> None:
    begin_user_write(db, user_id)
    key = records.normalize_exercise(exercise_name) if exercise_name else None
    for row in goal_rows(db, user_id):
        if row.kind == kind and (kind == "weight" or row.exercise.key == key):
            archive_goal(db, user_id, row.id)
            return
    raise HTTPException(404, "没有找到对应的未归档目标")
