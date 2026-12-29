# -*- coding: utf-8 -*-
"""从 Neo4j 图谱重建本地向量库（vdb_entities.json / vdb_relationships.json）。

适用场景：rag_storage 中的向量文件丢失，但图数据完整保存在 Neo4j 中。
只需调用嵌入模型（不需要 LLM 抽取），即可恢复 hybrid/global 检索能力。

用法: .conda\\python.exe rebuild_vdb_from_neo4j.py [--out rag_storage]
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests
from neo4j import GraphDatabase

ROOT = Path(__file__).resolve().parent


def load_env(path: Path) -> dict:
    env = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #", 1)[0]  # 去掉行内注释，如 "sk-xxx  # 说明"
        env[k.strip()] = v.strip()
    return env


def embed_texts(texts: list[str], host: str, key: str, model: str,
                dim: int, send_dim: bool, batch: int) -> list[list[float]]:
    """调用 OpenAI 兼容 /embeddings 接口，分批向量化。"""
    url = host.rstrip("/") + "/embeddings"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    vectors: list[list[float]] = []
    total = len(texts)
    for i in range(0, total, batch):
        chunk = texts[i:i + batch]
        payload = {"model": model, "input": chunk}
        if send_dim:
            payload["dimensions"] = dim
        for attempt in range(3):
            try:
                r = requests.post(url, headers=headers, json=payload, timeout=60)
                r.raise_for_status()
                data = sorted(r.json()["data"], key=lambda x: x["index"])
                vectors.extend([d["embedding"] for d in data])
                break
            except Exception as e:
                if attempt == 2:
                    raise RuntimeError(f"嵌入第 {i}~{i+len(chunk)} 条失败: {e}") from e
                print(f"  重试 {attempt+1}/3 ({e})")
                time.sleep(3)
        done = min(i + batch, total)
        print(f"  向量化进度: {done}/{total}")
    return vectors


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "rag_storage"))
    args = ap.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    env = load_env(ROOT / ".env")
    uri = env.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    user = env.get("NEO4J_USERNAME", "neo4j")
    pwd = env.get("NEO4J_PASSWORD", "")
    db = env.get("NEO4J_DATABASE", "neo4j")
    ws = env.get("NEO4J_WORKSPACE", "base")
    if not pwd:
        sys.exit("错误: .env 中未设置 NEO4J_PASSWORD")

    # ---- 1. 读取图谱 ----
    driver = GraphDatabase.driver(uri, auth=(user, pwd))
    with driver.session(database=db) as s:
        entities = s.run(
            f"MATCH (n:`{ws}`) WHERE n.entity_id IS NOT NULL "
            "RETURN n.entity_id AS name, n.entity_type AS etype, "
            "coalesce(n.description, '') AS desc, "
            "coalesce(n.source_id, 'none') AS src, "
            "coalesce(n.file_path, 'none') AS fpath"
        ).data()
        rels = s.run(
            f"MATCH (a:`{ws}`)-[r]->(b:`{ws}`) "
            "WHERE a.entity_id IS NOT NULL AND b.entity_id IS NOT NULL "
            "RETURN a.entity_id AS src, b.entity_id AS tgt, "
            "coalesce(r.keywords, '') AS kw, coalesce(r.description, '') AS desc, "
            "coalesce(r.source_id, 'none') AS srcid, "
            "toFloat(coalesce(r.weight, 1.0)) AS weight, "
            "coalesce(r.file_path, 'none') AS fpath"
        ).data()
    driver.close()
    print(f"从 Neo4j 读取: {len(entities)} 个实体, {len(rels)} 条关系 (workspace={ws})")

    # ---- 2. 构造 vdb 记录（字段结构与 LightRAG 1.4.16 ainsert_custom_kg 一致）----
    sys.path.insert(0, str(ROOT / ".conda" / "Lib" / "site-packages"))
    from lightrag.utils import compute_mdhash_id, make_relation_vdb_ids

    ent_records, ent_texts = [], []
    seen_ent = set()
    for e in entities:
        if e["name"] in seen_ent:
            continue
        seen_ent.add(e["name"])
        content = e["name"] + "\n" + e["desc"]
        ent_records.append({
            "__id__": compute_mdhash_id(e["name"], prefix="ent-"),
            "content": content, "entity_name": e["name"],
            "source_id": e["src"], "description": e["desc"],
            "entity_type": e["etype"], "file_path": e["fpath"],
        })
        ent_texts.append(content)

    rel_records, rel_texts = [], []
    seen_rel = set()
    for r in rels:
        rid = make_relation_vdb_ids(r["src"], r["tgt"])[0]
        if rid in seen_rel:
            continue
        seen_rel.add(rid)
        content = f"{r['kw']}\t{r['src']}\n{r['tgt']}\n{r['desc']}"
        rel_records.append({
            "__id__": rid,
            "content": content, "src_id": r["src"], "tgt_id": r["tgt"],
            "source_id": r["srcid"], "keywords": r["kw"],
            "description": r["desc"], "weight": r["weight"], "file_path": r["fpath"],
        })
        rel_texts.append(content)
    print(f"去重后待向量化: {len(ent_records)} 实体, {len(rel_records)} 关系")

    # ---- 3. 向量化并落盘 ----
    host = env.get("EMBEDDING_BINDING_HOST") or env.get("LLM_BINDING_HOST")
    key = env.get("EMBEDDING_BINDING_API_KEY") or env.get("LLM_BINDING_API_KEY")
    model = env.get("EMBEDDING_MODEL", "text-embedding-v3")
    dim = int(env.get("EMBEDDING_DIM", "1024"))
    batch = int(env.get("EMBEDDING_BATCH_NUM", "8"))
    send_dim = env.get("EMBEDDING_SEND_DIM", "true").lower() == "true"

    from nano_vectordb import NanoVectorDB
    import numpy as np

    print("向量化实体...")
    ent_vecs = embed_texts(ent_texts, host, key, model, dim, send_dim, batch)
    ent_vdb = NanoVectorDB(dim, storage_file=str(out_dir / "vdb_entities.json"))
    ent_vdb.upsert([{**rec, "__vector__": np.array(v, dtype=np.float32)} for rec, v in zip(ent_records, ent_vecs)])
    ent_vdb.save()
    print(f"  已写入 vdb_entities.json ({len(ent_vecs)} 条)")

    print("向量化关系...")
    rel_vecs = embed_texts(rel_texts, host, key, model, dim, send_dim, batch)
    rel_vdb = NanoVectorDB(dim, storage_file=str(out_dir / "vdb_relationships.json"))
    rel_vdb.upsert([{**rec, "__vector__": np.array(v, dtype=np.float32)} for rec, v in zip(rel_records, rel_vecs)])
    rel_vdb.save()
    print(f"  已写入 vdb_relationships.json ({len(rel_vecs)} 条)")

    print("完成！重启 run_chat 服务后生效。")


if __name__ == "__main__":
    main()
