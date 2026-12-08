"""文档索引和检索的公共入口，负责向量化、选择存储后端及重排。"""
import json
import logging
import urllib.request
from functools import cache

import mlflow
from openai import OpenAI

from app import config
from app.repositories import knowledge_postgres

log = logging.getLogger("app")

_COLLECTION_NAME = "kb_main"
_EMBED_BATCH = 32          # embedding 请求批量上限兜底（硅基流动等平台的稳定批量）
_META_TEXT_MAX = 200       # 元数据文本截断，避免超长文件名/来源撑爆 Chroma 元数据

# embedding 客户端懒加载单例：首次真正调用时才创建，缺密钥也不会在导入期失败
_embed_client: OpenAI | None = None


@cache
def _chroma_client(path: str):
    import chromadb
    from chromadb.config import Settings

    return chromadb.PersistentClient(path=path, settings=Settings(anonymized_telemetry=False))


@cache
def _chroma_collection(path: str):
    return _chroma_client(path).get_or_create_collection(_COLLECTION_NAME, embedding_function=None)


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
    if config.STORAGE_BACKEND == "postgresql":
        knowledge_postgres.index_document(doc_id, chunks, vectors)
        return
    # 先删后加可保证同名 id 幂等；上传是新 doc_id，重试前已显式 remove，此处等价防重
    # collection.add：ids/embeddings/documents/metadatas 四个列表按下标一一对应
    _chroma_collection(config.CHROMA_DB_PATH).add(
        ids=[f"{doc_id}:{c['seq']}" for c in chunks],
        embeddings=vectors,
        documents=texts,
        metadatas=[
            _meta(doc_id, doc_title, owner_id, category, c["seq"], c.get("source", ""), is_public)
            for c in chunks
        ],
    )


def remove_document(doc_id: int) -> None:
    """删除某文档的全部切片。"""
    if config.STORAGE_BACKEND == "postgresql":
        knowledge_postgres.remove_document(doc_id)
    else:
        _chroma_collection(config.CHROMA_DB_PATH).delete(where={"doc_id": int(doc_id)})


def public_chunks() -> dict:
    if config.STORAGE_BACKEND == "postgresql":
        return knowledge_postgres.public_chunks()
    return _chroma_client(config.CHROMA_DB_PATH).get_collection(_COLLECTION_NAME, embedding_function=None).get(
        where={"is_public": True}, include=["embeddings", "documents", "metadatas"],
    )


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
    """按用户和文档范围召回候选，统一重排后返回片段。"""
    vector = _embed([question])[0]
    recall_k = dense_recall_limit(top_k)
    if config.STORAGE_BACKEND == "postgresql":
        hits = knowledge_postgres.search(owner_id, question, vector, document_ids, recall_k, config.BM25_RECALL_K)
    else:
        hits = _chroma_recall(owner_id, vector, document_ids, recall_k)

    for rank, hit in enumerate(hits, 1):
        if with_scores:
            hit["recall_rank"] = rank
            if hit.get("rrf_score") is not None:
                hit["rrf_score"] = float(hit["rrf_score"])
        else:
            for name in ("distance", "bm25_score", "rrf_score"):
                hit.pop(name, None)
    if len(hits) > int(top_k) and config.RERANK_API_KEY:
        try:
            hits = _rerank(question, hits, with_scores)
        except Exception:
            log.warning("rerank 失败，降级使用粗排结果")
    return _diversify(hits, int(top_k))


def _chroma_recall(
    owner_id: int, vector: list[float], document_ids: list[int] | None, recall_k: int,
) -> list[dict]:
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

    result = _chroma_collection(config.CHROMA_DB_PATH).query(
        query_embeddings=[vector],
        n_results=recall_k,
        where=where,
    )

    metas = result.get("metadatas") or [[]]
    docs = result.get("documents") or [[]]
    dists = result.get("distances") or [[]]

    hits: list[dict] = []
    for i, meta in enumerate(metas[0]):
        hits.append({
            "doc_id": meta.get("doc_id"),
            "doc_title": (meta.get("doc_title") or ""),
            "seq": meta.get("seq", 0),
            "source": (meta.get("source") or ""),
            "text": docs[0][i] if i < len(docs[0]) else "",
            "distance": dists[0][i] if i < len(dists[0]) else None,
        })
    return hits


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
