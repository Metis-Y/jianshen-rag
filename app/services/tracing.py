"""MLflow Tracing 装配：把 RAG 链路关键步骤标成 span，写进本地 mlflow.db。

- 在关键函数上加 @mlflow.trace 自动建 span 树（父子按调用关系自动嵌套）；
- setup() 在应用启动时调用一次：绑定 sqlite 追踪后端、开 tracing、autolog 抓 OpenAI 调用；
- 看 trace：`mlflow ui` 的 Traces 页，或 `mlflow.search_traces()`。
"""
import mlflow


def setup() -> None:
    mlflow.set_tracking_uri("sqlite:///mlflow.db")
    mlflow.set_experiment("fitpal-chat")
    try:
        mlflow.tracing.enable()
    except Exception:  # 不同小版本 API 差异，失败不阻断启动
        pass
    try:
        mlflow.openai.autolog()
    except Exception:
        pass