"""用户体重和力量目标。"""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import resp
from app.auth import get_current_user
from app.db import User, get_db
from app.schemas import GoalIn, GoalUpdate
from app.services import goals

router = APIRouter(prefix="/api/goals", tags=["goals"])


@router.get("")
def list_goals(
    include_archived: bool = Query(default=False, alias="includeArchived"),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    rows = goals.goal_rows(db, user.id, include_archived=include_archived)
    return resp.ok({"goals": goals.goal_progress(db, user.id, rows, date.today())})


@router.post("")
def create(body: GoalIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = goals.create_goal(db, user.id, body)
    return resp.ok(goals.goal_progress(db, user.id, [row], date.today())[0])


@router.patch("/{goal_id}")
def edit(goal_id: int, body: GoalUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = goals.edit_goal(db, user.id, goal_id, body)
    return resp.ok(goals.goal_progress(db, user.id, [row], date.today())[0])


@router.delete("/{goal_id}")
def archive(goal_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = goals.archive_goal(db, user.id, goal_id)
    return resp.ok(goals.goal_progress(db, user.id, [row], date.today())[0])
