/* 大模型 / 图谱存储配置页面：默认展示 .env 值，保存后写入 .env 并立即生效 */
(() => {
  const cardsEl = document.getElementById('cfgCards');
  const msgEl = document.getElementById('cfgMsg');
  const saveBtn = document.getElementById('cfgSave');
  const resetBtn = document.getElementById('cfgReset');
  const dimHint = document.getElementById('cfgDimHint');

  const GROUPS = [
    { key: 'llm', title: '文本大模型', color: '#2563eb', sub: '实体关系抽取、图谱问答 · LLM_BINDING_* / LLM_MODEL' },
    { key: 'vision', title: '视觉大模型', color: '#9333ea', sub: 'PDF 图片/表格解析 · VISION_BINDING_* / VISION_MODEL' },
    { key: 'embedding', title: '嵌入模型（Embedding）', color: '#16a34a', sub: '文本向量化与检索 · EMBEDDING_BINDING_* / EMBEDDING_MODEL' },
  ];

  function esc(s) {
    return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function setMsg(text, kind) {
    msgEl.textContent = text;
    msgEl.className = 'cfg-msg' + (kind ? ' ' + kind : '');
  }

  function renderCards(cfg) {
    const modelCards = GROUPS.map(g => {
      const item = cfg[g.key] || {};
      const dimRow = g.key === 'embedding'
        ? `<div class="cfg-field"><label>向量维度 EMBEDDING_DIM</label>
             <input data-group="embedding" data-field="dim" type="number" min="1" step="1"
                    value="${esc(item.dim ?? 1024)}" /></div>`
        : '';
      return `<div class="cfg-card">
        <h3><i style="background:${g.color}"></i>${esc(g.title)}</h3>
        <div class="sub">${esc(g.sub)}</div>
        <div class="cfg-field"><label>HOST <em>*</em></label>
          <input data-group="${g.key}" data-field="host" type="text"
                 value="${esc(item.host)}" placeholder="https://..." /></div>
        <div class="cfg-field"><label>API_KEY</label>
          <div class="cfg-key-row">
            <input data-group="${g.key}" data-field="api_key" type="password"
                   value="${esc(item.api_key)}" placeholder="API 密钥" autocomplete="off" />
            <button type="button" data-toggle-key="${g.key}">显示</button>
          </div></div>
        <div class="cfg-field"><label>MODEL <em>*</em></label>
          <input data-group="${g.key}" data-field="model" type="text"
                 value="${esc(item.model)}" placeholder="模型名称" /></div>
        ${dimRow}
      </div>`;
    }).join('');

    const g = cfg.graph || {};
    const isNeo = g.backend === 'Neo4JStorage';
    const graphCard = `<div class="cfg-card cfg-card-graph">
      <h3><i style="background:#0ea5e9"></i>知识图谱存储（Graph Storage）</h3>
      <div class="sub">选择图谱数据源 · LIGHTRAG_GRAPH_STORAGE / NEO4J_*</div>
      <div class="cfg-field"><label>图谱后端 <em>*</em></label>
        <select data-group="graph" data-field="backend">
          <option value="NetworkXStorage" ${isNeo ? '' : 'selected'}>本地文件 NetworkXStorage（rag_storage/*.graphml）</option>
          <option value="Neo4JStorage" ${isNeo ? 'selected' : ''}>Neo4j 数据库 Neo4JStorage（大规模检索）</option>
        </select>
      </div>
      <div class="cfg-neo4j-fields ${isNeo ? '' : 'hidden'}">
        <div class="cfg-row-2">
          <div class="cfg-field"><label>URI <em>*</em></label>
            <input data-group="graph" data-field="uri" type="text"
                   value="${esc(g.uri ?? 'bolt://127.0.0.1:7687')}" placeholder="bolt://127.0.0.1:7687" /></div>
          <div class="cfg-field"><label>DATABASE <em>*</em></label>
            <input data-group="graph" data-field="database" type="text"
                   value="${esc(g.database ?? 'neo4j')}" placeholder="neo4j" /></div>
        </div>
        <div class="cfg-row-2">
          <div class="cfg-field"><label>USERNAME <em>*</em></label>
            <input data-group="graph" data-field="username" type="text"
                   value="${esc(g.username ?? 'neo4j')}" placeholder="neo4j" /></div>
          <div class="cfg-field"><label>WORKSPACE</label>
            <input data-group="graph" data-field="workspace" type="text"
                   value="${esc(g.workspace ?? 'base')}" placeholder="base" /></div>
        </div>
        <div class="cfg-field"><label>PASSWORD <em>*</em></label>
          <div class="cfg-key-row">
            <input data-group="graph" data-field="password" type="password"
                   value="${esc(g.password)}" placeholder="Neo4j 密码" autocomplete="off" />
            <button type="button" data-toggle-key="graph">显示</button>
          </div></div>
      </div>
      <div class="cfg-card-tip">切换后端即切换图谱数据源，两份数据不会自动同步；保存前会验证 Neo4j 连接，写入前自动备份。</div>
    </div>`;

    cardsEl.innerHTML = modelCards + graphCard;
    if (dimHint) dimHint.textContent = String(cfg.embedding?.dim ?? 1024);
  }

  function collect() {
    const data = {};
    for (const g of GROUPS) data[g.key] = {};
    data.graph = {};
    for (const input of cardsEl.querySelectorAll('input[data-group], select[data-group]')) {
      const val = input.value.trim();
      if (input.dataset.group === 'embedding' && input.dataset.field === 'dim') {
        data.embedding.dim = val === '' ? null : Number(val);
      } else {
        data[input.dataset.group][input.dataset.field] = val;
      }
    }
    return data;
  }

  async function load() {
    setMsg('正在读取 .env 配置...');
    try {
      const resp = await fetch('/api/config');
      const cfg = await resp.json();
      if (!resp.ok) throw new Error(cfg.detail || ('HTTP ' + resp.status));
      renderCards(cfg);
      setMsg('当前值来自 ' + (cfg.env_file || '.env'));
    } catch (e) {
      setMsg('读取配置失败：' + e.message, 'err');
    }
  }

  cardsEl.addEventListener('click', e => {
    const btn = e.target.closest('[data-toggle-key]');
    if (!btn) return;
    const field = btn.dataset.toggleKey === 'graph' ? 'password' : 'api_key';
    const input = cardsEl.querySelector(`input[data-group="${btn.dataset.toggleKey}"][data-field="${field}"]`);
    if (!input) return;
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.textContent = show ? '隐藏' : '显示';
  });

  cardsEl.addEventListener('change', e => {
    if (e.target.matches('select[data-group="graph"][data-field="backend"]')) {
      const box = cardsEl.querySelector('.cfg-neo4j-fields');
      if (box) box.classList.toggle('hidden', e.target.value !== 'Neo4JStorage');
    }
  });

  saveBtn.onclick = async () => {
    const body = collect();
    for (const [key, label] of [['llm', '文本大模型'], ['vision', '视觉大模型'], ['embedding', '嵌入模型']]) {
      if (!body[key].host) { setMsg(label + '的 HOST 不能为空', 'err'); return; }
      if (!body[key].model) { setMsg(label + '的 MODEL 不能为空', 'err'); return; }
    }
    if (body.embedding.dim !== null && (!Number.isInteger(body.embedding.dim) || body.embedding.dim <= 0)) {
      setMsg('向量维度必须是正整数', 'err');
      return;
    }
    if (body.graph.backend === 'Neo4JStorage') {
      for (const [field, label] of [['uri', 'URI'], ['username', 'USERNAME'], ['password', 'PASSWORD'], ['database', 'DATABASE']]) {
        if (!body.graph[field]) { setMsg('Neo4j ' + label + ' 不能为空', 'err'); return; }
      }
    }
    saveBtn.disabled = true;
    setMsg('正在保存并应用配置...');
    try {
      const resp = await fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
      renderCards(data.config);
      if (data.stats && window.updateStatus) window.updateStatus(data.stats);
      setMsg('已保存到 .env 并立即生效（无需重启服务）', 'ok');
    } catch (e) {
      setMsg('保存失败：' + e.message, 'err');
    } finally {
      saveBtn.disabled = false;
    }
  };

  resetBtn.onclick = () => load();

  window.ConfigView = { enter: load };
})();
