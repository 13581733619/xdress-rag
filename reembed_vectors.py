"""向量空间校准工具：更换嵌入模型后，把 rag_storage 里"旧向量空间"的记录重新嵌入。

背景
----
LightRAG 的向量库（rag_storage/vdb_*.json）里，每条记录同时存了：
  - content    : 送进嵌入模型的原文
  - vector     : base64(zlib(float16 向量))
  - matrix 行 : 与 vector 同一行对应的稠密矩阵（查询时做余弦点积）

换嵌入模型（例如本地 bge-m3 -> 阿里云 text-embedding-v3）之后，旧记录仍留在
旧的向量空间里，与新查询向量不在同一个空间，跨空间余弦相似度没有意义，
向量召回会静默失真。

本脚本的做法
------------
1. 备份 vdb_*.json
2. 按 file_path 分组，每组抽样 1 条，用当前配置的嵌入模型重新嵌入并比对余弦
3. 余弦 < 阈值 -> 判定该组属于旧向量空间，用当前模型重新嵌入该组全部记录
4. 同步更新 vector 与 matrix 两处，保持与 lightrag 写入时完全一致的格式

用法
----
    python reembed_vectors.py --dry-run     # 只体检，不写入
    python reembed_vectors.py               # 体检 + 修复（自动备份）
    python reembed_vectors.py --threshold 0.995
"""

import argparse
import asyncio
import base64
import json
import shutil
import sys
import time
import zlib
from collections import defaultdict
from pathlib import Path

import numpy as np

# config 必须先于 lightrag 导入：.env 要先加载
import config

from lightrag.llm.openai import openai_embed

VDB_NAMES = ["vdb_chunks.json", "vdb_entities.json", "vdb_relationships.json"]


def decode_vector(encoded: str) -> np.ndarray:
    """base64(zlib(float16)) -> float32 向量。"""
    raw = zlib.decompress(base64.b64decode(encoded))
    return np.frombuffer(raw, dtype=np.float16).astype(np.float32)


def encode_vector(vec: np.ndarray) -> str:
    """float32 向量 -> base64(zlib(float16))，与 lightrag 写入格式一致。"""
    return base64.b64encode(zlib.compress(vec.astype(np.float16).tobytes())).decode("utf-8")


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def normalize(vec: np.ndarray) -> np.ndarray:
    return vec / np.linalg.norm(vec)


async def embed_texts(texts: list[str]) -> np.ndarray:
    """用 .env 里配置的嵌入模型批量向量化。"""
    func = openai_embed.func
    kwargs = {
        "model": config.EMBEDDING_MODEL,
        "api_key": config.EMBEDDING_API_KEY,
        "base_url": config.EMBEDDING_HOST,
    }
    if config.EMBEDDING_SEND_DIM:
        kwargs["embedding_dim"] = config.EMBEDDING_DIM
    out = []
    batch = config.EMBEDDING_BATCH_NUM
    for i in range(0, len(texts), batch):
        out.append(np.asarray(await func(texts[i : i + batch], **kwargs), dtype=np.float32))
    return np.concatenate(out) if out else np.zeros((0, config.EMBEDDING_DIM), dtype=np.float32)


async def main() -> int:
    ap = argparse.ArgumentParser(description="校准 rag_storage 向量空间")
    ap.add_argument("--dry-run", action="store_true", help="只体检，不写入")
    ap.add_argument("--threshold", type=float, default=0.995, help="余弦低于此值判定为旧空间")
    ap.add_argument("--working-dir", default=None, help="覆盖 .env 中的 WORKING_DIR")
    args = ap.parse_args()

    work_dir = Path(args.working_dir) if args.working_dir else Path(config.WORKING_DIR)
    print(f"工作目录 : {work_dir}")
    print(f"嵌入模型 : {config.EMBEDDING_MODEL}  dim={config.EMBEDDING_DIM}")
    print(f"阈值     : {args.threshold}\n")

    total_fixed = 0
    for vdb_name in VDB_NAMES:
        vdb_path = work_dir / vdb_name
        if not vdb_path.exists():
            print(f"[跳过] {vdb_name} 不存在")
            continue

        with open(vdb_path, encoding="utf-8") as f:
            storage = json.load(f)
        dim = storage["embedding_dim"]
        if dim != config.EMBEDDING_DIM:
            print(f"[警告] {vdb_name} 维度 {dim} != 当前配置 {config.EMBEDDING_DIM}，跳过")
            continue

        data = storage["data"]
        matrix = (
            np.frombuffer(base64.b64decode(storage["matrix"]), dtype=np.float32)
            .reshape(-1, dim)
            .copy()
        )  # frombuffer 返回只读视图，写入前必须 copy

        # 按来源文档分组
        groups = defaultdict(list)
        for idx, rec in enumerate(data):
            groups[rec.get("file_path", "?")].append(idx)

        print(f"=== {vdb_name} (n={len(data)}) ===")
        stale_groups = []
        for file_path, idxs in groups.items():
            probe = idxs[0]
            content = data[probe].get("content") or ""
            if not content.strip():
                print(f"  {str(file_path)[:44]:46s} n={len(idxs):4d}  [跳过] content 为空")
                continue
            fresh = (await embed_texts([content]))[0]
            stored = decode_vector(data[probe]["vector"])
            sim = cosine(stored, fresh)
            flag = "旧空间" if sim < args.threshold else "正常  "
            print(f"  {str(file_path)[:44]:46s} n={len(idxs):4d}  抽样余弦={sim:.4f}  [{flag}]")
            if sim < args.threshold:
                stale_groups.append((file_path, idxs))

        if not stale_groups:
            print()
            continue

        if args.dry_run:
            fixed = sum(len(i) for _, i in stale_groups)
            print(f"  -> [dry-run] 需要重嵌入 {fixed} 条，未写入\n")
            total_fixed += fixed
            continue

        # 备份
        backup = vdb_path.with_suffix(vdb_path.suffix + f".bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(vdb_path, backup)
        print(f"  -> 已备份: {backup.name}")

        fixed = 0
        for file_path, idxs in stale_groups:
            contents = [data[i].get("content") or "" for i in idxs]
            vecs = await embed_texts(contents)
            for k, i in enumerate(idxs):
                raw = vecs[k]
                data[i]["vector"] = encode_vector(raw)
                matrix[i] = normalize(raw).astype(np.float32)
                fixed += 1
            print(f"  -> 已重嵌入: {str(file_path)[:44]:46s} {len(idxs)} 条")

        storage["matrix"] = base64.b64encode(matrix.tobytes()).decode("utf-8")
        with open(vdb_path, "w", encoding="utf-8") as f:
            json.dump(storage, f, ensure_ascii=False)
        print(f"  -> 已写回 {vdb_name}，共修复 {fixed} 条\n")
        total_fixed += fixed

    print(f"合计修复 {total_fixed} 条" + ("（dry-run，未写入）" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
