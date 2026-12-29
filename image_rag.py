"""图片入库与基于知识图谱的图片检索（用户自带 txt 文字说明，不解析图片）。

配对规则：input/images/10.jpg  <->  input/images/10.txt（同主文件名）

用法：
    python image_rag.py ingest [--dir input/images]
    python image_rag.py search "王二" [--mode hybrid]

说明：
    图片本身不经过 MinerU / VLM 解析，描述完全来自同名 txt。
    通过 LightRAG 的 ainsert_custom_kg 直接写入实体、关系与文本块，
    因此图片节点会稳定出现在知识图谱中，检索命中后可返回原图。
"""

import argparse
import asyncio
import base64
import hashlib
import html
import re
from functools import partial
from pathlib import Path

# config 必须在 lightrag 之前导入：.env 需先加载，
# 因为 lightrag.llm.openai 在 import 时就会读取 EMBEDDING_USE_BASE64 等变量。
import config
from lightrag import LightRAG, QueryParam
from lightrag.constants import DEFAULT_ENTITY_TYPES
from lightrag.kg.shared_storage import initialize_pipeline_status
from lightrag.llm.openai import openai_complete_if_cache, openai_embed
from lightrag.utils import EmbeddingFunc
from raganything.image_signature import image_mime_type

BASE_DIR = Path(__file__).resolve().parent
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"}

# 兼容旧引用：模型与地址统一来自 .env（见 config.py）
API_KEY = config.LLM_API_KEY
BASE_URL = config.LLM_HOST
TEXT_MODEL = config.LLM_MODEL
EMBED_MODEL = config.EMBEDDING_MODEL


def build_llm_model_func():
    """文本 LLM：模型 / 地址 / 密钥 / 超时全部取自 .env。"""

    def llm_model_func(prompt, system_prompt=None, history_messages=[], **kwargs):
        return openai_complete_if_cache(
            config.LLM_MODEL,
            prompt,
            system_prompt=system_prompt,
            history_messages=history_messages,
            api_key=config.LLM_API_KEY,
            base_url=config.LLM_HOST,
            **kwargs,
        )

    return llm_model_func


def build_embedding_func() -> EmbeddingFunc:
    """向量嵌入：模型 / 地址 / 密钥 / 维度 / token 上限取自 .env。"""
    return EmbeddingFunc(
        embedding_dim=config.EMBEDDING_DIM,
        max_token_size=config.EMBEDDING_TOKEN_LIMIT,
        # 阿里云 text-embedding-v3 支持 dimensions 参数，需与 EMBEDDING_SEND_DIM 保持一致
        send_dimensions=config.EMBEDDING_SEND_DIM,
        model_name=config.EMBEDDING_MODEL,
        func=partial(
            openai_embed.func,
            model=config.EMBEDDING_MODEL,
            api_key=config.EMBEDDING_API_KEY,
            base_url=config.EMBEDDING_HOST,
        ),
    )


def build_lightrag() -> LightRAG:
    config.apply_graph_env()
    return LightRAG(
        working_dir=str(config.WORKING_DIR),
        graph_storage=config.GRAPH_STORAGE,
        llm_model_func=build_llm_model_func(),
        llm_model_kwargs={"timeout": config.LLM_TIMEOUT},
        default_llm_timeout=config.LLM_TIMEOUT,
        llm_model_max_async=config.MAX_ASYNC,
        max_parallel_insert=config.MAX_PARALLEL_INSERT,
        chunk_token_size=config.CHUNK_SIZE,
        chunk_overlap_token_size=config.CHUNK_OVERLAP,
        embedding_func=build_embedding_func(),
        embedding_batch_num=config.EMBEDDING_BATCH_NUM,
        addon_params={
            "language": config.SUMMARY_LANGUAGE,
            "entity_types": DEFAULT_ENTITY_TYPES,
        },
    )


async def init_rag(rag: LightRAG) -> None:
    config.apply_graph_env()
    await rag.initialize_storages()
    await initialize_pipeline_status()


def collect_pairs(target: Path) -> list[tuple[Path, Path, str]]:
    """收集 (图片路径, txt路径, 说明文本) 三元组。"""
    if target.is_file():
        candidates = [target] if target.suffix.lower() in IMAGE_EXTS else []
    elif target.exists():
        candidates = sorted(
            p for p in target.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        )
    else:
        candidates = []

    pairs: list[tuple[Path, Path, str]] = []
    for image_path in candidates:
        txt_path = image_path.with_suffix(".txt")
        if not txt_path.is_file():
            print(f"[跳过] 缺少同名说明文件：{txt_path.name}（对应 {image_path.name}）")
            continue
        desc = txt_path.read_text(encoding="utf-8-sig").strip()
        if not desc:
            print(f"[跳过] 说明文件为空：{txt_path.name}")
            continue
        pairs.append((image_path.resolve(), txt_path.resolve(), desc))
    return pairs


def split_labels(desc: str) -> list[str]:
    """把说明文本切成适合做图谱关联实体的标签/短句。"""
    parts = re.split(r"[\r\n，,。；;、|/｜]+", desc)
    labels: list[str] = []
    for part in parts:
        label = part.strip()
        if label and label not in labels:
            labels.append(label[:60])
    return labels[:20]


def source_id_for(image_path: Path) -> str:
    digest = hashlib.md5(str(image_path).encode("utf-8")).hexdigest()[:12]
    return f"img-{digest}"


def build_custom_kg(pairs: list[tuple[Path, Path, str]]) -> dict:
    chunks: list[dict] = []
    entities: list[dict] = []
    relationships: list[dict] = []

    for image_path, txt_path, desc in pairs:
        sid = source_id_for(image_path)
        abs_path = str(image_path)
        image_entity = image_path.name

        # 文本块：供向量检索召回，同时携带图片绝对路径
        chunk_content = (
            f"图片文件：{image_path.name}\n"
            f"图片路径：{abs_path}\n"
            f"文字说明文件：{txt_path.name}\n"
            f"文字说明：{desc}"
        )
        chunks.append(
            {
                "content": chunk_content,
                "source_id": sid,
                "file_path": abs_path,
                "chunk_order_index": 0,
            }
        )

        # 图片实体：图谱中的图片节点，description 带说明与路径
        entities.append(
            {
                "entity_name": image_entity,
                "entity_type": "image",
                "description": f"图片 {image_path.name}，路径：{abs_path}。文字说明：{desc}",
                "source_id": sid,
                "file_path": abs_path,
            }
        )

        # 说明文本中的关键词/短句作为关联实体，与图片节点连边
        for label in split_labels(desc):
            entities.append(
                {
                    "entity_name": label,
                    "entity_type": "description",
                    "description": f"图片 {image_path.name}（路径：{abs_path}）的文字说明：{desc}",
                    "source_id": sid,
                    "file_path": abs_path,
                }
            )
            relationships.append(
                {
                    "src_id": image_entity,
                    "tgt_id": label,
                    "description": f"{image_path.name} 的文字说明包含「{label}」，完整说明：{desc}",
                    "keywords": f"图片, 文字说明, {label}",
                    "weight": 2.0,
                    "source_id": sid,
                    "file_path": abs_path,
                }
            )

    return {"chunks": chunks, "entities": entities, "relationships": relationships}


async def ingest(target: Path) -> None:
    pairs = collect_pairs(target)
    if not pairs:
        print(f"没有找到「图片 + 同名 txt」配对：{target}")
        return

    print(f"准备入库 {len(pairs)} 组图片（不解析图片内容，仅使用 txt 说明）：")
    for image_path, txt_path, desc in pairs:
        print(f"  - {image_path.name}  <-  {txt_path.name}  ({desc[:60]})")

    rag = build_lightrag()
    await init_rag(rag)
    custom_kg = build_custom_kg(pairs)
    await rag.ainsert_custom_kg(custom_kg)
    print(
        f"\n入库完成：{len(custom_kg['chunks'])} 个文本块、"
        f"{len(custom_kg['entities'])} 个实体、"
        f"{len(custom_kg['relationships'])} 条关系"
    )


def extract_image_paths(context: str) -> list[str]:
    """从检索上下文中解析图片路径或图片文件名。"""
    found: list[str] = []
    patterns = [
        r"图片路径[：:]\s*([^\n\r]+)",
        r"(?:[A-Za-z]:[\\/]|\.{0,2}[\\/])[^\s,;\"'<>]*\.(?:png|jpe?g|bmp|webp|tiff?|gif)",
        r"(?<![\w.])([\w\-]+\.(?:png|jpe?g|bmp|webp|tiff?|gif))(?![\w.])",
    ]
    for pattern in patterns:
        for match in re.findall(pattern, context, flags=re.IGNORECASE):
            candidate = match.strip().strip("`'\"")
            if candidate and candidate not in found:
                found.append(candidate)
    return found


def resolve_image_path(raw: str, known: dict[str, Path]) -> Path | None:
    if raw in known:
        return known[raw]
    name = Path(raw).name
    if name in known:
        return known[name]
    p = Path(raw)
    if p.is_absolute() and p.exists():
        return p.resolve()
    for base in (BASE_DIR, Path.cwd()):
        candidate = (base / p).resolve()
        if candidate.exists():
            return candidate
    return None


def build_preview_html(
    query: str,
    answer: str,
    hits: list[tuple[Path, str]],
    context: str,
    out_path: Path,
) -> None:
    cards = []
    for img_path, desc in hits:
        mime = image_mime_type(img_path.read_bytes()[:24]) or "image/png"
        uri = "data:" + mime + ";base64," + base64.b64encode(img_path.read_bytes()).decode("ascii")
        cards.append(
            f'<div class="card"><img src="{uri}" alt="hit"/>'
            f'<div class="meta"><div class="name">{html.escape(img_path.name)}</div>'
            f'<div class="path">{html.escape(str(img_path))}</div>'
            f'<div class="desc">{html.escape(desc or "（无描述）")}</div></div></div>'
        )
    card_html = "\n".join(cards) or "<p>未在图谱检索上下文中命中图片，试试用 txt 说明里的词来查询。</p>"
    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<title>图片知识图谱检索结果</title>
<style>
body{{font-family:"Microsoft YaHei",system-ui,sans-serif;margin:24px;color:#1f2937;background:#f8fafc}}
h1{{font-size:20px;margin:0 0 8px}} h2{{font-size:15px;margin:24px 0 10px}}
.q{{background:#eef2ff;padding:10px 14px;border-radius:8px;margin-bottom:16px}}
.answer{{background:#fff;border:1px solid #e2e8f0;padding:14px;border-radius:8px;white-space:pre-wrap;line-height:1.7}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden}}
.card img{{width:100%;max-height:320px;object-fit:contain;background:#f1f5f9}}
.meta{{padding:10px 12px}} .name{{font-weight:600;margin-bottom:4px}}
.path{{font-family:consolas,monospace;font-size:11px;color:#64748b;word-break:break-all}}
.desc{{font-size:13px;color:#334155;margin-top:8px;line-height:1.5}}
details{{margin-top:20px}} pre{{background:#fff;border:1px solid #e2e8f0;padding:12px;border-radius:8px;white-space:pre-wrap;font-size:11px}}
</style></head><body>
<h1>图片知识图谱检索结果</h1>
<div class="q">查询：{html.escape(query)}</div>
<h2>命中图片（{len(hits)}）</h2>
<div class="grid">{card_html}</div>
<h2>图谱与文本检索回答</h2>
<div class="answer">{html.escape(answer or "（无回答）")}</div>
<details><summary>查看原始检索上下文</summary><pre>{html.escape(context)}</pre></details>
</body></html>"""
    out_path.write_text(page, encoding="utf-8")


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """向量化文本，接口与模型取自 .env（与建库时保持同一嵌入模型）。"""
    import numpy as np

    vectors = await build_embedding_func()(texts)
    return [v.tolist() for v in np.asarray(vectors)]


async def rank_hits(
    query: str,
    context: str,
    candidates: list[tuple[Path, str]],
    threshold: float = 0.55,
) -> list[tuple[Path, str, float]]:
    """按图谱上下文出现顺序 + txt 说明相似度排序，仅返回达到阈值的图片。"""
    if not candidates:
        return []
    # 图谱召回顺序即相关性顺序：越早出现在上下文中的图片越相关
    order = {p: context.find(str(p)) for p, _ in candidates}
    ordered = sorted(candidates, key=lambda x: (order.get(x[0], -1), x[0].name))
    texts = [query] + [f"{p.name} {desc}" for p, desc in ordered]
    vectors = await embed_texts(texts)
    q_vec = vectors[0]
    scored = [(p, desc, cosine_similarity(q_vec, vec)) for (p, desc), vec in zip(ordered, vectors[1:])]
    return [item for item in scored if item[2] >= threshold]


async def search(query: str, mode: str) -> None:
    pairs = collect_pairs(BASE_DIR / "input" / "images")
    known: dict[str, Path] = {}
    desc_by_path: dict[Path, str] = {}
    for image_path, _, desc in pairs:
        known[str(image_path)] = image_path
        known[image_path.name] = image_path
        desc_by_path[image_path] = desc

    rag = build_lightrag()
    await init_rag(rag)

    # 1) 从知识图谱 + 向量混合检索拿上下文（图片实体/关系/文本块都带图片路径）
    context = await rag.aquery(
        query, param=QueryParam(mode=mode, only_need_context=True)
    )
    raw_paths = extract_image_paths(context or "")

    candidates: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for raw in raw_paths:
        resolved = resolve_image_path(raw, known)
        if resolved and resolved not in seen:
            seen.add(resolved)
            candidates.append((resolved, desc_by_path.get(resolved, "")))

    # 2) 兜底：直接用 txt 说明做关键词匹配（避免极短说明被图谱召回漏掉）
    if not candidates:
        keywords = [k for k in re.split(r"\s+", query.strip()) if k]
        for image_path, desc in desc_by_path.items():
            if any(k in desc or k in image_path.name for k in keywords):
                candidates.append((image_path, desc))

    ranked = await rank_hits(query, context or "", candidates)
    hits = [(p, desc) for p, desc, _ in ranked]

    # 3) 生成自然语言回答
    answer = await rag.aquery(query, param=QueryParam(mode=mode))

    print("\n命中图片：")
    for p, desc, score in ranked:
        print(f"  - {p}  |  说明：{desc}  |  相关度：{score:.2f}")
    print("\n回答：\n", answer)

    out_path = BASE_DIR / "output" / "image_search_result.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    build_preview_html(query, answer, hits, context or "", out_path)
    print("\n预览页已生成：", out_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="图片入库与知识图谱检索（txt 说明直插）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ingest = sub.add_parser("ingest", help="把目录下的「图片 + 同名 txt」入库")
    p_ingest.add_argument("--dir", default="input/images")
    p_search = sub.add_parser("search", help="检索图片")
    p_search.add_argument("query")
    p_search.add_argument("--mode", default="hybrid", choices=["hybrid", "local", "global", "naive"])
    args = parser.parse_args()

    if args.cmd == "ingest":
        asyncio.run(ingest((BASE_DIR / args.dir).resolve()))
    else:
        asyncio.run(search(args.query, args.mode))


if __name__ == "__main__":
    main()
