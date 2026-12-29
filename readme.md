# RAG-Anything 知识图谱使用手册

本地多模态知识库：基于 **RAG-Anything 1.4.4 + LightRAG 1.4.16 + 阿里云百炼（OpenAI 兼容接口）**，支持文档解析入库、图片按自带文字说明入库、知识图谱对话与图片预览。

---

## 1. 环境概览

| 项目 | 值 |
|---|---|
| 项目目录 | 当前文件夹（可整体拷贝到任意盘符 / 改名 / 换机器） |
| 便携 Python | `.conda/python.exe`（3.12，依赖已装好） |
| 环境配置 | `.env`（模型、端点、密钥、端口、图谱目录；`WORKING_DIR` 用相对路径） |
| 配置加载 | `config.py`（在 lightrag 导入前加载 `.env`，业务代码不再硬编码） |
| 知识库目录 | `rag_storage/`（相对项目根目录） |
| 图谱文件 | `rag_storage/graph_chunk_entity_relation.graphml` |
| 文档输入 | `input/`（默认 `input/test.pdf`） |
| 图片输入 | `input/images/`（图片 + 同名 `.txt` 说明） |
| 上传留档 | `input/uploads/`（网页上传的文档） |
| 前端目录 | `web/`（`index.html`、`style.css`、`app.js`，由 9680 静态挂载） |
| 输出目录 | `output/` |

**一键启动（推荐）**：双击项目根目录的 **`start.bat`**，会先自动校准便携环境里命令行启动器（如 `mineru.exe`）内嵌的 Python 路径，再启动 `run_chat.py` 并在服务就绪后弹出浏览器打开 `http://127.0.0.1:9680`。监听地址与端口自动从 `.env`（经 `config.py`）读取；若服务已在运行则直接打开浏览器，不会重复启动。服务日志显示在新窗口，**关闭该窗口即停止服务**。

> **拷贝 / 换盘 / 换机器**：整个文件夹复制到任意位置后直接双击 `start.bat` 即可，`fix_portable_env.py` 会把 `.conda/Scripts/` 下 90+ 个启动器里写死的旧路径改成当前目录（`run_chat.py` 上传 PDF 时也会自愈一次）。若需手动校准，可运行 `"%~dp0.conda\python.exe" "%~dp0fix_portable_env.py"`。若 `WORKING_DIR` 被改成绝对路径，请改回 `.\rag_storage`。

**手动启动**（`.env` 已配好、阿里云百炼服务可用时）：

```bash
cd <项目根目录>
# 终端 1：看知识图谱 → http://127.0.0.1:9621/webui
./.conda/python.exe ./.conda/Scripts/lightrag-server.exe
# 终端 2：对话与上传 → http://127.0.0.1:9680
./.conda/python.exe -u run_chat.py
```

> 两个服务共用 `rag_storage`，建议**同一时刻只用一个服务做导入**；用 9621 或命令行导入后，在 9680 网页点「↻ 刷新图谱」同步。

### 阿里云百炼模型

模型与端点全部写在 `.env` 里，代码不再硬编码：

| `.env` 变量 | 用途 | 当前值 |
|---|---|---|
| `LLM_MODEL` | 文本 LLM：实体关系抽取、图谱问答 | `qwen-plus` |
| `EMBEDDING_MODEL` | 向量嵌入（1024 维） | `text-embedding-v3` |
| `VISION_MODEL` | 视觉 LLM：图片/表格描述 | `qwen3-vl-plus` |
| `LLM_HOST` / `EMBEDDING_HOST` / `VISION_BINDING_HOST` | OpenAI 兼容端点 | 百炼 `compatible-mode/v1` |
| `*_API_KEY` | 各服务密钥 | 见 `.env` |
| `LLM_TIMEOUT` | 单次请求超时（秒） | `600` |
| `MAX_ASYNC` / `MAX_PARALLEL_INSERT` | 并发上限 | `4` / `8` |
| `CHUNK_SIZE` / `CHUNK_OVERLAP_SIZE` | 分块与重叠 | `1000` / `100` |
| `SUMMARY_LANGUAGE` | 实体描述语言 | `Chinese` |
| `IMAGE_SIMILARITY_THRESHOLD` | 图片说明相似度阈值 | `0.55` |
| `WEB_HOST` / `WEB_PORT` | 对话网页监听地址 | `127.0.0.1` / `9680` |
| `WORKING_DIR` | 图谱目录 | `.\rag_storage` |
| `LIGHTRAG_GRAPH_STORAGE` | 图谱存储后端：`NetworkXStorage`（本地文件）或 `Neo4JStorage`（Neo4j） | `NetworkXStorage` |
| `NEO4J_URI` | Neo4j Bolt 地址 | `bolt://127.0.0.1:7687` |
| `NEO4J_USERNAME` / `NEO4J_PASSWORD` | Neo4j 账号密码 | `neo4j` / 见 `.env` |
| `NEO4J_DATABASE` / `NEO4J_WORKSPACE` | Neo4j 数据库名 / 工作区标签 | `neo4j` / `base` |

改配置可直接编辑 `.env` 后重启进程，或在网页「模型配置」中保存并立即热更新（无需重启）。

### 配置加载顺序（重要）

`config.py` 必须在任何 `lightrag` 导入**之前**执行：`lightrag.llm.openai` 在 import 时就会读取 `EMBEDDING_USE_BASE64` 等环境变量，`.env` 加载晚了这些值就固定成默认值了。因此三个入口脚本（`run_chat.py`、`image_rag.py`、`test.py`）都把 `import config` 放在最前面。

### 端口一览

| 端口 | 服务 | 启动命令 |
|---|---|---|
| 9621 | LightRAG 官方 Web UI（看图谱、上传文档） | 见第 4 节 |
| 9680 | 知识图谱对话网页 | 见第 5 节 |

---

## 2. 导入文档（PDF 等）

文档走 RAG-Anything 的 MinerU 解析链路：提取正文、图片、表格、公式 → VLM 生成描述 → 写入 LightRAG 向量库与知识图谱。

### 操作步骤

1. 把要导入的文档放到 `input/` 下，例如 `input/test.pdf`。
2. 修改 `test.py` 中这一行的路径：

```python
await rag.process_document_complete(
    file_path="input/test.pdf", output_dir="./output", parse_method="auto"
)
```

3. 运行：

```bash
cd /d/rag_anything
/d/rag_anything/.conda/python.exe -u test.py
```

脚本会自动把 `.conda/Scripts` 加到 PATH（供 `mineru` 子进程调用），解析完成后执行两条示例查询并打印结果。

### 说明

- `test.py` 是**增量入库**：重复运行不会清空已有图谱，但同一文档可能重复抽取实体，LightRAG 会按实体名合并。
- 解析中间结果落在 `output/<文件名>_<hash>/` 下，可用于排查解析质量问题。
- 支持 `parse_method="auto" | "ocr" | "txt"`；扫描件建议用 `"ocr"`。
- 若文档中的图片被 MinerU 识别为 `chart` 类型，RAG-Anything 默认只对 `image` 类型调用 VLM；`image_rag.py` 里提供了 `ChartAsImageParser` 可作为参考。
- `test.py` 的视觉任务使用 `.env` 的 `VISION_MODEL`，并自动剥离输出中的 `<think>...</think>` 段，保证写入图谱的图片/表格描述干净。

---

## 3. 导入图片（自带 txt 文字说明）

**推荐方式**：自己准备图片和对应的文字说明，不调用 VLM 解析图片，说明内容完全来自同名 `.txt`。

### 配对规则

```
input/images/10.jpg  ←→  input/images/10.txt  （内容：王二）
input/images/23.jpg  ←→  input/images/23.txt  （内容：张三）
```

- 支持格式：`.png` `.jpg` `.jpeg` `.bmp` `.webp` `.tif` `.tiff` `.gif`
- 缺少同名 `.txt` 或 `.txt` 为空的图片会被跳过并提示，不会猜测内容。

### 入库与查询

```bash
cd /d/rag_anything

# 导入 input/images 下所有「图片 + 同名 txt」配对
/d/rag_anything/.conda/python.exe -u image_rag.py ingest --dir input/images

# 按说明文字检索图片
/d/rag_anything/.conda/python.exe -u image_rag.py search "王二" --mode hybrid
```

`--mode` 可选 `hybrid`（默认）、`local`、`global`、`naive`。

检索结果会打印命中图片路径、txt 说明和相关度，并生成带缩略图的预览页 `output/image_search_result.html`。

### 实现原理

`image_rag.py` 通过 LightRAG 的 `ainsert_custom_kg` 直接写入图谱，**不经过 MinerU 和 VLM**：

- **图片实体**：`entity_name = 文件名`（如 `10.jpg`），`entity_type = image`，`description` 含绝对路径和 txt 说明；
- **说明实体**：把 txt 按标点/换行切成标签（如「王二」），与图片实体连边；
- **文本块**：`图片文件 / 图片路径 / 文字说明文件 / 文字说明`，进入向量库。

因此文本检索、实体检索、关系检索三路都能召回图片，再用当前嵌入模型（`.env` 的 `EMBEDDING_MODEL`）对说明文本做相似度过滤（阈值 `IMAGE_SIMILARITY_THRESHOLD`，默认 `0.55`）去掉无关图片。

> ℹ️ `ingest` 是**增量写入** `rag_storage`（调用 `ainsert_custom_kg`，不会清空已有图谱）：追加新图片时只放新图片和同名 txt 即可；同名同路径重复入库会按实体名与文本块 ID 合并，不会重复生成。若图片说明内容改动较大，建议先停服务、备份并删除 `rag_storage/` 后整体重建，避免旧向量残留。

---

## 4. 查看知识图谱

### 方式一：官方 Web UI（推荐）

推荐直接运行便携环境里的启动器（会读取 `.env` 的配置）：

```bash
cd /d/rag_anything
./.conda/python.exe ./.conda/Scripts/lightrag-server.exe
```

也可等价用模块方式启动（`-u` 表示不缓冲输出，便于实时看日志）：

```bash
./.conda/python.exe -u -m lightrag.api.lightrag_server
```

浏览器打开 **http://127.0.0.1:9621/webui**，切到 **Knowledge Graph** 页可搜索实体、拖拽节点、查看 `description / file_path / source_id`，也能在 Documents 页上传文档入库。

服务配置写在项目根目录的 `.env`（绑定 `rag_storage`、百炼模型与端点、端口 9621），无需每次手敲环境变量。

### 方式二：直接看 GraphML 文件

`rag_storage/graph_chunk_entity_relation.graphml` 是标准 GraphML，可用 yEd、Gephi、Cytoscape 打开，或代码读取：

```python
import networkx as nx
G = nx.read_graphml("rag_storage/graph_chunk_entity_relation.graphml")
print(list(G.nodes(data=True)))
print(list(G.edges(data=True)))
```

### 修正图谱里的节点与关系

自动抽取的实体/关系可能不准（例如生成「第三方牵连」这类间接关系，或关键词混入英文）。想手工完善时：

1. 先**停止 9621 / 9680 / `test.py`**，避免服务内存中的旧图覆盖磁盘修改；
2. 备份 `rag_storage/`；
3. 直接编辑 `graph_chunk_entity_relation.graphml` 中对应 `<node>` / `<edge>` 的 `description`、`keywords`（必要时连同 `vdb_relationships.json` 中的 `content` 一起改，否则向量检索仍是旧文本）；
4. 用 LightRAG 官方 API 删除则无需手改文件：`await rag.adelete_by_entity("李四")`、`await rag.adelete_by_relation("张三", "王二")`；
5. 重启服务，或在 9680 点「↻ 刷新图谱」使其加载最新数据。

---

## 5. 使用网页对话、上传文档与图片

`run_chat.py` 是一个本地对话网页，直接连 `rag_storage` 知识图谱：可上传文档或图片生成图谱、与图谱对话，回答以排版后的 Markdown 显示；命中相关图片时会在回答下方以卡片预览，点击可放大。

### 启动

```bash
cd /d/rag_anything
/d/rag_anything/.conda/python.exe -u run_chat.py
```

打开 **http://127.0.0.1:9680**。按 Enter 发送，Shift+Enter 换行；页面右上角显示当前图谱的实体数、关系数和图片数，点「↻ 刷新图谱」可从磁盘重载最新图谱（其他程序导入后使用）；下拉框可切换 `hybrid / local / global / naive` 检索模式。

前端与后端已按文件分离：`run_chat.py` 只保留 FastAPI 路由与业务逻辑，页面拆成 `web/index.html`、`web/style.css`、`web/app.js`，通过 `/static` 挂载；仍由 9680 一个进程提供服务，改前端无需动 Python 代码，启动方式与所有 `/api/*` 路径保持不变。

### 上传文档生成知识图谱

点击右上角 **「+ 上传文档」**，可点击选择或拖拽多个文件，然后点「开始入库」。上传的文件会留档在 `input/uploads/`。

| 文件格式 | 解析方式 |
|---|---|
| `.pdf` | RAG-Anything + MinerU 多模态解析（正文、图片、表格、公式；视觉用 `.env` 的 `VISION_MODEL`） |
| `.docx` | mammoth 转 Markdown 后由 LightRAG 抽取实体/关系 |
| `.txt` `.md` `.csv` `.json` | 按文本直接入库 |
| `.xlsx` `.pptx` | 提取表格/各页文字后入库 |

单文件上限 50 MB。上传完成后页面会提示解析方式、最新图谱规模，并刷新顶部状态栏；若 PDF 中含图片，图片索引会自动重建，对话命中后即可预览。

### 上传图片与 txt 说明

点击右上角 **「+ 上传图片」**，一次选择图片（`.png` `.jpg` `.jpeg` `.bmp` `.webp` `.tif` `.tiff` `.gif`）和对应的同名 `.txt` 说明，或拖拽到面板中，点「开始入库」：

```
10.jpg  ←→  10.txt      （同主文件名配对）
23.png  ←→  23.txt
```

- 图片和 txt 会保存到 **`input/images/`**（与命令行 `image_rag.py ingest` 共用同一目录）；
- 图片内容不会被 MinerU / VLM 解析，图谱节点和文本块完全来自 txt 说明，方式与第 3 节一致；
- 面板会实时显示每组的配对情况；只上传 txt 时，若 `input/images/` 已有同名图片也会一并入库；
- 上传后自动刷新图片索引与顶部状态栏，无需重启网页服务，直接提问说明里的关键词即可预览对应图片。

### 特点

- 文字回答会把标题、加粗、列表渲染成正常排版，参考来源收进可折叠区；
- 回答强制使用简体中文：即使知识库里历史实体描述含英文，也会转述成中文（文件名、路径保留原样）；新入库默认按中文抽取实体与关系（`image_rag.py` 的 `addon_params` + `.env` 的 `SUMMARY_LANGUAGE=Chinese`）；问两人关系时会逐条引用知识图谱关系边的描述，并区分直接关系与经由第三方的间接关联；
- 命中图片以**本次提问内容**为准：图谱召回 + 说明文本相似度 ≥ `0.55` 才展示，纯寒暄（如「你好」「谢谢」）和泛化提问只返回文字、不硬塞图片；
- 通过 `image_rag.py ingest` 在命令行导入图片后，点网页右上角「↻ 刷新图谱」（或 `POST /api/reload`）即可同步图片索引与图谱，无需重启；通过网页上传文档或图片会自动刷新。

### 知识图谱视图：展示与增删改节点/边

顶部菜单切换到 **「知识图谱」**，以力导向图展示 `rag_storage` 中的现有图谱：按实体类型着色、节点大小随关联度变化，支持滚轮缩放、拖拽空白处平移、拖动节点、搜索实体、按类型筛选、「仅看邻域」聚焦，以及点击节点/边在右侧查看完整属性。

- **节点**：工具栏「+ 新增节点」；选中节点后在右侧点「编辑节点」（可改名、改类型/描述/source_id/file_path，改名自动迁移全部关联边）或「删除节点」（连带删除其所有关系边）。双击节点可直接打开编辑。
- **边**：工具栏「+ 新增边」（起点/终点从现有实体选择）；选中边后在右侧点「编辑关系」（可改描述、关键词、权重，也可改起点/终点）或「删除关系」。
- 所有写操作调用 LightRAG 官方图 API，同步更新图谱与 `vdb_entities.json` / `vdb_relationships.json` 向量库，对话检索立即生效；每次修改前自动备份（NetworkX 备份 GraphML + 向量库，Neo4j 导出节点/边 JSON 快照）到 `rag_storage/backups/<时间戳>/`（保留最近 5 份）。
- 其他进程（9621 / `test.py`）导入后，点右上角「↻ 刷新图谱」或图谱页「↻ 重载」同步；上传文档/图片后图谱视图也会自动刷新。

### 网页端配置大模型与图谱存储

顶部菜单切到 **「模型配置」**，可分别设置三组模型和图谱存储后端，打开页面时自动填入 `.env` 中的现有值：

| 分组 | 配置项 | 对应 `.env` 变量 |
|---|---|---|
| 文本大模型 | HOST / API_KEY / MODEL | `LLM_BINDING_HOST` / `LLM_BINDING_API_KEY` / `LLM_MODEL` |
| 视觉大模型 | HOST / API_KEY / MODEL | `VISION_BINDING_HOST` / `VISION_BINDING_API_KEY` / `VISION_MODEL` |
| 嵌入模型（Embedding，向量嵌入模型） | HOST / API_KEY / MODEL / 向量维度 | `EMBEDDING_BINDING_HOST` / `EMBEDDING_BINDING_API_KEY` / `EMBEDDING_MODEL` / `EMBEDDING_DIM` |
| 知识图谱存储（Graph Storage） | 后端选择 + Neo4j URI / USERNAME / PASSWORD / DATABASE / WORKSPACE | `LIGHTRAG_GRAPH_STORAGE` / `NEO4J_URI` / `NEO4J_USERNAME` / `NEO4J_PASSWORD` / `NEO4J_DATABASE` / `NEO4J_WORKSPACE` |

API_KEY 与 Neo4j PASSWORD 输入框默认以密码形式显示，点「显示」可查看明文。点「保存配置」会写回 `.env`（保留其余变量与注释）并**立即热更新当前服务**，无需重启；若应用失败会自动回滚 `.env`。「恢复 .env 值」可放弃未保存的修改。

**图谱后端切换说明**
- `NetworkXStorage`：默认轻量方案，图谱保存在 `rag_storage/graph_chunk_entity_relation.graphml`，适合万级实体以内。
- `Neo4JStorage`：连接本机或远程 Neo4j，适合大规模服饰知识图谱；保存前会验证连接与账号密码，连接失败不会写入 `.env`。切换后对话、知识图谱展示、节点/边增删改全部走 Neo4j，写操作前导出 JSON 快照备份。
- 两种后端的数据源**相互独立、不会自动同步**；`lightrag-server`（9621）重启后也会读取同一 `LIGHTRAG_GRAPH_STORAGE` 与 `NEO4J_*` 配置，两个服务建议始终指向同一后端，避免写入覆盖。

> 更换嵌入模型时请保持向量维度与现有向量库一致；若维度变化，需同步修改 `EMBEDDING_DIM` 并重建 `rag_storage` 向量库（见第 8 节）。

---

## 6. 使用 API 编写程序

### 6.1 对话网页 HTTP API

启动 `run_chat.py`（9680）后可用任意语言调用。以下返回示例中的图谱规模与回答内容仅作格式参考，实际结果随当前 `rag_storage` 而变化。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/` | 聊天页面 |
| `GET` | `/api/status` | 图谱实体数、关系数、图片数、工作目录、当前图谱后端 |
| `GET` | `/api/config` | 读取文本/视觉/嵌入三组模型及图谱存储配置（默认来自 `.env`） |
| `POST` | `/api/config` | 保存模型与图谱存储配置到 `.env` 并立即热更新（Neo4j 保存前校验连接），失败自动回滚 |
| `POST` | `/api/reload` | 从 `rag_storage` 重新加载图谱（其他进程导入后同步，无需重启服务） |
| `GET` | `/api/graph` | 返回全部节点与边及其属性，供知识图谱视图渲染 |
| `POST` | `/api/graph/nodes` | 新增节点（body：`entity_name`、`entity_type`、`description`、`source_id`、`file_path`） |
| `PUT` | `/api/graph/nodes` | 修改节点（body：`entity_name` + `new_name` / `entity_type` / `description` / `source_id` / `file_path`） |
| `DELETE` | `/api/graph/nodes` | 删除节点及全部关联边（body：`entity_name`） |
| `POST` | `/api/graph/edges` | 新增关系边（body：`src_id`、`tgt_id`、`description`、`keywords`、`weight`、`source_id`、`file_path`） |
| `PUT` | `/api/graph/edges` | 修改关系边（body：`source`、`target` + `new_source` / `new_target` / `description` / `keywords` / `weight` / `source_id` / `file_path`） |
| `DELETE` | `/api/graph/edges` | 删除关系边（body：`source`、`target`） |
| `POST` | `/api/upload` | 上传文档解析入库，生成知识图谱 |
| `POST` | `/api/upload/images` | 上传图片与同名 txt，按 txt 说明写入知识图谱 |
| `POST` | `/api/chat` | 提问，返回文字回答与命中图片 |
| `GET` | `/api/image/{key}` | 获取命中图片的原始二进制 |

上传文档示例：

```bash
curl -s -X POST http://127.0.0.1:9680/api/upload \
  -F "file=@input/test.pdf"
```

返回示例：

```json
{"status":"ok","filename":"test.pdf","method":"MinerU 多模态解析",
 "saved":"D:\\rag_anything\\input\\uploads\\test.pdf",
 "stats":{"nodes":4,"edges":3,"images":2,"working_dir":"D:\\rag_anything\\rag_storage"}}
```

上传图片与同名 txt 示例（多文件用多个 `-F "files=@..."`）：

```bash
curl -s -X POST http://127.0.0.1:9680/api/upload/images \
  -F "files=@input/images/10.jpg" \
  -F "files=@input/images/10.txt"
```

返回示例：

```json
{"status":"ok","count":1,"images":["10.jpg"],
 "saved_dir":"D:\\rag_anything\\input\\images",
 "entities":2,"relationships":1,"skipped":[],"errors":[],
 "stats":{"nodes":4,"edges":3,"images":2,"working_dir":"D:\\rag_anything\\rag_storage"}}
```

`POST /api/chat` 请求体：

```json
{"query": "王二", "mode": "hybrid"}
```

响应示例：

```json
{
  "answer": "王二的图片是图片 10.jpg，路径：D:\\rag_anything\\input\\images\\10.jpg。这张图片的文字说明是“王二”。",
  "images": [
    {
      "key": "1e4df10274da",
      "name": "10.jpg",
      "path": "D:\\rag_anything\\input\\images\\10.jpg",
      "desc": "王二",
      "score": 0.679,
      "url": "/api/image/1e4df10274da"
    }
  ],
  "mode": "hybrid"
}
```

**Python 调用示例**（用便携环境自带的 `urllib`，无需额外安装）：

```python
import json
import urllib.request

BASE = "http://127.0.0.1:9680"

def ask(query, mode="hybrid"):
    data = json.dumps({"query": query, "mode": mode}).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/api/chat",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))

res = ask("王二")
print(res["answer"])
for img in res["images"]:
    print("命中图片:", img["name"], "相关度:", img["score"])
    with urllib.request.urlopen(BASE + img["url"], timeout=30) as r:
        open("downloaded_" + img["name"], "wb").write(r.read())
```

**curl 示例**：

```bash
curl -s -X POST http://127.0.0.1:9680/api/chat \
  -H "Content-Type: application/json" \
  -d '{"query":"王二","mode":"hybrid"}'
```

### 6.2 Python 直接调用 LightRAG

适合想把检索能力嵌进自己的脚本，不使用网页：

```python
import asyncio
from image_rag import build_lightrag, init_rag
from lightrag.base import QueryParam

async def main():
    rag = build_lightrag()          # 模型/端点全部取自 .env，绑定 rag_storage
    await init_rag(rag)

    # 只取上下文（不生成回答）
    context = await rag.aquery(
        "王二", param=QueryParam(mode="hybrid", only_need_context=True)
    )
    print(context)

    # 生成自然语言回答
    answer = await rag.aquery("王二", param=QueryParam(mode="hybrid"))
    print(answer)

asyncio.run(main())
```

### 6.3 自定义写入图谱（不解析图片）

用 `ainsert_custom_kg` 直接写实体、关系和文本块，可用于对接自己已有的结构化数据：

```python
import asyncio
from image_rag import build_lightrag, init_rag

async def main():
    rag = build_lightrag()
    await init_rag(rag)
    await rag.ainsert_custom_kg({
        "chunks": [{
            "content": "图片文件：cat.png\n图片路径：D:/data/cat.png\n文字说明：一只橘猫",
            "source_id": "img-cat",
            "file_path": "D:/data/cat.png",
        }],
        "entities": [
            {
                "entity_name": "cat.png",
                "entity_type": "image",
                "description": "图片 cat.png，路径：D:/data/cat.png。文字说明：一只橘猫",
                "source_id": "img-cat",
                "file_path": "D:/data/cat.png",
            },
            {
                "entity_name": "橘猫",
                "entity_type": "description",
                "description": "图片 cat.png 的文字说明：一只橘猫",
                "source_id": "img-cat",
                "file_path": "D:/data/cat.png",
            },
        ],
        "relationships": [{
            "src_id": "cat.png",
            "tgt_id": "橘猫",
            "description": "cat.png 的文字说明包含「橘猫」",
            "keywords": "图片, 文字说明, 橘猫",
            "weight": 2.0,
            "source_id": "img-cat",
            "file_path": "D:/data/cat.png",
        }],
    })

asyncio.run(main())
```

注意：`chunks[].source_id` 需与 `entities[].source_id` 对应，否则实体会被标记为 `UNKNOWN` 来源。

### 6.4 Python 调用 RAG-Anything 解析文档

文档解析需要 `llm_model_func`、`vision_model_func`、`embedding_func` 三个函数，完整可用的构造方式见 `test.py`（已处理 MinerU PATH 和视觉模型签名）。最省事的做法是直接修改 `test.py` 中的 `file_path` 并运行；在自己的脚本中复用时参考其构造，然后调用：

```python
# 假设 rag 已按 test.py 的方式构造好 RAGAnything 实例
from lightrag.base import QueryParam

await rag.process_document_complete(
    file_path="input/test.pdf", output_dir="./output", parse_method="auto"
)
# 注意：LightRAG.aquery 的检索模式通过 param 传入，不是直接的 mode 关键字
answer = await rag.aquery("张三与王二是什么关系？", param=QueryParam(mode="hybrid"))
```

多模态查询（把表格/图片作为查询条件一起送进去）：

```python
result = await rag.aquery_with_multimodal(
    "分析这个性能数据并解释与现有文档内容的关系",
    multimodal_content=[{
        "type": "table",
        "table_data": "系统,准确率\nRAGAnything,95.2%\n基准方法,87.3%",
        "table_caption": "性能对比结果",
    }],
    mode="hybrid",
)
```

---

## 7. 常见问题

| 现象 | 原因与处理 |
|---|---|
| `Parser 'mineru' is not properly installed` | `.conda/Scripts` 不在 PATH。在脚本开头按 `sys.executable` 把 `Scripts` 加入 `os.environ["PATH"]`（`test.py` 已处理） |
| `Received empty content from OpenAI API` | 视觉模型在带图请求中可能只输出 `<think>` 推理段而正文为空。本项目的 `vision_model_func` 已自动剥离 `<think>...</think>`；若仍为空，确认 `.env` 的 `VISION_MODEL` 指向支持视觉的模型（当前为 `qwen3-vl-plus`） |
| 图片检索没命中 | 确认图片与 txt 同名、已执行 `image_rag.py ingest`，并点网页右上角「↻ 刷新图谱」（或重启 9680）；描述词尽量和查询词一致 |
| 回答里出现英文句子 | LightRAG 默认按英文抽取实体描述，历史数据可能中英混杂。9680 回答已强制中文转述；若要让图谱里的描述也全中文，删 `rag_storage/` 后重新导入文档与图片 |
| 改了问题/图谱但回答还是旧的 | LightRAG 会缓存问答结果（`kv_store_llm_response_cache.json` 中 `hybrid:query:*` 键）；删掉这些缓存键并重启 9680，或删文件后重新导入 |
| 想彻底清空知识库重建 | 停止 9621/9680 服务后删除 `rag_storage/` 目录，再重新执行导入命令 |
| 端口被占用 | `curl -s http://127.0.0.1:9680/api/status` 检查；修改 `.env` 的 `WEB_PORT`（网页服务）或 `PORT`（LightRAG 服务端），改完重启进程 |
| 对话里看不到刚导入的实体/关系 | 9621、`test.py` 和 9680 共享 `rag_storage`，但各自把图谱加载在内存里；通过 9621 或命令行导入后，点网页右上角「↻ 刷新图谱」（或 `POST /api/reload`）同步，不要同时用两个服务写入同一目录 |
| 问「A 和 B 是什么关系」回答含糊 | 图谱里可能只有自动抽取的「经由第三方间接关联」边（描述不含直接关系）；回答层已要求逐条引用关系边描述并区分直接/间接关系，若要更准确可按第 4 节「修正图谱里的节点与关系」编辑该边的 `description` 与 `keywords` |

---

## 8. 附：更换嵌入模型后校准向量空间

LightRAG 的向量库（`rag_storage/vdb_*.json`）里，每条记录同时存了：

- `content` —— 送进嵌入模型的原文
- `vector` —— `base64(zlib(float16 向量))`
- `matrix` 行 —— 与 `vector` 对应的稠密矩阵，检索时做余弦点积

**换了嵌入模型（如本地 `bge-m3` → 百炼 `text-embedding-v3`）之后，旧记录仍留在旧的向量空间里**，与新查询向量不在同一个空间，跨空间余弦相似度没有意义，向量召回会静默失真（表现为「明明入库了却搜不到」或排序整体偏移）。

`reembed_vectors.py` 专门处理这件事：

```bash
cd /d/rag_anything
# 体检：按 file_path 分组抽样，看哪些组还停留在旧向量空间
./.conda/python.exe reembed_vectors.py --dry-run
# 修复：自动备份 vdb_*.json 后重嵌入并写回
./.conda/python.exe reembed_vectors.py
```

判定逻辑：取每组 1 条记录，用当前 `.env` 的嵌入模型重新嵌入，与库里存的向量算余弦；低于阈值（默认 `0.995`）即判定该组属于旧空间，该组全部重嵌入，并同步更新 `vector` 与 `matrix` 两处，格式与 lightrag 写入时完全一致。

备份文件形如 `rag_storage/vdb_entities.json.bak-20261228-164532`，确认无误后可自行删除。

> ⚠️ 换嵌入模型后**务必跑一次**这个工具。维度不一致（1024 → 1536 等）时 nano-vectordb 会直接断言失败，必须清空 `rag_storage/` 重建。
