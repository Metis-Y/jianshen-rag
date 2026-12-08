"""校验并批量导入一版食物目录，已停用的条目仍保留在数据库。"""

import csv
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db import FoodCatalog
from app.storage import insert_for

CATALOG_CSV = Path(__file__).resolve().parents[1] / "material" / "food_catalog.csv"


class CatalogEntry(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    aliases: list[str]
    kcal_per_100g: float = Field(ge=0, le=900)
    protein_per_100g: float = Field(ge=0, le=100)
    source: HttpUrl
    active: bool
    raw_ingredient: bool


def read_catalog(path: Path) -> list[CatalogEntry]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = TypeAdapter(list[CatalogEntry]).validate_python([
            {**row, "aliases": [alias.strip() for alias in row["aliases"].split("|") if alias.strip()]}
            for row in csv.DictReader(file)
        ])
    enabled_names = {row.name for row in rows if row.active}
    if not rows or len({row.id for row in rows}) != len(rows):
        raise ValueError("食物库为空或包含重复 ID")
    if not enabled_names or len(enabled_names) != sum(row.active for row in rows):
        raise ValueError("食物库必须包含启用的条目，启用的食物名称不能重复")
    if any(row.active and row.raw_ingredient for row in rows):
        raise ValueError("需要换算熟重的原料不能用于新记录")
    return rows


def import_catalog(db: Session, rows: list[CatalogEntry]) -> None:
    """给调用者留出事务边界。缺失的旧条目停用，餐食明细保留保存时的快照。"""
    db.execute(update(FoodCatalog).where(FoodCatalog.active.is_(True)).values(active=False))
    statement = insert_for(db, FoodCatalog)
    db.execute(statement.on_conflict_do_update(
        index_elements=[FoodCatalog.id],
        set_={key: statement.excluded[key] for key in CatalogEntry.model_fields if key != "id"},
    ), [row.model_dump(mode="json") for row in rows])
