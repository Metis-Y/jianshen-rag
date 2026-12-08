"""MLflow Tracing 装配。"""
import mlflow

from app.storage import tracking_uri


def setup() -> None:
    mlflow.set_tracking_uri(tracking_uri())
    mlflow.set_experiment("fitpal-chat")
    try:
        mlflow.tracing.enable()
    except Exception:  # 不同小版本 API 差异，失败不阻断启动
        pass
    try:
        mlflow.openai.autolog()
    except Exception:
        pass
