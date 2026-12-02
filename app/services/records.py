"""训练、体征和饮食记录的保存逻辑，供表单接口和聊天工具共用。"""

from hashlib import sha256
from typing import TypeVar

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import BodyMetric, DietLog, DietSubmission, WorkoutLog
from app.schemas import DietIn, MetricIn, WorkoutIn
from app.services import nutrition

Record = TypeVar("Record", WorkoutLog, BodyMetric, DietLog)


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
    row = WorkoutLog(user_id=user_id) if record_id is None else owned_record(db, WorkoutLog, user_id, record_id)
    row.date = body.date
    row.exercises = [exercise.model_dump(exclude_none=True) for exercise in body.exercises]
    row.note = body.note
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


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
    payload_hash = sha256(body.model_dump_json(exclude={"request_id"}).encode("utf-8")).hexdigest()
    if request_id:
        previous = _diet_submission(db, user_id, request_id, payload_hash)
        if previous is not None:
            return previous
    row = DietLog(user_id=user_id) if record_id is None else owned_record(db, DietLog, user_id, record_id)
    if body.items is not None:
        requested = [(item.food_id, item.grams) for item in body.items]
        if requested != [(item.food_id, item.grams) for item in row.items]:
            row.items = nutrition.resolve_items(db, body.items)
    row.date = body.date
    row.meal = body.meal
    row.content = body.content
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
