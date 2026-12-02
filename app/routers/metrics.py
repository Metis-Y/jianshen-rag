"""体征记录路由（docs/API.md 第 4 节契约）：最新值 + 序列 + 首末变化量。"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import resp
from app.auth import get_current_user
from app.db import BodyMetric, User, get_db
from app.repositories import records as records_repo
from app.routers.workouts import parse_date_range
from app.schemas import MetricIn
from app.services import records as record_service

router = APIRouter(prefix="/api/metrics", tags=["metrics"])


def _metric_values(row: BodyMetric) -> dict:
    return {
        "date": row.date.isoformat(),
        "weight": row.weight,
        "sleepHours": row.sleep_hours,
        "soreness": row.soreness,
    }


def _record_out(row: BodyMetric) -> dict:
    return {"id": row.id, "bodyFat": row.body_fat, **_metric_values(row)}


@router.post("")
def create(
    body: MetricIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = record_service.save_metric(db, user.id, body)
    return resp.ok({"id": row.id})


@router.get("")
def list_metrics(
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start, end = parse_date_range(from_, to)
    span = records_repo.metric_rows(db, user.id, start, end, weight_only=False)
    series = [_metric_values(row) for row in span if row.weight is not None]
    return resp.ok({
        "latest": series[-1] if series else None,
        "delta": records_repo.weight_change(span),
        "series": series,
        "records": [_record_out(row) for row in span],
    })


@router.put("/{metric_id}")
def update_metric(
    metric_id: int,
    body: MetricIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = record_service.save_metric(db, user.id, body, record_id=metric_id)
    return resp.ok(_record_out(row))


@router.delete("/{metric_id}")
def delete_metric(
    metric_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = record_service.owned_record(db, BodyMetric, user.id, metric_id)
    db.delete(row)
    db.commit()
    return resp.ok()
