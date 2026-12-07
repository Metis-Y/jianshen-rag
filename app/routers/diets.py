"""饮食记录路由（docs/API.md 第 4 节契约）。"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import resp
from app.auth import get_current_user
from app.db import DietLog, User, get_db
from app.repositories import records as records_repo
from app.routers.workouts import parse_date_range
from app.schemas import DietIn, DietPreviewIn
from app.services import nutrition, records as record_service

router = APIRouter(prefix="/api/diets", tags=["diets"])


def _record_out(row: DietLog) -> dict:
    return {
        "id": row.id,
        "date": row.date.isoformat(),
        "meal": row.meal,
        "content": row.content,
        "avoid": row.avoid or [],
        "items": [nutrition.item_out(item) for item in row.items],
        "nutrition": nutrition.totals(row.items),
        "itemsMissingNutrition": nutrition.missing_items(row.items),
    }


@router.post("")
def create(
    body: DietIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = record_service.save_diet(db, user.id, body)
    return resp.ok({
        "id": row.id, "nutrition": nutrition.totals(row.items), "itemsMissingNutrition": nutrition.missing_items(row.items),
    })


@router.get("/foods")
def list_foods(_: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return resp.ok({"foods": [nutrition.food_out(food) for food in nutrition.catalog_rows(db)]})


@router.post("/preview")
def preview_diet(body: DietPreviewIn, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return resp.ok(nutrition.preview_meal(db, body))


@router.get("")
def list_diets(
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start, end = parse_date_range(from_, to)
    rows = records_repo.diet_rows(db, user.id, start, end)
    return resp.ok({"records": [_record_out(row) for row in rows], "nutritionByDate": nutrition.nutrition_by_date(rows)})


@router.put("/{diet_id}")
def update_diet(
    diet_id: int,
    body: DietIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = record_service.save_diet(db, user.id, body, record_id=diet_id)
    return resp.ok(_record_out(row))


@router.delete("/{diet_id}")
def delete_diet(
    diet_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """删除一条饮食记录（仅限本人）。"""
    record_service.delete_diet(db, user.id, diet_id)
    return resp.ok()
