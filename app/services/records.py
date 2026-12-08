"""训练、体征和饮食记录的保存逻辑，供表单接口和聊天工具共用。"""

from hashlib import sha256
from typing import TypeVar

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import BodyMetric, DietLog, DietSubmission, FitnessGoal, WorkoutExercise, WorkoutLog, WorkoutSetGroup, WorkoutSubmission
from app.repositories.records import resolve_exercise
from app.schemas import DietIn, ExerciseIn, MetricIn, WorkoutIn
from app.services import nutrition
from app.storage import insert_for

Record = TypeVar("Record", WorkoutLog, BodyMetric, DietLog, FitnessGoal)


def owned_record(db: Session, model: type[Record], user_id: int, record_id: int) -> Record:
    row = db.get(model, record_id)
    if row is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    if row.user_id != user_id:
        raise HTTPException(status_code=403, detail="无权操作该记录")
    return row


def save_workout(
    db: Session, user_id: int, body: WorkoutIn, *, record_id: int | None = None
) -> WorkoutLog:
    request_id = str(body.request_id) if body.request_id and record_id is None else None
    if request_id:
        fingerprint = sha256(body.model_dump_json(exclude={"request_id", "version"}).encode("utf-8")).hexdigest()
        claimed = db.scalar(insert_for(db, WorkoutSubmission).values(
            user_id=user_id, request_id=request_id, payload_hash=fingerprint,
        ).on_conflict_do_nothing().returning(WorkoutSubmission.request_id))
        submission = db.get(WorkoutSubmission, (user_id, request_id))
        if claimed is None:
            if submission.payload_hash != fingerprint:
                raise HTTPException(409, "这次训练已记录，请在记录中编辑")
            if submission.workout_id is None:
                raise HTTPException(409, "这条训练记录已删除")
            return owned_record(db, WorkoutLog, user_id, submission.workout_id)

    if record_id is None:
        row = WorkoutLog(user_id=user_id)
        db.add(row)
    else:
        row = _lock_workout_version(db, user_id, record_id, body.version)
    row.date = body.date
    row.note = body.note
    row.details = workout_details(db, user_id, body.exercises)
    row.exercises = [
        {"name": exercise.name, **{key: value for key, value in (
            ("weight", group.weight), ("sets", group.sets), ("reps", group.reps),
        ) if value is not None}}
        for exercise in row.details
        for group in exercise.groups or [WorkoutSetGroup()]
    ]
    if request_id:
        db.flush()
        submission.workout_id = row.id
    db.commit()
    db.refresh(row)
    return row


def workout_details(db: Session, user_id: int, exercises: list[ExerciseIn]) -> list[WorkoutExercise]:
    return [
        WorkoutExercise(
            exercise_id=resolve_exercise(db, user_id, exercise.name).id,
            name=exercise.name,
            position=position,
            groups=[WorkoutSetGroup(position=i, **group.model_dump()) for i, group in enumerate(exercise.set_groups())],
        )
        for position, exercise in enumerate(exercises)
    ]


def _lock_workout_version(db: Session, user_id: int, record_id: int, version: int | None) -> WorkoutLog:
    row = owned_record(db, WorkoutLog, user_id, record_id)
    expected = version if version is not None else row.version
    changed = db.scalar(update(WorkoutLog).where(
        WorkoutLog.id == record_id, WorkoutLog.user_id == user_id, WorkoutLog.version == expected,
    ).values(version=WorkoutLog.version + 1).returning(WorkoutLog.id))
    if changed is None:
        raise HTTPException(409, "训练已在其他页面修改，请重新打开记录")
    return row


def delete_workout(db: Session, user_id: int, record_id: int, version: int | None = None) -> None:
    row = _lock_workout_version(db, user_id, record_id, version)
    db.execute(update(WorkoutSubmission).where(
        WorkoutSubmission.user_id == user_id, WorkoutSubmission.workout_id == record_id,
    ).values(workout_id=None))
    db.delete(row)
    db.commit()


def save_metric(
    db: Session, user_id: int, body: MetricIn, *, record_id: int | None = None
) -> BodyMetric:
    row = BodyMetric(user_id=user_id) if record_id is None else owned_record(db, BodyMetric, user_id, record_id)
    row.date = body.date
    row.weight = body.weight
    row.body_fat = body.body_fat
    row.sleep_hours = body.sleep_hours
    row.soreness = body.soreness
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def save_diet(
    db: Session, user_id: int, body: DietIn, *, record_id: int | None = None
) -> DietLog:
    request_id = str(body.request_id) if body.request_id and record_id is None else None
    payload_hash = _diet_payload_hash(body) if request_id else ""
    if request_id:
        previous = _diet_submission(db, user_id, request_id, payload_hash)
        if previous is not None:
            return previous
    row = DietLog(user_id=user_id) if record_id is None else owned_record(db, DietLog, user_id, record_id)
    if body.items is not None:
        existing = row.items if record_id is not None else None
        row.items = nutrition.resolve_items(db, body.items, existing)
    row.date = body.date
    row.meal = body.meal
    # 纯明细录入也生成摘要，供旧版记录列表和问答读取。
    row.content = body.content.strip() or "、".join(f"{item.food_name} {item.grams:g}克" for item in row.items)[:2000]
    if "avoid" in body.model_fields_set:
        row.avoid = body.avoid
    db.add(row)
    try:
        if request_id:
            db.flush()
            db.add(DietSubmission(user_id=user_id, request_id=request_id, diet_log_id=row.id, payload_hash=payload_hash))
        db.commit()
    except IntegrityError:
        db.rollback()
        if request_id:
            previous = _diet_submission(db, user_id, request_id, payload_hash)
            if previous is not None:
                return previous
        raise
    db.refresh(row)
    return row


def _diet_payload_hash(body: DietIn) -> str:
    # 保留旧版仅有 foodId/grams 的指纹，避免升级后已有确认请求被当成内容变更。
    exclude = {"request_id": True}
    if body.items:
        item_excludes = {}
        for index, item in enumerate(body.items):
            fields = {"kcal", "protein_g"}
            if item.item_id is None:
                fields.add("item_id")
            if item.food_id is not None:
                fields.add("name")
            item_excludes[index] = fields
        exclude["items"] = item_excludes
    return sha256(body.model_dump_json(exclude=exclude).encode("utf-8")).hexdigest()


def _diet_submission(db: Session, user_id: int, request_id: str, payload_hash: str) -> DietLog | None:
    submission = db.get(DietSubmission, (user_id, request_id))
    if submission is None:
        return None
    if submission.payload_hash != payload_hash:
        raise HTTPException(409, "这次饮食已确认，请在记录中编辑")
    if submission.diet_log_id is None:
        raise HTTPException(409, "这条饮食记录已删除")
    return owned_record(db, DietLog, user_id, submission.diet_log_id)


def delete_diet(db: Session, user_id: int, record_id: int) -> None:
    row = owned_record(db, DietLog, user_id, record_id)
    db.execute(update(DietSubmission).where(
        DietSubmission.diet_log_id == record_id, DietSubmission.user_id == user_id,
    ).values(diet_log_id=None))
    db.delete(row)
    db.commit()
