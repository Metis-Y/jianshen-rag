"""训练/体征/饮食记录数据访问 + 训练量口径。"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import BodyMetric, DietLog, WorkoutLog


def exercise_volume(exercises: list) -> float:
    """兼容记录接口的数值返回，快速记录的训练量为 0。"""
    return recorded_volume(exercises) or 0.0


def recorded_volume(exercises: list) -> float | None:
    """负重总量 = Σ weight×sets×reps；没有完整的动作数据时返回 None。"""
    total = None
    for item in exercises or []:
        weight, sets, reps = item.get("weight"), item.get("sets"), item.get("reps")
        if weight is None or sets is None or reps is None:
            continue
        total = (total or 0.0) + float(weight) * int(sets) * int(reps)
    return total


# 动作名对齐：目标动作与记录动作默认"完全相等"才算同一动作。
# 不再用"名字包含"猜（会误算，"深蹲"会命中"保加利亚深蹲"并取错重量）。
# 如需把常见写法视作同一动作，在 _EXERCISE_ALIASES 逐条登记（宁缺毋滥：
# 错登一条 = 又引入一次误匹配）。表为空即纯精确匹配。
_EXERCISE_ALIASES: dict[str, str] = {}


def normalize_exercise(name: str | None) -> str:
    """动作名归一：去首尾空白，再查别名表（表为空则等价纯精确匹配）。"""
    n = (name or "").strip()
    return _EXERCISE_ALIASES.get(n, n)


def same_exercise(a: str | None, b: str | None) -> bool:
    """两个动作名是否同一动作：归一后完全相等才算，宁可漏报、不误报。"""
    return normalize_exercise(a) == normalize_exercise(b)


def workout_rows(
    db: Session, user_id: int, start: date | None = None, end: date | None = None
) -> list[WorkoutLog]:
    stmt = select(WorkoutLog).where(WorkoutLog.user_id == user_id)
    if start is not None:
        stmt = stmt.where(WorkoutLog.date >= start)
    if end is not None:
        stmt = stmt.where(WorkoutLog.date <= end)
    return db.scalars(stmt.order_by(WorkoutLog.date.desc(), WorkoutLog.id.desc())).all()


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
