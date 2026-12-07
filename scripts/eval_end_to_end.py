"""M5 端到端评估：真实问答 + LLM-as-judge 要点覆盖率（09 方案实现）。

用法（项目根目录，需服务已在线）：
    ./.venv/Scripts/python.exe scripts/eval_end_to_end.py [--limit N] [--judge-model ...]

- 前置：http://127.0.0.1:8000/docs 健康、demo 账号存在（否则先跑 seed_demo.py）
- 走真实 POST /api/chat（demo token），流式读完整回答 + citations + done 里的过程指标
- 判卷：judge 模型判断回答覆盖了题库 keyPoints 的哪几条（意思相同即算覆盖，不抠字眼）
- 答案生成和 judge 共用项目的关思考配置
- 输出：平均要点覆盖率（主指标）、按 tag、未完成清单、引用越界数、延迟/token
- 持久化：进 MLflow（单独 experiment fitpal-e2e）；落 results/e2e_<日期>_<模式>_<序号>.json/.md
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from openai import OpenAI  # noqa: E402

from app import config  # noqa: E402
from app.services.rag import _SYSTEM_PROMPT  # noqa: E402
from scripts.eval_common import load_eval_set  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_PATH = os.path.join(ROOT, "docs", "端到端题库.md")
BASE = os.getenv("EVAL_BASE_URL", "http://127.0.0.1:8000")
DEMO_USER = os.getenv("EVAL_DEMO_USER", "demo")
DEMO_PASS = os.getenv("EVAL_DEMO_PASS", "demo1234")
STREAM_TIMEOUT = 300

_JUDGE_SYSTEM = (
    "你是评估裁判。判断助手回答是否覆盖了每一条要点（意思相同即算覆盖，不抠字眼）。"
    "必须逐条判断：covered 数组的第 i 个布尔对应第 i 条要点，数组长度必须与要点条数完全一致。"
    '只输出 JSON：{"covered":[true,false,...],"notes":"一句话"}，不要输出任何其他内容。'
)


def _request(method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode("utf-8"))


def _login() -> str:
    data = _request("POST", "/api/auth/login", body={"username": DEMO_USER, "password": DEMO_PASS})
    token = (data.get("data") or {}).get("token")
    if not token:
        sys.exit(f"demo 账号登录失败：{data}")
    return token


def _stream_chat(token: str, question: str) -> tuple:
    """返回 (answer, citations, metrics, status)；status = ok / generation_failed。"""
    req = urllib.request.Request(
        BASE + "/api/chat",
        data=json.dumps({"question": question}).encode("utf-8"),
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {token}")
    answer = ""
    citations: list = []
    metrics: dict | None = None
    errored: str | None = None
    try:
        with urllib.request.urlopen(req, timeout=STREAM_TIMEOUT) as resp:
            for raw in resp:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    continue
                data = json.loads(payload)
                if isinstance(data, list):       # citations 帧
                    citations = data
                elif "delta" in data:            # message 帧
                    answer += data["delta"]
                elif "metrics" in data:          # done 帧（带过程指标）
                    metrics = data.get("metrics")
                elif "messageId" in data:        # 旧版 done 帧（无 metrics）
                    pass
                else:                            # error 帧 {"message": ...}
                    errored = data.get("message")
    except Exception as e:  # 网络/上游异常一律记为生成失败
        errored = str(e)
    if errored or not answer.strip():
        return None, citations, metrics, "generation_failed"
    return answer, citations, metrics, "ok"


def _judge(client: OpenAI, model: str, question: str, keypoints: list, answer: str):
    """判卷：返回 (covered 列表, notes, usage)；失败返回 (None, 'judge_failed', None)。

    要点逐条编号喂给 judge，并要求 covered 长度严格等于要点条数；长度/格式不符时带更正消息重试。
    """
    kps = "\n".join(f"{i + 1}. {k}" for i, k in enumerate(keypoints))
    user = (
        f"问题：{question}\n"
        f"答案要点（共 {len(keypoints)} 条）：\n{kps}\n"
        f"助手回答：\n{answer}\n\n"
        f"请判断回答是否覆盖每条要点（第 i 个布尔对应第 i 条），只输出 JSON。"
    )
    for attempt in range(3):
        try:
            kwargs = {
                "model": model,
                "messages": [
                    {"role": "system", "content": _JUDGE_SYSTEM},
                    {"role": "user", "content": user},
                ],
                "temperature": 0,
                "max_tokens": 512,
                "extra_body": config.chat_no_thinking(),
            }
            resp = client.chat.completions.create(**kwargs)
            content = (resp.choices[0].message.content or "").strip()
            if content.startswith("```"):
                content = content.strip("`")
                if content.startswith("json"):
                    content = content[4:]
                content = content.strip()
            data = json.loads(content)
            covered = data.get("covered")
            notes = str(data.get("notes", ""))
            if isinstance(covered, list) and len(covered) == len(keypoints) and all(isinstance(x, bool) for x in covered):
                u = resp.usage
                usage = (
                    {"prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens,
                     "total_tokens": u.total_tokens}
                    if u else None
                )
                return covered, notes, usage
            user += f"\n（更正：要点共 {len(keypoints)} 条，covered 必须是 {len(keypoints)} 个 true/false）"
        except Exception:
            user += f"\n（更正：只输出合法 JSON，covered 恰好 {len(keypoints)} 个 true/false）"
    return None, "judge_failed", None


def _conversation_ids(token: str) -> list:
    ids: list = []
    page = 1
    while True:
        data = _request("GET", f"/api/conversations?page={page}&size=100", token=token)
        lst = (data.get("data") or {}).get("list") or []
        if not lst:
            break
        ids += [c["id"] for c in lst]
        if len(lst) < 100:
            break
        page += 1
    return ids


def _cleanup(token: str, keep_max_id: int) -> int:
    deleted = 0
    for cid in _conversation_ids(token):
        if cid > keep_max_id:
            _request("DELETE", f"/api/conversations/{cid}", token=token)
            deleted += 1
    return deleted


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    parser.add_argument("--judge-model", default=None, help="判卷模型（默认=CHAT_MODEL）")
    parser.add_argument("--interval", type=float, default=0.0, help="每题间隔秒数（防 API 限流）")
    args = parser.parse_args()

    try:
        urllib.request.urlopen(BASE + "/docs", timeout=10)
    except Exception:
        sys.exit(f"服务未在线（{BASE}/docs 打不开），请先启动 uvicorn")

    items = load_eval_set(EVAL_PATH)
    if args.limit:
        items = items[: args.limit]

    token = _login()
    judge_model = args.judge_model or config.CHAT_MODEL
    judge_client = OpenAI(api_key=config.CHAT_API_KEY, base_url=config.CHAT_BASE_URL)
    mode = "agent" if config.AGENT_MODE else "rag"

    max_id = max(_conversation_ids(token), default=0)
    print(f"CHAT_MODEL={config.CHAT_MODEL}  JUDGE_MODEL={judge_model}  mode={mode}  题数={len(items)}")

    total_covered = 0
    total_kp = 0
    by_tag: dict = {}
    failed: list = []
    detail: list = []
    acc = {"latency": 0.0, "first_token": 0.0, "prompt": 0, "completion": 0,
           "judge_prompt": 0, "judge_completion": 0, "hallucinated": 0, "n_metrics": 0}

    for item in items:
        if args.interval:
            time.sleep(args.interval)
        q = item["question"]
        tag = item.get("tag", "未分类")
        kps = item.get("keyPoints") or []
        stat = by_tag.setdefault(tag, {"covered": 0, "kp": 0, "answered": 0})

        answer, citations, metrics, status = _stream_chat(token, q)
        rec = {"question": q, "tag": tag, "keyPoints": kps, "status": status, "answer": answer}
        if metrics:
            rec["metrics"] = metrics
            acc["latency"] += metrics.get("latency_ms") or 0
            acc["first_token"] += metrics.get("first_token_ms") or 0
            u = metrics.get("usage") or {}
            acc["prompt"] += u.get("prompt_tokens") or 0
            acc["completion"] += u.get("completion_tokens") or 0
            acc["n_metrics"] += 1
        if status != "ok":
            failed.append({"question": q, "tag": tag, "reason": status})
            detail.append(rec)
            continue

        # 引用一致性：正文 [n] 越界（引用了不存在的编号）
        refs = [int(x) for x in re.findall(r"\[(\d+)\]", answer or "")]
        hallucinated = sum(1 for n in refs if not (1 <= n <= len(citations)))
        rec["citations_count"] = len(citations)
        rec["ref_count"] = len(refs)
        rec["hallucinated_refs"] = hallucinated
        acc["hallucinated"] += hallucinated

        covered, notes, judge_usage = _judge(judge_client, judge_model, q, kps, answer)
        rec["notes"] = notes
        if covered is None:
            failed.append({"question": q, "tag": tag, "reason": "judge_failed"})
            detail.append(rec)
            continue
        if judge_usage:
            acc["judge_prompt"] += judge_usage.get("prompt_tokens") or 0
            acc["judge_completion"] += judge_usage.get("completion_tokens") or 0

        covered_count = sum(1 for c in covered if c)
        stat["answered"] += 1
        stat["covered"] += covered_count
        stat["kp"] += len(kps)
        total_covered += covered_count
        total_kp += len(kps)
        rec["covered"] = covered
        rec["coverage"] = round(covered_count / len(kps), 2) if kps else None
        detail.append(rec)

    cleaned = _cleanup(token, max_id)

    avg_coverage = total_covered / total_kp if total_kp else None
    gen_failed = sum(1 for f in failed if f["reason"] == "generation_failed")
    judge_failed = sum(1 for f in failed if f["reason"] == "judge_failed")

    n_m = acc["n_metrics"]
    report = {
        "avg_coverage": round(avg_coverage, 4) if avg_coverage is not None else None,
        "gen_failed": gen_failed,
        "judge_failed": judge_failed,
        "hallucinated_refs": acc["hallucinated"],
        "avg_latency_ms": round(acc["latency"] / n_m) if n_m else None,
        "avg_first_token_ms": round(acc["first_token"] / n_m) if n_m else None,
        "total_prompt_tokens": acc["prompt"] + acc["judge_prompt"],
        "total_completion_tokens": acc["completion"] + acc["judge_completion"],
    }

    if avg_coverage is not None:
        print(f"\n平均要点覆盖率：{total_covered}/{total_kp} = {avg_coverage:.0%}")
    else:
        print("\n平均要点覆盖率：无有效题（全部生成失败/判卷失败）")
    print(f"引用越界总数：{acc['hallucinated']}")
    if n_m:
        print(f"平均延迟 {report['avg_latency_ms']}ms · 首token {report['avg_first_token_ms']}ms")
        print(f"累计 token：prompt {report['total_prompt_tokens']} · completion {report['total_completion_tokens']}")
    print("\n按题型：")
    for tag, stat in by_tag.items():
        cov = f"{stat['covered']}/{stat['kp']}" if stat["kp"] else "0/0"
        print(f"  [{tag}] 覆盖 {cov}（有效 {stat['answered']} 题）")
    print(f"\n未完成 {len(failed)} 题：")
    for f_ in failed:
        print(f"  [{f_['tag']}] {f_['reason']}: {f_['question']}")
    print(f"\n已清理新增 demo 会话 {cleaned} 个")

    # ---- 持久化 ----
    res_dir = os.path.join(ROOT, "results")
    os.makedirs(res_dir, exist_ok=True)
    date = dt.date.today().isoformat()
    seq = 1
    for name in os.listdir(res_dir):
        if name.startswith(f"e2e_{date}_{mode}_") and name.endswith(".json"):
            seq += 1

    json_path = os.path.join(res_dir, f"e2e_{date}_{mode}_{seq}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "date": date,
                "mode": mode,
                "chat_model": config.CHAT_MODEL,
                "judge_model": judge_model,
                "summary": report,
                "items": detail,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    print(f"逐题结果已写入 {json_path}")

    md_path = os.path.join(res_dir, f"e2e_{date}_{mode}_{seq}.md")
    md = []
    md.append(f"# 端到端评估 · {date} · {mode}")
    thinking = "disabled" if config.chat_no_thinking() is not None else "provider_default"
    md.append(f"- 答题：{config.CHAT_MODEL} · 判卷：{judge_model} · 思考：{thinking}")
    if avg_coverage is not None:
        md.append(f"- 平均要点覆盖率：{total_covered}/{total_kp} = {avg_coverage:.0%}")
    md.append(f"- 引用越界：{acc['hallucinated']} 处 | 平均延迟 {report['avg_latency_ms']}ms | 首token {report['avg_first_token_ms']}ms")
    md.append(f"- 累计 token：prompt {report['total_prompt_tokens']} · completion {report['total_completion_tokens']}")
    md.append("\n## 按题型")
    for tag, stat in by_tag.items():
        cov = f"{stat['covered']}/{stat['kp']}" if stat["kp"] else "0/0"
        md.append(f"- {tag}：{cov}（有效 {stat['answered']} 题）")
    md.append("\n## 逐题")
    for rec in detail:
        md.append(f"\n### {rec['question']}")
        md.append(f"- 题型：{rec['tag']}")
        if "covered" not in rec:
            md.append(f"- 状态：{rec.get('status')}" + ("（判卷失败）" if rec.get("status") == "judge_failed" else ""))
            continue
        kps = rec.get("keyPoints") or []
        covered = rec.get("covered") or []
        missed = [kps[i] for i, c in enumerate(covered) if not c]
        md.append(f"- 要点：{'；'.join(kps)}")
        md.append(f"- 覆盖：{'、'.join('√' if c else '×' for c in covered)}")
        if missed:
            md.append(f"- 未覆盖：{'；'.join(missed)}")
        if rec.get("notes"):
            md.append(f"- 判官说明：{rec['notes']}")
        if rec.get("answer"):
            md.append("- 回答：")
            md.append("```")
            md.append(rec["answer"])
            md.append("```")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    print(f"人读报告：{md_path}")

    # ---- MLflow（单独 experiment fitpal-e2e）----
    try:
        from scripts import eval_tracking

        eval_tracking.init_tracking(experiment="fitpal-e2e")
        prompt_hash = hashlib.sha256(_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:12]
        eval_tracking.log_run(
            run_name=f"e2e-{mode}-{dt.datetime.now().strftime('%H%M%S')}",
            params={
                "task": "e2e",
                "mode": mode,
                "chat_model": config.CHAT_MODEL,
                "judge_model": judge_model,
                "thinking": thinking,
                "git_commit": eval_tracking.git_commit(),
                "qa_hash": eval_tracking.file_sha256(EVAL_PATH),
                "prompt_hash": prompt_hash,
            },
            metrics={
                "avg_coverage": report["avg_coverage"] or 0.0,
                "gen_failed": gen_failed,
                "judge_failed": judge_failed,
                "hallucinated_refs": acc["hallucinated"],
                "avg_latency_ms": report["avg_latency_ms"] or 0.0,
                "avg_first_token_ms": report["avg_first_token_ms"] or 0.0,
                "total_prompt_tokens": report["total_prompt_tokens"],
                "total_completion_tokens": report["total_completion_tokens"],
            },
            tags={"task": "e2e", "mode": mode, "date": date},
            artifact_path=json_path,
        )
        print("MLflow run 已记录（fitpal-e2e）")
    except Exception as e:
        print(f"MLflow 记录失败（不影响评测）：{e}")


if __name__ == "__main__":
    main()
