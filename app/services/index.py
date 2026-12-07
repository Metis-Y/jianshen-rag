"""Chroma 向量索引（D3/D4）：文档碎片 入索引 / 出索引 / 检索。

集合 `kb_main` 在模块导入（应用启动）时 get_or_create，索引结构用 Chroma 默认 HNSW；
embedding 走 OpenAI 兼容接口（config.EMBEDDING_*），向量为单精度维度序列，
Chroma 只存向量 + 明文 + metadata（值仅 str/int，不含 None）。
"""
import json
import logging
import urllib.request

import chromadb
import mlflow
from chromadb.config import Settings
from openai import OpenAI

from app import config

log = logging.getLogger("app")

_COLLECTION_NAME = "kb_main"
_EMBED_BATCH = 32          # embedding 请求批量上限兜底（硅基流动等平台的稳定批量）
_META_TEXT_MAX = 200       # 元数据文本截断，避免超长文件名/来源撑爆 Chroma 元数据

# 本地持久化向量库客户端：数据以目录形式落盘在 CHROMA_DB_PATH，重启后自动恢复
# Settings(anonymized_telemetry=False)：关闭 Chroma 的匿名使用统计上报
_client = chromadb.PersistentClient(
    path=config.CHROMA_DB_PATH,
    settings=Settings(anonymized_telemetry=False),
)
# 启动时确保集合存在：不存在则按默认 HNSW 参数创建，存在则直接复用
_collection = _client.get_or_create_collection(
    name=_COLLECTION_NAME,
    embedding_function=None,  # 向量外部生成，禁用内置 download-on-demand 模型
)

# embedding 客户端懒加载单例：首次真正调用时才创建，缺密钥也不会在导入期失败
_embed_client: OpenAI | None = None


def _embed_client_get() -> OpenAI:
    global _embed_client
    if _embed_client is None:
        _embed_client = OpenAI(
            api_key=config.EMBEDDING_API_KEY,
            base_url=config.EMBEDDING_BASE_URL,
            timeout=config.EMBEDDING_TIMEOUT,
        )
    return _embed_client


@mlflow.trace(name="retrieve.embed")
def _embed(texts: list[str]) -> list[list[float]]:
    """OpenAI 兼容 embedding 批量向量化，返回与输入等长的向量列表（保持顺序）。"""
    if not config.EMBEDDING_API_KEY:
        raise RuntimeError("EMBEDDING_API_KEY 未配置")
    client = _embed_client_get()
    vectors: list[list[float]] = []
    # 分批循环：单次请求的 input 条数有平台上限，按 _EMBED_BATCH 切片逐批向量化
    for i in range(0, len(texts), _EMBED_BATCH):
        batch = texts[i : i + _EMBED_BATCH]
        # embeddings.create：OpenAI 兼容的批量向量化接口，返回顺序与 input 对齐
        resp = client.embeddings.create(model=config.EMBEDDING_MODEL, input=batch)
        vectors.extend(item.embedding for item in resp.data)
    return vectors


def _meta(
    doc_id: int,
    doc_title: str,
    owner_id: int,
    category: str,
    seq: int,
    source: str,
    is_public: bool = False,
) -> dict:
    """metadata 值只允许 str/int/bool（Chroma 要求，None 会抛错）。"""
    return {
        "doc_id": int(doc_id),
        "doc_title": (doc_title or "")[:_META_TEXT_MAX],
        "owner_id": int(owner_id),
        "seq": int(seq),
        "source": (source or "")[:_META_TEXT_MAX],
        "category": (category or "other")[:16],
        "is_public": bool(is_public),
    }


def index_document(
    doc_id: int,
    doc_title: str,
    owner_id: int,
    category: str,
    chunks: list[dict],
    is_public: bool = False,
) -> None:
    """文档全量碎片向量化后写入集合；ids 用 `{doc_id}:{seq}` 唯一标识。"""
    if not chunks:
        return
    texts = [str(c["text"]) for c in chunks]
    # 先把全部碎片向量化（_embed 内部分批），再整体写入，减少 Chroma 写事务次数
    vectors = _embed(texts)
    # 先删后加可保证同名 id 幂等；上传是新 doc_id，重试前已显式 remove，此处等价防重
    # collection.add：ids/embeddings/documents/metadatas 四个列表按下标一一对应
    _collection.add(
        ids=[f"{doc_id}:{c['seq']}" for c in chunks],
        embeddings=vectors,
        documents=texts,
        metadatas=[
            _meta(doc_id, doc_title, owner_id, category, c["seq"], c.get("source", ""), is_public)
            for c in chunks
        ],
    )


def remove_document(doc_id: int) -> None:
    """删除某文档的全部向量（where doc_id 匹配）。"""
    # collection.delete + where：按 metadata 精确匹配批量删除，一次清掉该文档所有切片
    _collection.delete(where={"doc_id": int(doc_id)})


@mlflow.trace(name="retrieve.rerank")
def _rerank(question: str, hits: list[dict], with_scores: bool = False) -> list[dict]:
    """rerank 精排：按"问题 ↔ 文本"语义相关性打分，返回降序 hits。

    API 协议：POST {base}/rerank，body {model, query, documents[]}，
    返回 results[{index, relevance_score}]（已按分数降序）。
    """
    body = json.dumps(
        {
            "model": config.RERANK_MODEL,
            "query": question,
            "documents": [h["text"] for h in hits],
        }
    ).encode("utf-8")
    # urllib.request.Request：手工组装 HTTP POST（body 为 JSON 字节串），避免引入额外 HTTP 依赖
    req = urllib.request.Request(
        config.RERANK_BASE_URL.rstrip("/") + "/rerank", data=body, method="POST"
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {config.RERANK_API_KEY}")
    # urlopen：发起请求并读取响应体；timeout=30 防止 rerank 服务无响应拖垮问答
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    ordered: list[dict] = []
    for rank, r in enumerate(data.get("results", []), start=1):
        h = hits[r["index"]]
        if with_scores:
            h["rerank_score"] = r.get("relevance_score")
            h["rerank_rank"] = rank
        ordered.append(h)
    # 兜底：API 返回不全时，把遗漏候选按粗排顺序补在末尾
    seen = {id(obj) for obj in ordered}
    ordered += [h for h in hits if id(h) not in seen]
    return ordered


def dense_recall_limit(top_k: int) -> int:
    """向量召回至少覆盖调用方要求的最终返回条数。"""
    return max(int(top_k), config.DENSE_RECALL_K)


@mlflow.trace(name="retrieve")
def retrieve(
    owner_id: int,
    question: str,
    top_k: int = config.TOPK,
    document_ids: list[int] | None = None,
    with_scores: bool = False,
) -> list[dict]:
    """私有向量检索：默认全库（本人文档）；document_ids 非空时限定文档范围。

    返回按相似度排序的 [{doc_id, doc_title, seq, source, text}]（text 取明文）。
    with_scores=True 时额外附 distance（向量距离）、recall_rank（粗排名次）、
    rerank_score / rerank_rank（精排分数与名次，未走精排则缺失）。
    """
    # 可见集合：本人文档 + 公共知识库文档
    base: dict = {
        # where 语义：$or 满足其一即可（本人文档 或 公共文档）
        "$or": [
            {"owner_id": int(owner_id)},
            {"is_public": True},
        ]
    }
    if document_ids:  # 非空列表 → 可见集合内再限定文档白名单
        where: dict = {
            # $and 表示全部条件同时成立；$in 表示 doc_id 命中白名单之一
            "$and": [
                base,
                {"doc_id": {"$in": [int(i) for i in document_ids]}},
            ]
        }
    else:
        where = base

    # 向量化 question（embedding 维度直接透传，无特殊处理）
    query_vec = _embed([question])[0]
    recall_k = dense_recall_limit(top_k)
    # collection.query：向量近邻检索，n_results 为召回条数；where 先按 metadata 过滤再比距离
    result = _collection.query(
        query_embeddings=[query_vec],
        n_results=recall_k,
        where=where,
    )

    ids = result.get("ids") or [[]]
    metas = result.get("metadatas") or [[]]
    docs = result.get("documents") or [[]]
    dists = result.get("distances") or [[]]

    hits: list[dict] = []
    for i, meta in enumerate(metas[0]):
        hit = {
            "doc_id": meta.get("doc_id"),
            "doc_title": (meta.get("doc_title") or ""),
            "seq": meta.get("seq", 0),
            "source": (meta.get("source") or ""),
            "text": docs[0][i] if i < len(docs[0]) else "",
        }
        if with_scores:
            hit["distance"] = dists[0][i] if i < len(dists[0]) else None
            hit["recall_rank"] = i + 1
        hits.append(hit)

    # 精排：候选比 top_k 多且配置了 rerank 时才走精排；失败降级用粗排顺序，不拖崩问答
    if len(hits) > int(top_k) and config.RERANK_API_KEY:
        try:
            hits = _rerank(question, hits, with_scores)
        except Exception:
            log.warning("rerank 失败，降级使用粗排结果")
    return _diversify(hits, int(top_k))


@mlflow.trace(name="retrieve.diversify")
def _diversify(hits: list[dict], top_k: int) -> list[dict]:
    """按文档去重后再取 top_k：每份文档只保留最相关的一片，剩余位置用其他切片补齐。

    长文档会切成多片，若直接取前 top_k 片，一份文档可能占满引用位——模型少了跨资料
    综合的素材，前端引用卡片也会出现同名重复。这里优先保证"来源多样"，候选不足
    top_k 份文档时才用同文档的其他切片补齐（限定单文档提问时即为此情况）。
    """
    picked: list[dict] = []
    seen_docs: set = set()
    leftovers: list[dict] = []
    for hit in hits:
        key = hit.get("doc_id")
        # 该文档已有一片入选：本片暂存 leftovers，等遍历完再决定是否补位
        if key in seen_docs:
            leftovers.append(hit)
            continue
        seen_docs.add(key)
        picked.append(hit)
        if len(picked) >= top_k:
            return picked[:top_k]
    # 候选文档数不足 top_k：用同文档的其他切片补齐（限定单文档提问时即此情况）
    picked.extend(leftovers[: top_k - len(picked)])
    return picked[:top_k]
