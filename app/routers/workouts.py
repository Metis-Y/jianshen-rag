"""训练记录路由（docs/API.md 第 4 节契约）。"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app import resp
from app.auth import get_current_user
from app.db import User, WorkoutLog, get_db
from app.repositories import records as records_repo
from app.repositories.records import recorded_volume
from app.schemas import WorkoutIn
from app.services import records as record_service

router = APIRouter(prefix="/api/workouts", tags=["workouts"])


def parse_date_range(from_: str | None, to_: str | None) -> tuple[date | None, date | None]:
    """解析可选区间参数（含边界）；格式非法或 from 晚于 to 时 400。"""
    parsed: dict[str, date] = {}
    for field, raw in (("from", from_), ("to", to_)):
        if raw is None:
            continue
        try:
            parsed[field] = date.fromisoformat(raw)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{field} 参数格式非法，应为 YYYY-MM-DD") from None
    start, end = parsed.get("from"), parsed.get("to")
    if start is not None and end is not None and start > end:
        raise HTTPException(status_code=400, detail="from 不能晚于 to")
    return start, end


def _fmt_num(value: float | int) -> int | float:
    """整数训练量输出 int（如 3500），非整数保留 float（如 1812.5）。空集会得到 int 0，须兼容。"""
    if isinstance(value, int):
        return value
    return int(value) if value.is_integer() else value


def _record_out(log: WorkoutLog) -> dict:
    volume = recorded_volume(log)
    return {
        "id": log.id,
        "date": log.date.isoformat(),
        "volume": _fmt_num(volume or 0.0),
        "recordedVolume": _fmt_num(volume) if volume is not None else None,
        "exercises": log.exercises,
        "exerciseDetails": [
            {"name": exercise.name, "exerciseId": exercise.exercise_id, "groups": [
                {"weight": group.weight, "sets": group.sets, "reps": group.reps}
                for group in exercise.groups
            ]}
            for exercise in log.details
        ],
        "note": log.note,
        "version": log.version,
    }


@router.post("")
def create(
    body: WorkoutIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log = record_service.save_workout(db, user.id, body)
    return resp.ok(_record_out(log))


@router.get("")
def list_workouts(
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start, end = parse_date_range(from_, to)
    rows = records_repo.workout_rows(db, user.id, start, end)
    items = [_record_out(row) for row in rows]
    total = _fmt_num(sum(record["volume"] for record in items))
    return resp.ok({"totalVolume": total, "records": items})


@router.get("/{workout_id}")
def get_workout(
    workout_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return resp.ok(_record_out(record_service.owned_record(db, WorkoutLog, user.id, workout_id)))


@router.put("/{workout_id}")
def update_workout(
    workout_id: int,
    body: WorkoutIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if body.version is None and any(exercise.groups is not None for exercise in body.exercises):
        raise HTTPException(400, "请重新打开记录，获取当前训练版本")
    row = record_service.save_workout(db, user.id, body, record_id=workout_id)
    return resp.ok(_record_out(row))


@router.delete("/{workout_id}")
def delete_workout(
    workout_id: int,
    version: int | None = Query(default=None, ge=1),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """删除一条训练记录（仅限本人）。"""
    record_service.delete_workout(db, user.id, workout_id, version)
    return resp.ok()
