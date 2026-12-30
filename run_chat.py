"""知识图谱对话网页程序。

启动：
    python run_chat.py
然后浏览器打开 http://127.0.0.1:9680

功能：
    1. 上传 pdf / docx / txt 等文档解析入库，生成知识图谱
    2. 上传图片及同名 txt 说明，保存到 input/images 并写入知识图谱
    3. 与 rag_storage 中的知识图谱对话（LightRAG hybrid / local / global / naive）
    4. 正常返回文字回答
    5. 检索上下文命中图片时，返回图片并在页面中预览
"""

import asyncio
import base64
import hashlib
import os
import re
import shutil
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import hmac
import secrets
import threading
import time
import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from lightrag import QueryParam
from lightrag.kg.shared_storage import initialize_pipeline_status
from lightrag.prompt import PROMPTS
from pydantic import BaseModel

# config 必须在 lightrag 之前导入：.env 需先加载，
# 因为 lightrag.llm.openai 在 import 时就会读取 EMBEDDING_USE_BASE64 等变量。
import config
from image_rag import (
    BASE_DIR,
    IMAGE_EXTS,
    build_custom_kg,
    build_lightrag,
    extract_image_paths,
    init_rag,
    rank_hits,
)

WEB_HOST = config.WEB_HOST
WEB_PORT = config.WEB_PORT
SIMILARITY_THRESHOLD = config.IMAGE_SIMILARITY_THRESHOLD

# ---------------------------------------------------------------------------
# 访问门禁：公网开放时保护对话网页。ACCESS_TOKEN 为空则完全放行（仅本机使用）。
# 校验方式：登录页提交口令 → 校验通过种下签名 Cookie → 中间件逐请求校验。
# ---------------------------------------------------------------------------
ACCESS_TOKEN = config.ACCESS_TOKEN
AUTH_COOKIE = "xdress_auth"
# 公开路径：静态资源、登录/登出、健康检查；其余一律要求已登录
AUTH_PUBLIC_PATHS = {"/login", "/logout", "/api/status"}
AUTH_PUBLIC_PREFIXES = ("/static/",)


def _auth_enabled() -> bool:
    return bool(ACCESS_TOKEN)


def _auth_cookie_value() -> str:
    """由口令派生的固定 Cookie 值：口令改了旧 Cookie 自动失效。"""
    return hmac.new(ACCESS_TOKEN.encode("utf-8"), b"xdress-auth", hashlib.sha256).hexdigest()


class AuthMiddleware(BaseHTTPMiddleware):
    """轻量访问门禁：未登录访问受保护路径时，页面请求重定向到 /login，API 请求返回 401。"""

    async def dispatch(self, request: Request, call_next):
        if not _auth_enabled():
            return await call_next(request)
        path = request.url.path
        if path in AUTH_PUBLIC_PATHS or any(path.startswith(p) for p in AUTH_PUBLIC_PREFIXES):
            return await call_next(request)
        if request.cookies.get(AUTH_COOKIE) == _auth_cookie_value():
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "未登录或登录已失效，请重新登录"}, status_code=401)
        return RedirectResponse("/login", status_code=302)

# 纯寒暄/问候不检索图片，图片只按本次提问的实际内容返回
CHITCHAT_RE = re.compile(
    r"^(?:你好|您好|你好呀|您好呀|哈喽|嗨|在吗|在不在|谢谢|多谢|感谢|不客气|"
    r"再见|拜拜|早上好|下午好|晚上好|你是谁|你叫什么名字|你能做什么|"
    r"hi|hello|hey|bye|thanks|thank you|[!！?？。.\s，,])+$",
    re.IGNORECASE,
)

# 知识库中历史实体描述可能含英文，回答层强制用简体中文转述
CHINESE_RESPONSE_PROMPT = PROMPTS["rag_response"].replace(
    "  - The response MUST be in the same language as the user query.",
    "  - The response MUST be written entirely in Simplified Chinese (简体中文), "
    "regardless of the language of the Context or the user query.\n"
    "  - Even if the Context contains English descriptions or sentences, "
    "translate and paraphrase them into natural Simplified Chinese. "
    "NEVER copy English sentences verbatim into the answer.\n"
    "  - File names, absolute paths, and proper nouns may keep their original form.\n"
    "  - 当问题涉及两个实体之间的关系时，请重点检查 Context 中的 "
    "`Knowledge Graph Data (Relationship)`：若存在连接两者的关系边，必须明确写出该边的 "
    "`description` 内容；若描述体现的是经由第三方产生的间接关联，请明确说明是「间接关联」"
    "并点出共同涉及的第三方，不要臆造两人之间有直接关系，也不要笼统带过。\n",
)

UPLOAD_DIR = BASE_DIR / "input" / "uploads"
IMAGE_DIR = BASE_DIR / "input" / "images"
DELETED_IMAGE_DIR = BASE_DIR / "input" / "images_deleted"
WEB_DIR = BASE_DIR / "web"
MAX_UPLOAD_SIZE = 50 * 1024 * 1024
ALLOWED_EXTS = {".pdf", ".docx", ".txt", ".md", ".csv", ".json", ".xlsx", ".pptx"}

rag = None
image_index: dict[str, dict] = {}
known_paths: dict[str, Path] = {}
upload_lock = asyncio.Lock()

# 上传进度状态：供前端轮询展示当前处理阶段，便于估计剩余时长
upload_progress: dict = {"busy": False, "filename": "", "stage": "", "stage_index": 0, "stage_total": 0, "elapsed": 0}
_progress_ts = 0.0


def set_upload_stage(filename: str, stage: str, index: int, total: int) -> None:
    """更新全局上传进度（阶段序号从 1 开始）。"""
    global upload_progress, _progress_ts
    upload_progress = {
        "busy": True,
        "filename": filename,
        "stage": stage,
        "stage_index": index,
        "stage_total": total,
        "elapsed": round(time.time() - _progress_ts, 1),
    }
    _progress_ts = time.time()


def clear_upload_progress() -> None:
    global upload_progress
    upload_progress = {"busy": False, "filename": "", "stage": "", "stage_index": 0, "stage_total": 0, "elapsed": 0}


def image_key(path: Path) -> str:
    return hashlib.md5(str(path).encode("utf-8")).hexdigest()[:12]


def add_to_image_index(path: Path, desc: str) -> None:
    key = image_key(path)
    if key not in image_index:
        image_index[key] = {"path": path, "desc": desc}
    known_paths[str(path)] = path
    known_paths[path.name] = path


async def build_image_index() -> None:
    """图片来源：input/images 的同名 txt 配对 + 图谱节点中记录的图片路径。"""
    image_index.clear()
    known_paths.clear()

    from image_rag import collect_pairs

    for image_path, _, desc in collect_pairs(BASE_DIR / "input" / "images"):
        add_to_image_index(image_path, desc)

    graph = rag.chunk_entity_relation_graph
    for attrs in await graph.get_all_nodes():
        if not isinstance(attrs, dict):
            continue
        candidates = [str(attrs.get("file_path") or "")]
        candidates += extract_image_paths(str(attrs.get("description") or ""))
        for raw in candidates:
            if not raw:
                continue
            p = Path(raw)
            if not p.is_absolute():
                p = (BASE_DIR / p).resolve()
            if p.suffix.lower() in IMAGE_EXTS and p.exists():
                add_to_image_index(p, str(attrs.get("description") or ""))


# ---------------------------------------------------------------------------
# 图片联动清理：节点删除 / 修改时同步清理关联的图片文件、图谱实体与 chunk
# ---------------------------------------------------------------------------


_LABEL_SEP_RE = re.compile(r"([\r\n，,。；;、|/｜]+)")


def _normalize_image_desc(desc: str) -> str:
    """把图谱节点描述还原成原始说明文本。

    标签实体的描述形如「图片 23.jpg（路径：…）的文字说明：张三，服装」，
    取「文字说明：」之后的部分，才能与磁盘 txt 内容一致地做标签匹配。
    """
    text = str(desc or "").strip()
    for marker in ("文字说明：", "文字说明:"):
        if marker in text:
            return text.split(marker, 1)[1].strip()
    return text


def _resolve_image_path(raw: str, fallback_name: str = "") -> Path | None:
    """把路径字符串解析为真实存在的图片文件（不存在返回 None）。"""
    raw = str(raw or "").strip()
    if not raw or raw == "manual_creation":
        raw = fallback_name
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        for base in (IMAGE_DIR, BASE_DIR):
            candidate = (base / p).resolve()
            if candidate.exists():
                return candidate
        return None
    return p if p.exists() else None


def _replace_label(text: str, old_label: str, new_label: str) -> str:
    """把说明文本中「独立出现」的旧标签替换为新标签（不误伤其它词）。"""
    if not old_label or old_label == new_label:
        return text
    parts: list[str] = []
    for seg in _LABEL_SEP_RE.split(text):
        if seg.strip() and seg.strip() == old_label:
            parts.append(seg.replace(old_label, new_label))
        else:
            parts.append(seg)
    return "".join(parts)


async def delete_entity_full(name: str):
    """删除实体，并顺带清理 entity_chunks / relation_chunks 中的痕迹。

    两个坑：
      1) LightRAG 的 rag.adelete_by_entity 没有把这两份 KV 存储传进去，
         删除后 entity_chunks 里仍会残留实体名；
      2) 节点已不存在时官方流程会直接 return（404），不会做任何清理。
    所以这里先无条件清掉 entity_chunks 里的实体名并落盘，再走官方删除流程。
    """
    from lightrag.utils_graph import adelete_by_entity

    try:
        await rag.entity_chunks.delete([name])
        await rag.entity_chunks.index_done_callback()
    except Exception as e:
        print(f"[delete_entity_full] 清理 entity_chunks {name} 失败：{type(e).__name__}: {e}", flush=True)

    return await adelete_by_entity(
        rag.chunk_entity_relation_graph,
        rag.entities_vdb,
        rag.relationships_vdb,
        name,
        entity_chunks_storage=rag.entity_chunks,
        relation_chunks_storage=rag.relation_chunks,
    )


async def collect_entity_images(name: str) -> list[Path]:
    """找出与实体关联的图片路径。

    三条来源：
      (a) 实体本身就是图片节点（entity_name 即图片文件名）
      (b) 图谱邻居中的图片实体
      (c) 图片说明文本切出的标签精确命中（节点已被删、关系缺失时也能追溯）

    必须在修改或删除实体之前调用：删除后无法再通过 get_node_edges 找到图片邻居。
    """
    from image_rag import split_labels

    graph = rag.chunk_entity_relation_graph
    images: list[Path] = []
    seen: set[Path] = set()

    def _push(p: Path | None) -> None:
        if p and p.suffix.lower() in IMAGE_EXTS and p.exists() and p not in seen:
            seen.add(p)
            images.append(p)

    # (a) 实体本身就是图片节点
    try:
        attrs = await graph.get_node(name)
    except Exception:
        attrs = None
    if isinstance(attrs, dict) and str(attrs.get("entity_type") or "").lower() == "image":
        _push(_resolve_image_path(str(attrs.get("file_path") or ""), name))

    # (b) 图谱邻居中的图片实体
    edges = await graph.get_node_edges(name) or []
    for _, neighbor in edges:
        try:
            nattrs = await graph.get_node(neighbor)
        except Exception:
            continue
        if not isinstance(nattrs, dict):
            continue
        if str(nattrs.get("entity_type") or "").lower() != "image":
            continue
        _push(_resolve_image_path(str(nattrs.get("file_path") or ""), neighbor))

    # (c) 兜底：说明文本切出的标签精确命中
    #     注意不能用 `name in desc` 粗判，否则删「服装」会连带命中所有含该词的图片
    for entry in image_index.values():
        p: Path = entry["path"]
        if p in seen:
            continue
        if name in split_labels(_normalize_image_desc(entry.get("desc") or "")):
            _push(p)
    return images


async def _image_label_neighbors(image_name: str) -> list[str]:
    """取图片实体在图谱中的非图片邻居（由说明文本切出的关联标签）。"""
    graph = rag.chunk_entity_relation_graph
    labels: list[str] = []
    for _, neighbor in (await graph.get_node_edges(image_name) or []):
        try:
            attrs = await graph.get_node(neighbor)
        except Exception:
            continue
        if not isinstance(attrs, dict):
            continue
        if str(attrs.get("entity_type") or "").lower() == "image":
            continue
        if neighbor not in labels:
            labels.append(neighbor)
    return labels


def _find_surviving_image_for_label(label: str, removed_names: set[str]) -> tuple[Path, str] | None:
    """找一个仍然存在、且说明文本里带有该标签的图片。

    以磁盘上的 txt 为准（image_index 可能还没刷新），removed_names 里的图片视为已删除。
    """
    from image_rag import split_labels

    if not IMAGE_DIR.exists():
        return None
    for img in sorted(IMAGE_DIR.rglob("*")):
        if not img.is_file() or img.suffix.lower() not in IMAGE_EXTS:
            continue
        if img.name in removed_names:
            continue
        txt_path = img.with_suffix(".txt")
        if not txt_path.is_file():
            continue
        desc = txt_path.read_text(encoding="utf-8-sig").strip()
        if label in split_labels(desc):
            return img, desc
    return None


async def remove_image_files(image_paths: list[Path]) -> list[str]:
    """把图片及同名 txt 移入 input/images_deleted/ 归档目录（不硬删除）。"""
    moved: list[str] = []
    DELETED_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    for image_path in image_paths:
        txt_path = image_path.with_suffix(".txt")
        for src in (image_path, txt_path):
            if not src.is_file():
                continue
            dest = DELETED_IMAGE_DIR / src.name
            if dest.exists():
                dest = DELETED_IMAGE_DIR / f"{src.stem}_{datetime.now().strftime('%Y%m%d%H%M%S')}{src.suffix}"
            shutil.move(str(src), str(dest))
            moved.append(str(dest))
    return moved


async def purge_image_chunks(image_paths: list[Path]) -> int:
    """删除图片关联的文本块：KV text_chunks + chunks_vdb（LightRAG 删实体不会清理它们）。

    匹配规则：chunk 的 file_path 命中图片路径，或 full_doc_id/source_id 为该图片的 img- 前缀 id。

    ⚠ 关键：JsonKVStorage.delete() 与 NanoVectorDBStorage.delete() 只改内存，
    真正的写盘发生在各自的 index_done_callback() 里（LightRAG 官方的
    _persist_graph_updates 也不包含这两个存储）。不显式落盘的话，重启后
    残留 chunk 仍会被向量检索召回 —— 这正是「删了节点还能搜到图片」的根因之一。
    """
    from image_rag import source_id_for

    targets = {str(p) for p in image_paths}
    source_ids = {source_id_for(p) for p in image_paths}

    # 1) KV text_chunks：枚举底层数据找出匹配的 chunk key
    kv = rag.text_chunks
    data = getattr(kv, "_data", None)
    chunk_ids: set[str] = set()
    if isinstance(data, dict):
        for key, value in list(data.items()):
            if not isinstance(value, dict):
                continue
            fp = str(value.get("file_path") or "")
            sid = str(value.get("full_doc_id") or value.get("source_id") or "")
            if fp in targets or sid in source_ids:
                chunk_ids.add(key)

    # 2) chunks_vdb：遍历底层向量数据，按 __id__ 匹配（与 KV chunk key 一致）
    vdb = rag.chunks_vdb
    vdb_ids: set[str] = set()
    try:
        client = await vdb._get_client()
        storage = getattr(client, "_NanoVectorDB__storage")
        for dp in storage.get("data", []):
            if dp.get("__id__") in chunk_ids:
                vdb_ids.add(dp["__id__"])
    except Exception as e:
        print(f"[purge_image_chunks] 遍历 chunks_vdb 失败：{type(e).__name__}: {e}", flush=True)

    if chunk_ids:
        await kv.delete(list(chunk_ids))
    if vdb_ids:
        await vdb.delete(list(vdb_ids))
    # 落盘：delete() 只改内存，必须显式触发写盘
    if chunk_ids:
        await kv.index_done_callback()
    if vdb_ids:
        await vdb.index_done_callback()
    return len(chunk_ids)


async def reindex_images(image_paths: list[Path], keep_labels: set[str] | None = None) -> list[str]:
    """按磁盘上的最新说明文本重建图片索引。

    流程：清旧 chunk → 删旧图片实体 → 清理失效标签实体 → 按新文本写回 chunk/实体/关系。
    """
    from image_rag import build_custom_kg, split_labels

    if not image_paths:
        return []

    graph = rag.chunk_entity_relation_graph
    keep = set(keep_labels or set())

    # 先记下旧标签邻居（图片实体删掉后就拿不到了）
    old_labels: dict[str, list[str]] = {}
    for p in image_paths:
        labels = await _image_label_neighbors(p.name)
        if labels:
            old_labels[p.name] = labels

    await purge_image_chunks(image_paths)

    for p in image_paths:
        if await graph.has_node(p.name):
            try:
                await delete_entity_full(p.name)
            except Exception as e:
                print(f"[reindex_images] 删除图片实体 {p.name} 失败：{type(e).__name__}: {e}", flush=True)

    # 重新读取磁盘上最新的说明文本
    pairs: list[tuple[Path, Path, str]] = []
    for p in image_paths:
        txt_path = p.with_suffix(".txt")
        if not txt_path.is_file():
            continue
        desc = txt_path.read_text(encoding="utf-8-sig").strip()
        if not desc:
            continue
        pairs.append((p.resolve(), txt_path.resolve(), desc))

    # 清理不再被任何图片引用的旧标签实体；仍被其它图片使用的改写描述指向存活图片
    new_labels: set[str] = set()
    for _, _, desc in pairs:
        new_labels.update(split_labels(desc))
    reindexed_names = {p.name for p in image_paths}
    for labels in old_labels.values():
        for label in labels:
            if label in new_labels or label in keep:
                continue
            survivor = _find_surviving_image_for_label(label, reindexed_names)
            if survivor is not None:
                # 标签仍被其它图片使用：保留节点，但把描述改指向存活图片
                sp, sdesc = survivor
                try:
                    await graph.upsert_node(
                        label,
                        {
                            "entity_id": label,
                            "entity_type": "description",
                            "description": f"图片 {sp.name}（路径：{sp}）的文字说明：{sdesc}",
                            "source_id": "manual_creation",
                            "file_path": str(sp),
                        },
                    )
                except Exception as e:
                    print(f"[reindex_images] 更新标签实体 {label} 失败：{type(e).__name__}: {e}", flush=True)
                continue
            if await graph.has_node(label):
                try:
                    await delete_entity_full(label)
                except Exception as e:
                    print(f"[reindex_images] 清理标签实体 {label} 失败：{type(e).__name__}: {e}", flush=True)

    if not pairs:
        return []
    custom_kg = build_custom_kg(pairs)
    await rag.ainsert_custom_kg(custom_kg)
    return [str(pr[0]) for pr in pairs]


def _rename_image_files(image_path: Path, new_stem: str) -> Path | None:
    """图片节点改名时同步改文件名（保留原扩展名），让实体名与文件名保持一致。"""
    suffix = image_path.suffix
    new_path = image_path.with_name(f"{new_stem}{suffix}")
    if new_path == image_path:
        return image_path
    try:
        image_path.rename(new_path)
        txt_path = image_path.with_suffix(".txt")
        if txt_path.is_file():
            txt_path.rename(new_path.with_suffix(".txt"))
    except OSError as e:
        print(f"[_rename_image_files] 改名 {image_path.name} 失败：{e}", flush=True)
        return None
    return new_path


async def sync_entity_images(
    name: str,
    updates: dict,
    images: list[Path],
    node_type: str,
) -> dict:
    """节点修改时的图片联动处理：把改名 / 新说明同步到图片，并重新入库。

    - 图片节点（entity_type=image）改描述：把新描述写回同名 txt，重新生成 chunk 与实体
    - 标签节点改名：把图片说明里的旧标签换成新标签，重新生成 chunk 与实体
    """
    new_name = str(updates.get("entity_name") or name).strip() or name
    renamed = new_name != name
    new_desc = updates.get("description")

    synced: list[Path] = []
    changed_texts: list[str] = []
    for image_path in images:
        target = image_path
        if renamed and node_type == "image":
            # 图片节点改名：先清掉旧路径的 chunk，再同步改文件名
            await purge_image_chunks([image_path])
            target = _rename_image_files(image_path, new_name) or image_path
        txt_path = target.with_suffix(".txt")
        old_txt = txt_path.read_text(encoding="utf-8-sig").strip() if txt_path.is_file() else ""
        new_txt = old_txt
        if node_type == "image" and new_desc is not None:
            normalized = _normalize_image_desc(new_desc)
            if normalized:
                new_txt = normalized
        if renamed and node_type != "image":
            new_txt = _replace_label(new_txt, name, new_name)
        new_txt = new_txt.strip()
        if not new_txt:
            continue
        if new_txt != old_txt:
            txt_path.parent.mkdir(parents=True, exist_ok=True)
            txt_path.write_text(new_txt, encoding="utf-8")
            changed_texts.append(str(txt_path))
        synced.append(target)

    reindexed = await reindex_images(synced, keep_labels={name, new_name})
    return {
        "images": [str(p) for p in synced],
        "texts": changed_texts,
        "reindexed": reindexed,
    }


async def cleanup_entity_images(name: str, protected: set[str] | None = None) -> dict:
    """节点删除时的图片联动清理：归档磁盘文件 + 清 chunk + 删图片实体与失效标签。

    调用方需持有 upload_lock，并在删除目标实体之前调用。
    """
    graph = rag.chunk_entity_relation_graph
    keep = set(protected or set()) | {name}

    images = await collect_entity_images(name)
    if not images:
        return {"images": [], "moved": [], "chunks": 0, "entities": [], "labels": []}

    # 先记下标签邻居（图片实体删掉后就拿不到了）
    label_map: dict[str, list[str]] = {}
    for p in images:
        labels = await _image_label_neighbors(p.name)
        if labels:
            label_map[p.name] = labels

    moved = await remove_image_files(images)
    chunks = await purge_image_chunks(images)

    # 删除图片实体（连带清理关系、实体向量、entity_chunks 痕迹）
    deleted_entities: list[str] = []
    for p in images:
        if await graph.has_node(p.name):
            try:
                res = await delete_entity_full(p.name)
                if res.status_code == 200:
                    deleted_entities.append(p.name)
            except Exception as e:
                print(f"[cleanup_entity_images] 删除图片实体 {p.name} 失败：{type(e).__name__}: {e}", flush=True)

    # 清理只由被删图片支撑的标签实体；仍被其它图片使用的改写描述指向存活图片
    removed_names = {p.name for p in images}
    pruned_labels: list[str] = []
    kept_labels: list[str] = []
    for labels in label_map.values():
        for label in labels:
            if label in pruned_labels or label in kept_labels or label in keep:
                continue
            survivor = _find_surviving_image_for_label(label, removed_names)
            if survivor is None:
                if await graph.has_node(label):
                    try:
                        res = await delete_entity_full(label)
                        if res.status_code == 200:
                            pruned_labels.append(label)
                    except Exception as e:
                        print(f"[cleanup_entity_images] 清理标签实体 {label} 失败：{type(e).__name__}: {e}", flush=True)
            else:
                kept_labels.append(label)
                sp, sdesc = survivor
                try:
                    await graph.upsert_node(
                        label,
                        {
                            "entity_id": label,
                            "entity_type": "description",
                            "description": f"图片 {sp.name}（路径：{sp}）的文字说明：{sdesc}",
                            "source_id": "manual_creation",
                            "file_path": str(sp),
                        },
                    )
                except Exception as e:
                    print(f"[cleanup_entity_images] 更新标签实体 {label} 失败：{type(e).__name__}: {e}", flush=True)

    return {
        "images": [str(p) for p in images],
        "moved": moved,
        "chunks": chunks,
        "entities": deleted_entities,
        "labels": pruned_labels,
    }


_PORTABLE_ENV_FIXED = False


def ensure_mineru_on_path() -> None:
    """将便携 Scripts 加入 PATH，并自愈拷贝/换机后启动器内嵌的旧路径。"""
    global _PORTABLE_ENV_FIXED
    if not _PORTABLE_ENV_FIXED:
        _PORTABLE_ENV_FIXED = True
        try:
            import fix_portable_env
            fix_portable_env.fix_launchers()
        except Exception:
            pass
    scripts = str(Path(sys.executable).resolve().parent / "Scripts")
    if os.path.isdir(scripts) and scripts not in os.environ.get("PATH", ""):
        os.environ["PATH"] = scripts + os.pathsep + os.environ.get("PATH", "")


def build_vision_model_func():
    """视觉函数：模型 / 地址 / 密钥取自 .env（RAG-anything 图片与表格解析用）。"""
    from lightrag.llm.openai import openai_complete_if_cache
    from raganything.image_signature import image_mime_type

    def strip_think(text):
        if isinstance(text, str):
            return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip() or text
        return text

    def vision_model_func(
        prompt, system_prompt=None, history_messages=[], image_data=None, messages=None, **kwargs
    ):
        # 运行时读取，网页端修改视觉模型配置后无需重启即可生效
        vision_model = config.VISION_MODEL
        if messages:
            return strip_think(
                openai_complete_if_cache(
                    vision_model, "", messages=messages,
                    api_key=config.VISION_API_KEY, base_url=config.VISION_HOST, **kwargs,
                )
            )
        if image_data:
            mime = image_mime_type(base64.b64decode(image_data[:24])) or "image/jpeg"
            msgs = []
            if system_prompt:
                msgs.append({"role": "system", "content": system_prompt})
            msgs.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_data}"}},
                ],
            })
            return strip_think(
                openai_complete_if_cache(
                    vision_model, "", messages=msgs,
                    api_key=config.VISION_API_KEY, base_url=config.VISION_HOST, **kwargs,
                )
            )
        return rag.llm_model_func(prompt, system_prompt, history_messages, **kwargs)

    return vision_model_func


def build_rag_anything():
    """复用当前已初始化的 LightRAG 实例，避免多实例读写冲突。"""
    from raganything import RAGAnything, RAGAnythingConfig

    ra_config = RAGAnythingConfig(
        working_dir=str(config.WORKING_DIR),
        parser="mineru",
        parse_method="auto",
        enable_image_processing=True,
        enable_table_processing=True,
        enable_equation_processing=True,
    )
    return RAGAnything(
        lightrag=rag,
        config=ra_config,
        llm_model_func=rag.llm_model_func,
        vision_model_func=build_vision_model_func(),
        embedding_func=rag.embedding_func,
    )


def extract_plain_text(path: Path) -> str:
    """提取非 PDF 文档的纯文本 / Markdown 内容。"""
    ext = path.suffix.lower()
    if ext in (".txt", ".md", ".csv", ".json"):
        return path.read_text(encoding="utf-8-sig", errors="replace")
    if ext == ".docx":
        import mammoth

        with path.open("rb") as f:
            return mammoth.convert_to_markdown(f).value
    if ext == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append(f"# 工作表：{ws.title}")
            for row in ws.iter_rows(values_only=True):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    if ext == ".pptx":
        from pptx import Presentation

        prs = Presentation(str(path))
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            parts.append(f"# 第 {i} 页")
            for shape in slide.shapes:
                if shape.has_text_frame and shape.text.strip():
                    parts.append(shape.text.strip())
        return "\n".join(parts)
    raise ValueError(f"不支持的文件类型：{ext}")


async def get_stats() -> dict:
    graph = rag.chunk_entity_relation_graph
    return {
        "nodes": len(await graph.get_all_nodes()),
        "edges": len(await graph.get_all_edges()),
        "images": len(image_index),
        "working_dir": str(config.WORKING_DIR),
        "graph_storage": config.GRAPH_STORAGE,
        "graph_backend": "Neo4j" if config.GRAPH_STORAGE == "Neo4JStorage" else "本地文件 (NetworkX)",
    }


GRAPH_BACKUP_DIR = config.WORKING_DIR / "backups"
GRAPH_BACKUP_KEEP = 5
GRAPH_BACKUP_FILES = (
    "graph_chunk_entity_relation.graphml",
    "vdb_entities.json",
    "vdb_relationships.json",
)


async def backup_graph_storage() -> str | None:
    """图谱写操作前备份：NetworkX 备份 GraphML + 向量库；Neo4j 导出节点/边 JSON 快照。

    保留最近 5 份，误删时可用于恢复。备份失败不阻断业务写入。
    """
    try:
        GRAPH_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        dest_dir = GRAPH_BACKUP_DIR / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest_dir.mkdir(exist_ok=True)
        if config.GRAPH_STORAGE == "Neo4JStorage":
            graph = rag.chunk_entity_relation_graph
            nodes, edges = await asyncio.gather(graph.get_all_nodes(), graph.get_all_edges())
            import json

            (dest_dir / "neo4j_graph_snapshot.json").write_text(
                json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            for name in GRAPH_BACKUP_FILES:
                src = config.WORKING_DIR / name
                if src.is_file():
                    shutil.copy2(src, dest_dir / name)
        old_dirs = sorted((d for d in GRAPH_BACKUP_DIR.iterdir() if d.is_dir()), reverse=True)
        for old in old_dirs[GRAPH_BACKUP_KEEP:]:
            shutil.rmtree(old, ignore_errors=True)
        return str(dest_dir)
    except Exception as e:
        print(f"[backup_graph_storage] 备份失败（不影响写入）：{type(e).__name__}: {e}", flush=True)
        return None


ENV_LINE_RE = re.compile(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$")


def update_env_file(updates: dict[str, str]) -> None:
    """按 key 更新 .env 中的指定项，保留其他变量、注释和行尾注释。"""
    env_path = config.ENV_FILE
    lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = ENV_LINE_RE.match(line)
        if m and m.group(2) in updates:
            key = m.group(2)
            seen.add(key)
            rest = m.group(4)
            comment = ""
            if "#" in rest:
                idx = rest.index("#")
                if idx == 0 or rest[idx - 1].isspace():
                    comment = "  " + rest[idx:].strip()
            value = updates[key].replace("\r", " ").replace("\n", " ").strip()
            out.append(f"{m.group(1)}{key}{m.group(3)}{value}{comment}")
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in seen:
            clean = value.replace("\r", " ").replace("\n", " ").strip()
            out.append(f"{key}={clean}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


async def reload_rag_instance() -> None:
    """重建 LightRAG 实例并刷新图片索引（不调用旧实例 finalize，避免旧内存覆盖新数据）。"""
    global rag
    async with upload_lock:
        rag = build_lightrag()
        await init_rag(rag)
        await build_image_index()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global rag
    rag = build_lightrag()
    await init_rag(rag)
    await build_image_index()
    yield


app = FastAPI(title="Knowledge Graph Chat", lifespan=lifespan)
app.add_middleware(AuthMiddleware)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


class ChatRequest(BaseModel):
    query: str
    mode: str = "hybrid"


class GraphNodeCreate(BaseModel):
    entity_name: str
    entity_type: str = "UNKNOWN"
    description: str
    source_id: str = "manual_creation"
    file_path: str = "manual_creation"


class GraphNodeUpdate(BaseModel):
    entity_name: str
    new_name: str | None = None
    entity_type: str | None = None
    description: str | None = None
    source_id: str | None = None
    file_path: str | None = None


class GraphNodeDelete(BaseModel):
    entity_name: str


class GraphEdgeCreate(BaseModel):
    src_id: str
    tgt_id: str
    description: str
    keywords: str = ""
    weight: float = 1.0
    source_id: str = "manual_creation"
    file_path: str = "manual_creation"


class GraphEdgeUpdate(BaseModel):
    source: str
    target: str
    new_source: str | None = None
    new_target: str | None = None
    description: str | None = None
    keywords: str | None = None
    weight: float | None = None
    source_id: str | None = None
    file_path: str | None = None


class GraphEdgeDelete(BaseModel):
    source: str
    target: str


class ModelConfigItem(BaseModel):
    host: str = ""
    api_key: str = ""
    model: str = ""
    dim: int | None = None


class GraphStorageConfig(BaseModel):
    backend: str = "NetworkXStorage"
    uri: str = "bolt://127.0.0.1:7687"
    username: str = "neo4j"
    password: str = ""
    database: str = "neo4j"
    workspace: str = "base"


class ModelConfigRequest(BaseModel):
    llm: ModelConfigItem
    vision: ModelConfigItem
    embedding: ModelConfigItem
    graph: GraphStorageConfig | None = None


def find_candidates(context: str) -> list[tuple[Path, str]]:
    candidates: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for raw in extract_image_paths(context or ""):
        p = known_paths.get(raw)
        if p is None:
            p = known_paths.get(Path(raw).name)
        if p is None:
            from image_rag import resolve_image_path

            p = resolve_image_path(raw, known_paths)
        if p and p not in seen:
            seen.add(p)
            entry = image_index.get(image_key(p), {})
            candidates.append((p, entry.get("desc", "")))
    return candidates


def keyword_fallback(query: str) -> list[tuple[Path, str]]:
    keywords = [k for k in re.split(r"\s+", query.strip()) if k]
    if not keywords:
        return []
    return [
        (entry["path"], entry["desc"])
        for entry in image_index.values()
        if any(k in entry["desc"] or k in entry["path"].name for k in keywords)
    ]


@app.get("/", response_class=HTMLResponse)
async def index():
    return FileResponse(WEB_DIR / "index.html")


_LOGIN_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>XDRess 知识图谱 · 登录</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: "Segoe UI", "Microsoft YaHei", sans-serif; min-height: 100vh;
         display: flex; align-items: center; justify-content: center;
         background: linear-gradient(135deg, #1e3a5f 0%, #0f172a 100%); }
  .card { background: #fff; border-radius: 14px; padding: 40px 36px; width: 360px;
          box-shadow: 0 20px 60px rgba(0,0,0,.35); }
  h1 { font-size: 20px; color: #0f172a; margin-bottom: 6px; }
  .sub { font-size: 13px; color: #64748b; margin-bottom: 24px; }
  input { width: 100%; padding: 12px 14px; border: 1px solid #cbd5e1; border-radius: 8px;
          font-size: 14px; outline: none; }
  input:focus { border-color: #2563eb; }
  button { width: 100%; margin-top: 16px; padding: 12px; border: none; border-radius: 8px;
           background: #2563eb; color: #fff; font-size: 15px; cursor: pointer; }
  button:hover { background: #1d4ed8; }
  .err { color: #dc2626; font-size: 13px; margin-top: 12px; display: none; }
</style>
</head>
<body>
  <div class="card">
    <h1>XDRess 知识图谱</h1>
    <div class="sub">该服务已开放公网访问，请输入访问口令</div>
    <form method="post" action="/login">
      <input type="password" name="token" placeholder="访问口令" autofocus required />
      <button type="submit">进入</button>
    </form>
    <div class="err" id="err">口令错误，请重试</div>
  </div>
  <script>
    if (location.search.includes('error')) document.getElementById('err').style.display = 'block';
  </script>
</body>
</html>"""


@app.get("/login", response_class=HTMLResponse)
async def login_page():
    if not _auth_enabled():
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(_LOGIN_PAGE)


@app.post("/login")
async def login(request: Request):
    if not _auth_enabled():
        return RedirectResponse("/", status_code=302)
    form = await request.form()
    token = str(form.get("token") or "")
    if hmac.compare_digest(token, ACCESS_TOKEN):
        resp = RedirectResponse("/", status_code=302)
        resp.set_cookie(AUTH_COOKIE, _auth_cookie_value(), httponly=True, samesite="lax", max_age=86400)
        return resp
    return RedirectResponse("/login?error=1", status_code=302)


@app.get("/logout")
async def logout():
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(AUTH_COOKIE)
    return resp


@app.get("/api/status")
async def status():
    return await get_stats()


@app.post("/api/reload")
async def reload_graph():
    """从 rag_storage 重新加载图谱（适用于 9621 / test.py 等其他进程导入后同步）。"""
    await reload_rag_instance()
    return {"status": "ok", "stats": await get_stats()}


def get_model_config() -> dict:
    """返回当前三组模型配置（取自 config.py，与 .env 保持一致）。"""
    return {
        "llm": {
            "host": config.LLM_HOST,
            "api_key": config.LLM_API_KEY,
            "model": config.LLM_MODEL,
        },
        "vision": {
            "host": config.VISION_HOST,
            "api_key": config.VISION_API_KEY,
            "model": config.VISION_MODEL,
        },
        "embedding": {
            "host": config.EMBEDDING_HOST,
            "api_key": config.EMBEDDING_API_KEY,
            "model": config.EMBEDDING_MODEL,
            "dim": config.EMBEDDING_DIM,
        },
        "graph": {
            "backend": config.GRAPH_STORAGE,
            "uri": config.NEO4J_URI,
            "username": config.NEO4J_USERNAME,
            "password": config.NEO4J_PASSWORD,
            "database": config.NEO4J_DATABASE,
            "workspace": config.NEO4J_WORKSPACE,
        },
        "env_file": str(config.ENV_FILE),
    }


def test_neo4j_connection(uri: str, username: str, password: str, database: str) -> None:
    """保存 Neo4j 配置前先验证连通性，避免把不可用的配置写进 .env。"""
    try:
        from neo4j import GraphDatabase
    except ImportError:
        raise HTTPException(status_code=400, detail="缺少 neo4j Python 驱动，无法切换到 Neo4j")
    driver = None
    try:
        driver = GraphDatabase.driver(
            uri, auth=(username, password), connection_timeout=5, max_connection_lifetime=30
        )
        with driver.session(database=database) as session:
            session.run("RETURN 1 AS ok").consume()
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail=f"Neo4j 连接失败（{uri} / 数据库 {database}）：{type(e).__name__}: {e}",
        )
    finally:
        if driver is not None:
            driver.close()


@app.get("/api/config")
async def get_config():
    return get_model_config()


@app.post("/api/config")
async def save_config(req: ModelConfigRequest):
    """保存三组模型配置到 .env，并立即热更新当前服务（失败自动回滚）。"""
    global rag
    for label, item in (("文本大模型", req.llm), ("视觉大模型", req.vision), ("嵌入模型", req.embedding)):
        if not item.host.strip():
            raise HTTPException(status_code=400, detail=f"{label}的 HOST 不能为空")
        if not item.model.strip():
            raise HTTPException(status_code=400, detail=f"{label}的 MODEL 不能为空")
    updates = {
        "LLM_BINDING_HOST": req.llm.host.strip(),
        "LLM_BINDING_API_KEY": req.llm.api_key.strip(),
        "LLM_MODEL": req.llm.model.strip(),
        "VISION_BINDING_HOST": req.vision.host.strip(),
        "VISION_BINDING_API_KEY": req.vision.api_key.strip(),
        "VISION_MODEL": req.vision.model.strip(),
        "EMBEDDING_BINDING_HOST": req.embedding.host.strip(),
        "EMBEDDING_BINDING_API_KEY": req.embedding.api_key.strip(),
        "EMBEDDING_MODEL": req.embedding.model.strip(),
    }
    if req.embedding.dim is not None:
        try:
            dim = int(req.embedding.dim)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="嵌入维度必须是正整数")
        if dim <= 0:
            raise HTTPException(status_code=400, detail="嵌入维度必须是正整数")
        updates["EMBEDDING_DIM"] = str(dim)

    if req.graph is not None:
        g = req.graph
        backend = config.normalize_graph_storage(g.backend)
        updates["LIGHTRAG_GRAPH_STORAGE"] = backend
        if backend == "Neo4JStorage":
            uri, username, password = g.uri.strip(), g.username.strip(), g.password.strip()
            database = g.database.strip() or "neo4j"
            if not uri:
                raise HTTPException(status_code=400, detail="Neo4j URI 不能为空")
            if not username:
                raise HTTPException(status_code=400, detail="Neo4j 用户名不能为空")
            test_neo4j_connection(uri, username, password, database)
            updates.update({
                "NEO4J_URI": uri,
                "NEO4J_USERNAME": username,
                "NEO4J_PASSWORD": password,
                "NEO4J_DATABASE": database,
                "NEO4J_WORKSPACE": g.workspace.strip() or "base",
            })

    env_path = config.ENV_FILE
    async with upload_lock:
        old_text = env_path.read_text(encoding="utf-8-sig")
        old_rag = rag
        try:
            update_env_file(updates)
            config.reload_models()
            rag = build_lightrag()
            await init_rag(rag)
            await build_image_index()
        except Exception as e:
            env_path.write_text(old_text, encoding="utf-8")
            config.reload_models()
            rag = old_rag
            raise HTTPException(
                status_code=500,
                detail=f"应用新配置失败，已回滚 .env：{type(e).__name__}: {e}",
            )
    return {"status": "ok", "config": get_model_config(), "stats": await get_stats()}


# ---------------------------------------------------------------------------
# 知识图谱可视化 / 节点与边 CRUD（直接调用 LightRAG 官方图 API，自动同步向量库）
# ---------------------------------------------------------------------------


@app.get("/api/graph")
async def get_graph():
    """返回完整图谱（节点 + 边及其属性），供网页知识图谱视图渲染。"""
    graph = rag.chunk_entity_relation_graph
    nodes, edges = await asyncio.gather(graph.get_all_nodes(), graph.get_all_edges())
    return {"nodes": nodes, "edges": edges, "stats": await get_stats()}


@app.post("/api/graph/nodes")
async def create_graph_node(req: GraphNodeCreate):
    name = req.entity_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="实体名称不能为空")
    if not req.description.strip():
        raise HTTPException(status_code=400, detail="实体描述不能为空")
    async with upload_lock:
        if await rag.chunk_entity_relation_graph.has_node(name):
            raise HTTPException(status_code=409, detail=f"节点重复：「{name}」已存在于图谱中，不能新增")
        await backup_graph_storage()
        try:
            await rag.acreate_entity(
                name,
                {
                    "entity_type": req.entity_type.strip() or "UNKNOWN",
                    "description": req.description.strip(),
                    "source_id": req.source_id.strip() or "manual_creation",
                    "file_path": req.file_path.strip() or "manual_creation",
                },
            )
        except ValueError as e:
            if "already exists" in str(e):
                raise HTTPException(status_code=409, detail=f"节点重复：「{name}」已存在于图谱中，不能新增")
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"新增节点失败：{type(e).__name__}: {e}")
        await build_image_index()
    return {"status": "ok", "entity_name": name, "stats": await get_stats()}


@app.put("/api/graph/nodes")
async def update_graph_node(req: GraphNodeUpdate):
    old_name = req.entity_name.strip()
    updates: dict[str, str] = {}
    if req.new_name is not None and req.new_name.strip() != old_name:
        new_name = req.new_name.strip()
        if not new_name:
            raise HTTPException(status_code=400, detail="新实体名称不能为空")
        updates["entity_name"] = new_name
    for field in ("entity_type", "description", "source_id", "file_path"):
        val = getattr(req, field)
        if val is not None:
            updates[field] = val.strip()
    if "description" in updates and not updates["description"]:
        raise HTTPException(status_code=400, detail="实体描述不能为空")
    if not updates:
        raise HTTPException(status_code=400, detail="没有需要修改的字段")
    async with upload_lock:
        graph = rag.chunk_entity_relation_graph
        if not await graph.has_node(old_name):
            raise HTTPException(status_code=404, detail=f"节点不存在：{old_name}")
        await backup_graph_storage()
        node_attrs = await graph.get_node(old_name) or {}
        node_type = str(node_attrs.get("entity_type") or "").lower()
        # 修改前先收集关联图片（改名后实体名变化，需以旧名为准查找）
        images = await collect_entity_images(old_name)
        try:
            await rag.aedit_entity(old_name, updates, allow_rename=True, allow_merge=False)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"修改节点失败：{type(e).__name__}: {e}")
        # 图片联动：改名 / 改说明后同步图片的 txt，并重建该图片的 chunk 与图谱实体
        image_sync: dict = {"images": [], "texts": [], "reindexed": []}
        if images:
            image_sync = await sync_entity_images(old_name, updates, images, node_type)
        await build_image_index()
    return {
        "status": "ok",
        "entity_name": updates.get("entity_name", old_name),
        "image_sync": image_sync,
        "image_cleanup": image_sync,
        "stats": await get_stats(),
    }


@app.delete("/api/graph/nodes")
async def delete_graph_node(req: GraphNodeDelete):
    name = req.entity_name.strip()
    async with upload_lock:
        await backup_graph_storage()
        # 删除实体前先收集关联图片（get_node_edges 依赖实体还在）
        image_cleanup = await cleanup_entity_images(name)
        # 用 delete_entity_full 而非 rag.adelete_by_entity：
        # 后者未传 entity_chunks / relation_chunks，删完 entity_chunks 里还会残留实体名
        res = await delete_entity_full(name)
        if res.status_code not in (200, 404):
            raise HTTPException(status_code=res.status_code or 400, detail=res.message)
        await build_image_index()
    return {
        "status": "ok",
        "message": res.message,
        "image_cleanup": image_cleanup,
        "stats": await get_stats(),
    }


@app.post("/api/graph/edges")
async def create_graph_edge(req: GraphEdgeCreate):
    src, tgt = req.src_id.strip(), req.tgt_id.strip()
    if not src or not tgt:
        raise HTTPException(status_code=400, detail="边的起点和终点不能为空")
    if src == tgt:
        raise HTTPException(status_code=400, detail="起点和终点不能相同")
    if not req.description.strip():
        raise HTTPException(status_code=400, detail="关系描述不能为空")
    async with upload_lock:
        graph = rag.chunk_entity_relation_graph
        if not await graph.has_node(src) or not await graph.has_node(tgt):
            raise HTTPException(status_code=404, detail="起点或终点节点不存在")
        if await graph.has_edge(src, tgt):
            raise HTTPException(status_code=400, detail=f"关系已存在：{src} — {tgt}")
        await backup_graph_storage()
        try:
            await rag.acreate_relation(
                src,
                tgt,
                {
                    "description": req.description.strip(),
                    "keywords": req.keywords.strip(),
                    "weight": req.weight,
                    "source_id": req.source_id.strip() or "manual_creation",
                    "file_path": req.file_path.strip() or "manual_creation",
                },
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"新增关系失败：{type(e).__name__}: {e}")
        await build_image_index()
    return {"status": "ok", "source": src, "target": tgt, "stats": await get_stats()}


@app.put("/api/graph/edges")
async def update_graph_edge(req: GraphEdgeUpdate):
    old_src, old_tgt = req.source.strip(), req.target.strip()
    new_src = (req.new_source.strip() if req.new_source is not None else old_src)
    new_tgt = (req.new_target.strip() if req.new_target is not None else old_tgt)
    if not new_src or not new_tgt:
        raise HTTPException(status_code=400, detail="边的起点和终点不能为空")
    if new_src == new_tgt:
        raise HTTPException(status_code=400, detail="起点和终点不能相同")
    updates: dict[str, object] = {}
    for field in ("description", "keywords", "source_id", "file_path"):
        val = getattr(req, field)
        if val is not None:
            updates[field] = val.strip()
    if req.weight is not None:
        updates["weight"] = float(req.weight)
    if "description" in updates and not updates["description"]:
        raise HTTPException(status_code=400, detail="关系描述不能为空")
    endpoints_changed = (new_src, new_tgt) != (old_src, old_tgt)
    if not updates and not endpoints_changed:
        raise HTTPException(status_code=400, detail="没有需要修改的字段")
    async with upload_lock:
        graph = rag.chunk_entity_relation_graph
        if not await graph.has_edge(old_src, old_tgt):
            raise HTTPException(status_code=404, detail=f"关系不存在：{old_src} — {old_tgt}")
        if endpoints_changed:
            if not await graph.has_node(new_src) or not await graph.has_node(new_tgt):
                raise HTTPException(status_code=404, detail="新的起点或终点节点不存在")
            if await graph.has_edge(new_src, new_tgt):
                raise HTTPException(status_code=400, detail=f"目标关系已存在：{new_src} — {new_tgt}")
        await backup_graph_storage()
        try:
            if endpoints_changed:
                # LightRAG 的 aedit_relation 不支持改端点：合并属性后删旧边、建新边
                old_data = await graph.get_edge(old_src, old_tgt) or {}
                merged = {**old_data, **updates}
                res = await rag.adelete_by_relation(old_src, old_tgt)
                if res.status_code != 200:
                    raise HTTPException(status_code=res.status_code or 400, detail=res.message)
                await rag.acreate_relation(
                    new_src,
                    new_tgt,
                    {
                        "description": str(merged.get("description") or ""),
                        "keywords": str(merged.get("keywords") or ""),
                        "weight": float(merged.get("weight") or 1.0),
                        "source_id": str(merged.get("source_id") or "manual_creation"),
                        "file_path": str(merged.get("file_path") or "manual_creation"),
                    },
                )
            else:
                await rag.aedit_relation(old_src, old_tgt, updates)
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"修改关系失败：{type(e).__name__}: {e}")
        await build_image_index()
    return {
        "status": "ok",
        "source": new_src,
        "target": new_tgt,
        "stats": await get_stats(),
    }


@app.delete("/api/graph/edges")
async def delete_graph_edge(req: GraphEdgeDelete):
    src, tgt = req.source.strip(), req.target.strip()
    async with upload_lock:
        await backup_graph_storage()
        res = await rag.adelete_by_relation(src, tgt)
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code or 400, detail=res.message)
        await build_image_index()
    return {"status": "ok", "message": res.message, "stats": await get_stats()}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    raw_name = Path(file.filename or "").name
    ext = Path(raw_name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型：{ext or '无扩展名'}；支持 {', '.join(sorted(ALLOWED_EXTS))}",
        )
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="文件超过 50 MB 限制")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / raw_name
    if dest.exists():
        dest = UPLOAD_DIR / f"{Path(raw_name).stem}_{hashlib.md5(content).hexdigest()[:6]}{ext}"
    dest.write_bytes(content)

    total_stages = 4
    try:
        async with upload_lock:
            set_upload_stage(raw_name, "排队等待中（前一个任务处理完即开始）", 1, total_stages)
            try:
                if ext == ".pdf":
                    set_upload_stage(raw_name, "MinerU 多模态解析（版面/图片/表格）", 2, total_stages)
                    ensure_mineru_on_path()
                    ra = build_rag_anything()
                    await ra.process_document_complete(
                        file_path=str(dest),
                        output_dir=str(BASE_DIR / "output"),
                        parse_method="auto",
                    )
                    method = "MinerU 多模态解析"
                else:
                    set_upload_stage(raw_name, "抽取文本内容", 2, total_stages)
                    text = extract_plain_text(dest)
                    if not text.strip():
                        raise ValueError("未能从文件中提取到文本内容")
                    set_upload_stage(raw_name, "LLM 抽取实体关系并写入图谱（耗时较长）", 3, total_stages)
                    await rag.ainsert(text)
                    method = "文本抽取"
                set_upload_stage(raw_name, "构建图片索引", 4, total_stages)
                await build_image_index()
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"入库失败：{type(e).__name__}: {e}")
    finally:
        clear_upload_progress()

    return {
        "status": "ok",
        "filename": raw_name,
        "method": method,
        "saved": str(dest),
        "stats": await get_stats(),
    }


@app.post("/api/upload/images")
async def upload_images(files: list[UploadFile] = File(...)):
    """上传图片与同名 txt 说明，保存到 input/images/，按 txt 说明写入知识图谱。

    配对规则：10.jpg + 10.txt（同主文件名）。图片本身不经 MinerU / VLM 解析。
    """
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    saved_images: dict[str, Path] = {}
    desc_by_stem: dict[str, str] = {}
    errors: list[str] = []

    for f in files:
        raw_name = Path(f.filename or "").name
        ext = Path(raw_name).suffix.lower()
        if ext not in IMAGE_EXTS and ext != ".txt":
            errors.append(f"{raw_name}：不支持的类型（仅支持图片与 txt）")
            continue
        content = await f.read()
        if not content:
            errors.append(f"{raw_name}：文件为空")
            continue
        if len(content) > MAX_UPLOAD_SIZE:
            errors.append(f"{raw_name}：超过 50 MB 限制")
            continue
        stem = Path(raw_name).stem
        dest = IMAGE_DIR / f"{stem}{ext}"
        dest.write_bytes(content)
        if ext == ".txt":
            desc_by_stem[stem] = content.decode("utf-8-sig", errors="replace").strip()
        else:
            saved_images[stem] = dest

    pairs: list[tuple[Path, Path, str]] = []
    skipped: list[str] = []
    for stem, img_path in saved_images.items():
        txt_path = IMAGE_DIR / f"{stem}.txt"
        desc = desc_by_stem.get(stem)
        if desc is None and txt_path.is_file():
            desc = txt_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        if not desc:
            skipped.append(f"{img_path.name}：缺少同名 {stem}.txt 或说明为空")
            continue
        pairs.append((img_path.resolve(), txt_path.resolve(), desc))

    # 仅上传 txt 时，若 input/images 下已有同名图片，则一并重新入库
    for stem, desc in desc_by_stem.items():
        if stem in saved_images or not desc:
            continue
        for ext in IMAGE_EXTS:
            existing = IMAGE_DIR / f"{stem}{ext}"
            if existing.is_file():
                pairs.append(
                    (existing.resolve(), (IMAGE_DIR / f"{stem}.txt").resolve(), desc)
                )
                break

    if not pairs:
        detail = "没有可入库的「图片 + 同名 txt」配对"
        if skipped or errors:
            detail += "：" + "；".join(skipped + errors)
        raise HTTPException(status_code=400, detail=detail)

    names = "、".join(p[0].name for p in pairs)
    total_stages = 3
    try:
        async with upload_lock:
            set_upload_stage(names, "排队等待中（前一个任务处理完即开始）", 1, total_stages)
            try:
                set_upload_stage(names, "构建图片知识图谱（图片 + txt 配对）", 2, total_stages)
                kg = build_custom_kg(pairs)
                set_upload_stage(names, "写入知识图谱存储", 3, total_stages)
                await rag.ainsert_custom_kg(kg)
                await build_image_index()
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"入库失败：{type(e).__name__}: {e}")
    finally:
        clear_upload_progress()

    return {
        "status": "ok",
        "count": len(pairs),
        "images": [p[0].name for p in pairs],
        "saved_dir": str(IMAGE_DIR),
        "entities": len(kg["entities"]),
        "relationships": len(kg["relationships"]),
        "skipped": skipped,
        "errors": errors,
        "stats": await get_stats(),
    }


@app.get("/api/upload/progress")
async def upload_progress_endpoint():
    """查询当前入库任务的处理阶段（供前端轮询显示进度）。

    busy=True 时 elapsed 为从任务开始（含排队）累计的实时秒数；
    前端据此显示「阶段 x/y：{stage}（已用 xx 秒）」。
    """
    p = dict(upload_progress)
    if p["busy"]:
        p["elapsed"] = round(time.time() - _progress_ts, 1)
    return p


@app.post("/api/chat")
async def chat(req: ChatRequest):
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="请输入问题")
    mode = req.mode if req.mode in ("hybrid", "local", "global", "naive") else "hybrid"

    # 图谱检索上下文与文字回答并行执行
    context, answer = await asyncio.gather(
        rag.aquery(query, param=QueryParam(mode=mode, only_need_context=True)),
        rag.aquery(query, param=QueryParam(mode=mode), system_prompt=CHINESE_RESPONSE_PROMPT),
    )

    images = []
    if not CHITCHAT_RE.fullmatch(query.strip(r" !！?？。.，,\s")):
        candidates = find_candidates(context or "")
        if not candidates:
            candidates = keyword_fallback(query)
        ranked = await rank_hits(query, context or "", candidates, threshold=SIMILARITY_THRESHOLD)

        for path, desc, score in ranked:
            key = image_key(path)
            images.append(
                {
                    "key": key,
                    "name": path.name,
                    "path": str(path),
                    "desc": desc,
                    "score": round(score, 3),
                    "url": f"/api/image/{key}",
                }
            )

    return {"answer": answer, "images": images, "mode": mode}


@app.get("/api/image/{key}")
async def get_image(key: str):
    entry = image_index.get(key)
    if entry is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    path: Path = entry["path"]
    if not path.is_file():
        raise HTTPException(status_code=404, detail="图片文件已丢失")
    from raganything.image_signature import image_mime_type

    mime = image_mime_type(path.read_bytes()[:24]) or "image/png"
    return Response(content=path.read_bytes(), media_type=mime)


# ---------------------------------------------------------------------------
# AI 生图：根据提示词调用 DashScope 文生图（异步任务），下载落盘后供网页展示/下载
# ---------------------------------------------------------------------------
GENERATED_DIR = BASE_DIR / "output" / "generated"
GENERATED_DIR.mkdir(parents=True, exist_ok=True)
_gen_lock = threading.Lock()
_gen_counter = 0


def _gen_next_id() -> str:
    global _gen_counter
    with _gen_lock:
        _gen_counter += 1
        return f"gen-{int(time.time())}-{_gen_counter}"


def _dashscope_submit(prompt: str) -> str:
    """提交 DashScope 异步文生图任务，返回 task_id。"""
    import requests

    url = config.IMAGE_GEN_HOST.rstrip("/") + "/api/v1/services/aigc/text2image/image-synthesis"
    headers = {
        "Authorization": f"Bearer {config.LLM_API_KEY}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
    }
    body = {
        "model": config.IMAGE_GEN_MODEL,
        "input": {"prompt": prompt},
        "parameters": {"size": config.IMAGE_GEN_SIZE, "n": 1},
    }
    r = requests.post(url, headers=headers, json=body, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"提交生图任务失败 HTTP {r.status_code}: {r.text[:200]}")
    return r.json()["output"]["task_id"]


def _dashscope_poll(task_id: str, timeout: int = 180) -> str:
    """轮询任务直到成功，返回图片 URL。"""
    import requests

    url = config.IMAGE_GEN_HOST.rstrip("/") + f"/api/v1/tasks/{task_id}"
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"}
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = requests.get(url, headers=headers, timeout=30)
        out = r.json().get("output", {})
        status = out.get("task_status")
        if status == "SUCCEEDED":
            results = out.get("results") or []
            if not results or not results[0].get("url"):
                raise RuntimeError("生图成功但未返回图片 URL")
            return results[0]["url"]
        if status == "FAILED":
            raise RuntimeError(f"生图失败: {out.get('message') or r.text[:200]}")
        time.sleep(3)
    raise RuntimeError("生图超时（超过 180 秒）")


def _download_image(url: str, dest: Path) -> None:
    import requests

    r = requests.get(url, timeout=120)
    r.raise_for_status()
    dest.write_bytes(r.content)


class GenPromptRequest(BaseModel):
    messages: list[dict] = []


class GenImageRequest(BaseModel):
    prompt: str


@app.post("/api/gen/prompt")
async def gen_prompt(req: GenPromptRequest):
    """根据对话历史，用文本 LLM 生成一段文生图提示词。"""
    if not config.LLM_API_KEY:
        raise HTTPException(status_code=400, detail="未配置 LLM_API_KEY，无法生成提示词")
    history = req.messages[-12:]
    lines = []
    for m in history:
        role = "用户" if m.get("role") == "user" else "助手"
        lines.append(f"{role}: {str(m.get('content', ''))[:500]}")
    convo = "\n".join(lines) if lines else "（暂无对话）"
    system = (
        "你是一名文生图提示词专家。根据用户与知识图谱助手的对话内容，提炼出最适合用于文生图的画面描述。"
        "只输出一段提示词本身（中文为主，可含英文关键词），不要解释、不要编号、不要引号。"
        "提示词应包含主体、风格、构图、光线等要素，长度 40-120 字。"
    )
    user = f"对话内容：\n{convo}\n\n请输出文生图提示词："
    try:
        import requests

        r = requests.post(
            config.LLM_HOST.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {config.LLM_API_KEY}", "Content-Type": "application/json"},
            json={
                "model": config.LLM_MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": 0.7,
            },
            timeout=120,
        )
        if r.status_code != 200:
            raise RuntimeError(f"LLM 返回 HTTP {r.status_code}: {r.text[:200]}")
        text = r.json()["choices"][0]["message"]["content"].strip()
        # 去掉可能的引号包裹
        text = text.strip('"').strip("'").strip()
        return {"prompt": text}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生成提示词失败: {type(e).__name__}: {e}")


@app.post("/api/gen/image")
async def gen_image(req: GenImageRequest):
    """根据提示词文生图，下载落盘到 output/generated，返回可访问 URL。"""
    prompt = (req.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="提示词不能为空")
    if not config.LLM_API_KEY:
        raise HTTPException(status_code=400, detail="未配置 LLM_API_KEY，无法生图")
    try:
        task_id = _dashscope_submit(prompt)
        url = _dashscope_poll(task_id)
        gid = _gen_next_id()
        dest = GENERATED_DIR / f"{gid}.png"
        _download_image(url, dest)
        return {"status": "ok", "id": gid, "url": f"/api/gen/image/{gid}", "prompt": prompt}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生图失败: {type(e).__name__}: {e}")


@app.get("/api/gen/image/{gid}")
async def get_generated_image(gid: str):
    """返回已生成的图片二进制。"""
    if not re.fullmatch(r"gen-\d+-\d+", gid):
        raise HTTPException(status_code=400, detail="非法图片 ID")
    path = GENERATED_DIR / f"{gid}.png"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="图片不存在")
    return Response(content=path.read_bytes(), media_type="image/png")


if __name__ == "__main__":
    uvicorn.run(app, host=WEB_HOST, port=WEB_PORT)
