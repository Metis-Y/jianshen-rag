"""批量替换数据库中的食物目录。默认只检查 CSV，--apply 启用新目录。"""

import argparse
from pathlib import Path

from sqlalchemy.orm import Session

from app.db import engine
from app.food_catalog import CATALOG_CSV, import_catalog, read_catalog
from app.migrations import backup_sqlite, initialize_database


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", nargs="?", type=Path, default=CATALOG_CSV)
    parser.add_argument("--apply", action="store_true", help="在事务中导入并启用新目录")
    args = parser.parse_args()
    rows = read_catalog(args.csv)
    print(f"CSV 校验通过，{sum(row.active for row in rows)} 项启用，共 {len(rows)} 项")
    if args.apply:
        initialize_database(engine, backup=True)
        with engine.begin() as conn:
            if conn.dialect.name == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                backup = backup_sqlite(Path(engine.url.database), "pre-catalog-import")
            else:
                conn.exec_driver_sql("SELECT pg_advisory_xact_lock(hashtext('fitpal-food-catalog'))")
                backup = None
            with Session(conn) as db:
                import_catalog(db, rows)
        print(f"导入完成。备份位于 {backup}" if backup else "导入完成。")


if __name__ == "__main__":
    main()
