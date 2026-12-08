"""长期档案及旧版目标接口兼容。"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import resp
from app.auth import get_current_user
from app.db import Preference, User, get_db
from app.repositories import users
from app.schemas import PreferenceIn
from app.services import goals

router = APIRouter(prefix="/api/preference", tags=["preference"])


def _pref_out(db: Session, user_id: int, pref: Preference | None) -> dict:
    rows = goals.goal_rows(db, user_id)
    return {
        "goal": pref.goal if pref else None,
        "allergies": (pref.allergies or []) if pref else [],
        "targetWeight": next((row.target for row in rows if row.kind == "weight"), None),
        "strengthGoals": [
            {"name": row.exercise.name, "value": row.target} for row in rows if row.kind == "strength"
        ],
    }


@router.get("")
def get_pref(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return resp.ok(_pref_out(db, user.id, users.get_preference(db, user.id)))


@router.put("")
def put_pref(
    body: PreferenceIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    fields = body.model_fields_set
    goals.sync_goals(
        db, user.id,
        weight_provided="target_weight" in fields, target_weight=body.target_weight,
        strength_goals=(body.strength_goals or []) if "strength_goals" in fields else None,
        replace_strength=True,
    )
    pref = users.get_preference(db, user.id)
    if pref is None:  # 注册时已建行，此处兜底
        pref = Preference(user_id=user.id)
        db.add(pref)
    if "goal" in fields:
        pref.goal = body.goal
    if "allergies" in fields:
        pref.allergies = body.allergies or []
    goals.commit_goals(db)
    return resp.ok(_pref_out(db, user.id, pref))
