"""应用存储配置。切换后端时同时切换业务数据库和知识库。"""

from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import config


def create_app_engine():
    if config.STORAGE_BACKEND == "postgresql":
        if not config.DATABASE_URL:
            raise ValueError("使用 PostgreSQL 时请设置 DATABASE_URL")
        url = make_url(config.DATABASE_URL)
        if url.get_backend_name() != "postgresql":
            raise ValueError("DATABASE_URL 必须指向 PostgreSQL")
        url = url.set(drivername="postgresql+psycopg")
        return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    if config.STORAGE_BACKEND != "sqlite":
        raise ValueError(f"未知的 STORAGE_BACKEND: {config.STORAGE_BACKEND}")
    Path(config.SQLITE_PATH).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{config.SQLITE_PATH}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _) -> None:
        connection.execute("PRAGMA foreign_keys = ON").close()

    return engine


def insert_for(db: Session, model):
    """通用入口，选择当前数据库的 ON CONFLICT 语法。"""
    factory = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    return factory(model)


def begin_user_write(db: Session, user_id: int) -> None:
    """保护单个用户的目标读改写操作。"""
    connection = db.connection()
    if connection.dialect.name == "postgresql":
        db.execute(text('SELECT id FROM "user" WHERE id = :id FOR UPDATE'), {"id": user_id})
    elif not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def tracking_uri() -> str:
    if config.MLFLOW_TRACKING_URI:
        return config.MLFLOW_TRACKING_URI
    if config.STORAGE_BACKEND == "postgresql":
        url = make_url(config.DATABASE_URL)
        return url.set(drivername="postgresql+psycopg", database=f"{url.database}_mlflow").render_as_string(
            hide_password=False
        )
    return "sqlite:///mlflow.db"
