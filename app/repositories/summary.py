"""首页和问答的训练、体重与恢复数据聚合。"""
import datetime as dt

import mlflow
from sqlalchemy.orm import Session

from app.db import WorkoutLog
from app.repositories import records, users


def fmt_num(value: float, digits: int = 1) -> int | float:
    rounded = round(float(value), digits)
    return int(rounded) if rounded.is_integer() else rounded


def _training_period(rows: list[WorkoutLog], start: dt.date, end: dt.date) -> dict:
    sessions = [row for row in rows if start <= row.date <= end]
    volumes = [records.recorded_volume(row.exercises) for row in sessions]
    measured = [volume for volume in volumes if volume is not None]
    return {
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "sessions": len(sessions),
        "sessionsWithVolume": len(measured),
        "volume": fmt_num(sum(measured), digits=2) if measured else None,
    }


def progress_summary(db: Session, user_id: int, today: dt.date) -> dict:
    """固定以 today 为截止日，首页和问答共用日期区间及统计口径。"""
    since30 = today - dt.timedelta(days=29)
    since7 = today - dt.timedelta(days=6)
    since14 = today - dt.timedelta(days=13)
    workouts = records.workout_rows(db, user_id, start=since30, end=today)
    recent7 = _training_period(workouts, since7, today)
    previous7 = _training_period(workouts, since14, since7 - dt.timedelta(days=1))
    volume_delta = None
    if recent7["volume"] is not None and previous7["volume"] is not None:
        volume_delta = fmt_num(recent7["volume"] - previous7["volume"], digits=2)

    metrics = records.metric_rows(db, user_id, since30, today, weight_only=False)
    weights = [row for row in metrics if row.weight is not None]
    latest_weight = weights[-1] if weights else records.latest_weight_metric(db, user_id, today)
    # 查询按日期和 ID 升序，同一天有多条睡眠时保留最后一次有值的记录。
    sleep_by_day = {
        row.date: row.sleep_hours
        for row in metrics
        if row.date >= since7 and row.sleep_hours is not None
    }
    sleep_days = len(sleep_by_day)
    soreness = records.latest_soreness_metric(db, user_id, today)

    return {
        "training": {
            "recent7": recent7,
            "previous7": previous7,
            "recent30": _training_period(workouts, since30, today),
            "sessionsDelta": recent7["sessions"] - previous7["sessions"],
            "volumeDelta": volume_delta,
        },
        "weight": {
            "latest": {"value": latest_weight.weight, "date": latest_weight.date.isoformat()}
            if latest_weight else None,
            "recordedDays": len({row.date for row in weights}),
            "firstDate": weights[0].date.isoformat() if weights else None,
            "lastDate": weights[-1].date.isoformat() if weights else None,
            "delta": records.weight_change(weights),
        },
        "recovery": {
            "sleep": {
                "averageHours": round(sum(sleep_by_day.values()) / sleep_days, 1) if sleep_days else None,
                "recordedDays": sleep_days,
                "latestDate": max(sleep_by_day).isoformat() if sleep_days else None,
            },
            "soreness": {"value": soreness.soreness, "date": soreness.date.isoformat()} if soreness else None,
        },
    }


@mlflow.trace(name="summarize")
def summarize(db: Session, user_id: int) -> dict:
    """聚合用户真实数据：训练量/体重/恢复/目标进度，返回快照字典。"""
    today = dt.date.today()
    since7 = today - dt.timedelta(days=6)
    progress = progress_summary(db, user_id, today)

    diets7 = records.diet_rows(db, user_id, start=since7)
    recent_diets = (
        [f"{d.date.month}-{d.date.day} {d.meal or '饮食'}：{d.content}" for d in reversed(diets7)]
        or None
    )
    has_any_diet = records.any_diet(db, user_id)

    pref = users.get_preference(db, user_id)
    targets = (pref.targets or {}) if pref else {}

    all_rows = records.workout_rows(db, user_id, end=today)
    recent_sessions = [
        {"date": row.date.isoformat(), "volume": records.recorded_volume(row.exercises)}
        for row in reversed(all_rows[:3])
    ]

    # 力量目标进度：每条目标按动作名匹配最好成绩（兼容旧单目标/squat 格式）
    strength_goals = targets.get("strength") or []
    if isinstance(strength_goals, dict):
        strength_goals = [strength_goals]
    if not strength_goals and targets.get("squat") is not None:
        strength_goals = [{"name": "深蹲", "value": targets.get("squat")}]
    if not strength_goals:
        strength_goals = [{"name": "深蹲", "value": None}]  # 无目标时仅展示最好成绩
    goal_progress: list[dict] = []
    for g in strength_goals:
        name = (str(g.get("name") or "深蹲")).strip() or "深蹲"
        value = g.get("value")
        mx: float | None = None
        for w in all_rows:
            for ex in w.exercises or []:
                if (
                    isinstance(ex, dict)
                    and ex.get("weight") is not None
                    and records.same_exercise(name, ex.get("name"))
                ):
                    mx = max(mx or 0.0, float(ex["weight"]))
        goal_progress.append({"name": name, "value": value, "max": mx})

    return {
        "progress": progress,
        "recent_sessions": recent_sessions,
        "has_any_workout": bool(all_rows),
        "has_any_metric": records.any_metric(db, user_id),
        "goal": pref.goal if pref else None,
        "allergies": pref.allergies if pref and pref.allergies else [],
        "recent_diets": recent_diets,
        "has_any_diet": has_any_diet,
        "target_weight": targets.get("weight"),
        "goal_progress": goal_progress,
    }
