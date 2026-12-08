"""把评测配置、指标和逐题产物保存到项目的 MLflow 后端。"""
import hashlib
import os
import subprocess

import mlflow

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPERIMENT = "fitpal-eval"


def init_tracking(experiment: str = EXPERIMENT) -> None:
    from app.storage import tracking_uri

    mlflow.set_tracking_uri(tracking_uri())
    mlflow.set_experiment(experiment)


def git_commit() -> str:
    """当前 git 短 commit（非 git 环境或失败时返回空串）。"""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL
        )
        return out.decode("utf-8").strip()
    except Exception:
        return ""


def file_sha256(path: str) -> str:
    """文件内容 sha256 前 12 位，用作题库 / 语料清单的版本指纹。"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(65536), b""):
                h.update(block)
        return h.hexdigest()[:12]
    except OSError:
        return ""


def log_run(run_name: str, params: dict, metrics: dict, tags: dict, artifact_path: str):
    """开始一次 run → log 参数/指标/标签/产物 → end（异常也保证 end 并上抛）。"""
    run = mlflow.start_run(run_name=run_name)
    try:
        if params:
            mlflow.log_params(params)
        if metrics:
            mlflow.log_metrics(metrics)
        if tags:
            mlflow.set_tags(tags)
        if artifact_path and os.path.exists(artifact_path):
            mlflow.log_artifact(artifact_path)
    finally:
        mlflow.end_run()
    return run
