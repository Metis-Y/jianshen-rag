"""把旧版仅支持公共食物的饮食明细迁移到可空营养值。"""

from sqlalchemy import inspect
from sqlalchemy.engine import Connection, Engine

from app.db import DietLogItem


def migrate_diet_items(engine: Engine) -> None:
    with engine.begin() as conn:
        # 显式开启 SQLite 写事务，确保建表、复制和删除旧表一起提交。
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        upgrade_diet_items(conn)


def upgrade_diet_items(conn: Connection) -> None:
    columns = {column["name"] for column in inspect(conn).get_columns("diet_log_item")}
    if "nutrition_source" in columns:
        return

    conn.exec_driver_sql("ALTER TABLE diet_log_item RENAME TO diet_log_item_before_nutrition_edit")
    conn.exec_driver_sql("DROP INDEX IF EXISTS ix_diet_log_item_diet_log_id")
    DietLogItem.__table__.create(conn)

    # 保留旧食物 ID、来源和每 100 克快照，并迁移实际份量的计算结果。
    conn.exec_driver_sql("""
            INSERT INTO diet_log_item (
                id, diet_log_id, food_id, food_name, grams, kcal_per_100g,
                protein_per_100g, source, kcal, protein_g, nutrition_source
            )
            SELECT id, diet_log_id, food_id, food_name, grams, kcal_per_100g,
                protein_per_100g, source, grams * kcal_per_100g / 100.0,
                grams * protein_per_100g / 100.0, 'catalog'
            FROM diet_log_item_before_nutrition_edit
    """)
    conn.exec_driver_sql("DROP TABLE diet_log_item_before_nutrition_edit")
