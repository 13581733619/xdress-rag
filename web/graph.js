/* 知识图谱可视化 + 节点/边 CRUD（零外部依赖，Canvas 力导向布局） */
(() => {
  const PALETTE = [
    '#2563eb', '#16a34a', '#ea580c', '#9333ea', '#0891b2',
    '#db2777', '#dc2626', '#ca8a04', '#4f46e5', '#0d9488',
  ];
  const FIXED_TYPE_COLORS = {
    person: '#2563eb',
    organization: '#16a34a',
    location: '#0891b2',
    event: '#ea580c',
    image: '#9333ea',
    description: '#db2777',
    UNKNOWN: '#94a3b8',
  };

  const canvas = document.getElementById('graphCanvas');
  const wrap = document.getElementById('graphCanvasWrap');
  const ctx = canvas.getContext('2d');
  const tooltip = document.getElementById('graphTooltip');
  const legend = document.getElementById('graphLegend');
  const loading = document.getElementById('graphLoading');
  const detailEl = document.getElementById('graphDetail');
  const countEl = document.getElementById('graphCount');
  const searchEl = document.getElementById('graphSearch');
  const typeEl = document.getElementById('graphTypeFilter');
  const labelsEl = document.getElementById('graphShowLabels');
  const neighborEl = document.getElementById('graphNeighborhood');
  const editModal = document.getElementById('graphEditModal');
  const editForm = document.getElementById('geForm');
  const editTitle = document.getElementById('geTitle');
  const editErr = document.getElementById('geErr');

  const state = {
    active: false,
    loaded: false,
    loading: false,
    nodes: [],
    edges: [],
    byId: new Map(),
    edgeByKey: new Map(),
    visibleIds: new Set(),
    visibleEdges: [],
    typeCounts: new Map(),
    selected: null,   // {kind:'node', id} | {kind:'edge', key}
    hover: null,
    tx: 0, ty: 0, scale: 1,
    w: 0, h: 0,
    alpha: 0,
    dirty: true,
    drag: null,
    dragMoved: false,
  };

  function esc(s) {
    return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function edgeKey(a, b) {
    return [a, b].sort().join('\u0000');
  }

  function typeColor(type) {
    if (FIXED_TYPE_COLORS[type]) return FIXED_TYPE_COLORS[type];
    let h = 0;
    for (let i = 0; i < type.length; i++) h = (h * 31 + type.charCodeAt(i)) >>> 0;
    return PALETTE[h % PALETTE.length];
  }

  function radiusOf(node) {
    return 6 + Math.min(node.degree, 10) * 1.1;
  }

  function toast(msg, isError) {
    let box = document.getElementById('graphToast');
    if (!box) {
      box = document.createElement('div');
      box.id = 'graphToast';
      box.style.cssText = 'position:absolute;top:12px;left:50%;transform:translateX(-50%);' +
        'padding:8px 16px;border-radius:8px;font-size:12px;z-index:6;' +
        'box-shadow:0 2px 10px rgba(15,23,42,.14);max-width:80%;text-align:center';
      wrap.appendChild(box);
    }
    box.textContent = msg;
    box.style.background = isError ? '#fef2f2' : '#eff6ff';
    box.style.color = isError ? '#b91c1c' : '#1d4ed8';
    box.style.border = '1px solid ' + (isError ? '#fecaca' : '#bfdbfe');
    box.style.display = 'block';
    clearTimeout(box._timer);
    box._timer = setTimeout(() => { box.style.display = 'none'; }, 3200);
  }

  function resizeCanvas() {
    const rect = wrap.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    state.w = rect.width;
    state.h = rect.height;
    canvas.width = Math.max(1, Math.round(rect.width * dpr));
    canvas.height = Math.max(1, Math.round(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    state.dirty = true;
  }

  function prepare(rawNodes, rawEdges) {
    const oldPos = new Map(state.nodes.map(n => [n.id, { x: n.x, y: n.y }]));
    const nodes = rawNodes.map((n, i) => {
      const id = String(n.id ?? n.entity_id ?? '');
      const prev = oldPos.get(id);
      const angle = (i / Math.max(1, rawNodes.length)) * Math.PI * 2;
      const r = 50 + Math.sqrt(i + 1) * 22;
      return {
        id,
        label: id,
        type: String(n.entity_type || 'UNKNOWN'),
        description: String(n.description || ''),
        source_id: String(n.source_id || ''),
        file_path: String(n.file_path || ''),
        created_at: n.created_at || null,
        x: prev ? prev.x : Math.cos(angle) * r,
        y: prev ? prev.y : Math.sin(angle) * r,
        vx: 0, vy: 0, degree: 0,
      };
    });
    const byId = new Map(nodes.map(n => [n.id, n]));
    const edges = [];
    const edgeByKey = new Map();
    for (const e of rawEdges) {
      const source = String(e.source ?? e.src_id ?? '');
      const target = String(e.target ?? e.tgt_id ?? '');
      const a = byId.get(source);
      const b = byId.get(target);
      if (!a || !b) continue;
      const key = edgeKey(source, target);
      const item = {
        key, source, target, a, b,
        description: String(e.description || ''),
        keywords: String(e.keywords || ''),
        weight: Number(e.weight ?? 1),
        source_id: String(e.source_id || ''),
        file_path: String(e.file_path || ''),
        created_at: e.created_at || null,
      };
      edges.push(item);
      edgeByKey.set(key, item);
      a.degree++;
      b.degree++;
    }
    state.nodes = nodes;
    state.edges = edges;
    state.byId = byId;
    state.edgeByKey = edgeByKey;

    const typeCounts = new Map();
    for (const n of nodes) typeCounts.set(n.type, (typeCounts.get(n.type) || 0) + 1);
    state.typeCounts = typeCounts;

    // 更新类型下拉与图例
    const currentType = typeEl.value;
    typeEl.innerHTML = '<option value="">全部类型</option>' +
      [...typeCounts.entries()].sort((a, b) => b[1] - a[1])
        .map(([t, c]) => `<option value="${esc(t)}">${esc(t)} (${c})</option>`).join('');
    typeEl.value = [...typeCounts.keys()].includes(currentType) ? currentType : '';
    legend.innerHTML = [...typeCounts.entries()].sort((a, b) => b[1] - a[1])
      .map(([t, c]) => `<span><i style="background:${typeColor(t)}"></i>${esc(t)} ${c}</span>`).join('');
    countEl.textContent = `${nodes.length} 节点 / ${edges.length} 关系`;

    // 保留选中项，若已不存在则清空
    if (state.selected) {
      const ok = state.selected.kind === 'node'
        ? byId.has(state.selected.id)
        : edgeByKey.has(state.selected.key);
      if (!ok) state.selected = null;
    }
    recomputeVisibility();
    state.alpha = 1;
    state.dirty = true;
  }

  function recomputeVisibility() {
    const q = searchEl.value.trim().toLowerCase();
    const type = typeEl.value;
    let vis = new Set();
    for (const n of state.nodes) {
      const okType = !type || n.type === type;
      const okQ = !q || n.label.toLowerCase().includes(q)
        || n.type.toLowerCase().includes(q)
        || n.description.toLowerCase().includes(q);
      if (okType && okQ) vis.add(n.id);
    }
    if (neighborEl.checked && state.selected && state.selected.kind === 'node'
      && vis.has(state.selected.id)) {
      const keep = new Set([state.selected.id]);
      for (const e of state.edges) {
        if (e.source === state.selected.id) keep.add(e.target);
        else if (e.target === state.selected.id) keep.add(e.source);
      }
      vis = new Set([...vis].filter(id => keep.has(id)));
    }
    state.visibleIds = vis;
    state.visibleEdges = state.edges.filter(e => vis.has(e.source) && vis.has(e.target));
    state.dirty = true;
  }

  function fitView() {
    const nodes = state.nodes.filter(n => state.visibleIds.has(n.id));
    const list = nodes.length ? nodes : state.nodes;
    if (!list.length) {
      state.tx = state.w / 2;
      state.ty = state.h / 2;
      state.scale = 1;
      state.dirty = true;
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of list) {
      if (n.x < minX) minX = n.x;
      if (n.x > maxX) maxX = n.x;
      if (n.y < minY) minY = n.y;
      if (n.y > maxY) maxY = n.y;
    }
    const pad = 70;
    const sx = (state.w - pad * 2) / Math.max(1, maxX - minX);
    const sy = (state.h - pad * 2) / Math.max(1, maxY - minY);
    state.scale = Math.max(0.12, Math.min(1.5, Math.min(sx, sy)));
    state.tx = state.w / 2 - (minX + maxX) / 2 * state.scale;
    state.ty = state.h / 2 - (minY + maxY) / 2 * state.scale;
    state.dirty = true;
  }

  function reheat() {
    state.alpha = Math.max(state.alpha, 0.35);
    state.dirty = true;
  }

  function tick() {
    if (state.alpha <= 0.002) return;
    const nodes = state.nodes;
    const n = nodes.length;
    const k = state.alpha;
    const dragNode = state.drag && state.drag.kind === 'node' ? state.drag.node : null;

    // 大图时抽样计算斥力，避免 O(N²) 卡顿（力按步长补偿）
    const step = n > 400 ? Math.ceil(n / 400) : 1;
    for (let i = 0; i < n; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < n; j += step) {
        const b = nodes[j];
        let dx = a.x - b.x, dy = a.y - b.y;
        let d2 = dx * dx + dy * dy;
        if (d2 < 0.01) {
          dx = (Math.random() - 0.5) * 2;
          dy = (Math.random() - 0.5) * 2;
          d2 = dx * dx + dy * dy;
        }
        if (d2 > 90000) continue;
        const d = Math.sqrt(d2);
        const f = (3200 / d2) * k * step;
        const fx = dx / d * f, fy = dy / d * f;
        a.vx += fx; a.vy += fy;
        b.vx -= fx; b.vy -= fy;
      }
    }

    for (const e of state.edges) {
      const dx = e.b.x - e.a.x, dy = e.b.y - e.a.y;
      const d = Math.max(1, Math.hypot(dx, dy));
      const f = (d - 105) * 0.03 * k;
      const fx = dx / d * f, fy = dy / d * f;
      e.a.vx += fx; e.a.vy += fy;
      e.b.vx -= fx; e.b.vy -= fy;
    }

    for (const node of nodes) {
      if (node === dragNode) { node.vx = 0; node.vy = 0; continue; }
      node.vx += -node.x * 0.004 * k;
      node.vy += -node.y * 0.004 * k;
      node.vx *= 0.82;
      node.vy *= 0.82;
      const speed = Math.hypot(node.vx, node.vy);
      if (speed > 14) { node.vx *= 14 / speed; node.vy *= 14 / speed; }
      node.x += node.vx;
      node.y += node.vy;
    }
    state.alpha *= 0.985;
    state.dirty = true;
  }

  function worldToScreen(x, y) {
    return [x * state.scale + state.tx, y * state.scale + state.ty];
  }
  function screenToWorld(x, y) {
    return [(x - state.tx) / state.scale, (y - state.ty) / state.scale];
  }

  function draw() {
    const w = state.w, h = state.h;
    ctx.clearRect(0, 0, w, h);
    const sel = state.selected;
    const selNodeId = sel && sel.kind === 'node' ? sel.id : null;
    const selEdgeKey = sel && sel.kind === 'edge' ? sel.key : null;
    const showLabels = labelsEl.checked;
    const q = searchEl.value.trim().toLowerCase();
    const hitIds = new Set();
    if (q) {
      for (const n of state.nodes) {
        if (state.visibleIds.has(n.id) && (n.label.toLowerCase().includes(q)
          || n.type.toLowerCase().includes(q) || n.description.toLowerCase().includes(q))) {
          hitIds.add(n.id);
        }
      }
    }

    // 边
    for (const e of state.visibleEdges) {
      const [x1, y1] = worldToScreen(e.a.x, e.a.y);
      const [x2, y2] = worldToScreen(e.b.x, e.b.y);
      const isSel = e.key === selEdgeKey;
      const isAdj = selNodeId && (e.source === selNodeId || e.target === selNodeId);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.lineWidth = isSel ? 2.6 : (isAdj ? 1.8 : 1);
      ctx.strokeStyle = isSel ? '#dc2626' : (isAdj ? '#2563eb' : 'rgba(100,116,139,.32)');
      ctx.stroke();
      if ((isSel || isAdj) && state.scale > 0.55 && e.description) {
        const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
        const text = e.description.length > 22 ? e.description.slice(0, 22) + '…' : e.description;
        ctx.font = '10px "Microsoft YaHei", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const tw = ctx.measureText(text).width;
        ctx.fillStyle = 'rgba(255,255,255,.9)';
        ctx.fillRect(mx - tw / 2 - 3, my - 8, tw + 6, 16);
        ctx.fillStyle = isSel ? '#b91c1c' : '#334155';
        ctx.fillText(text, mx, my);
      }
    }

    // 节点
    for (const n of state.nodes) {
      if (!state.visibleIds.has(n.id)) continue;
      const [x, y] = worldToScreen(n.x, n.y);
      const r = Math.max(3, radiusOf(n) * state.scale);
      const isSel = n.id === selNodeId;
      const isHover = state.hover && state.hover.kind === 'node' && state.hover.id === n.id;
      if (isSel || isHover) {
        ctx.beginPath();
        ctx.arc(x, y, r + 5, 0, Math.PI * 2);
        ctx.fillStyle = isSel ? 'rgba(37,99,235,.18)' : 'rgba(37,99,235,.1)';
        ctx.fill();
      }
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = typeColor(n.type);
      ctx.fill();
      ctx.lineWidth = isSel ? 2.4 : 1.2;
      ctx.strokeStyle = isSel ? '#0f172a' : '#fff';
      ctx.stroke();

      if (showLabels && (state.scale > 0.5 || isSel || hitIds.has(n.id))) {
        const label = n.label.length > 18 ? n.label.slice(0, 18) + '…' : n.label;
        ctx.font = (isSel || hitIds.has(n.id) ? '600 ' : '') + '11px "Microsoft YaHei", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        ctx.lineWidth = 3;
        ctx.strokeStyle = 'rgba(255,255,255,.92)';
        ctx.strokeText(label, x, y + r + 3);
        ctx.fillStyle = isSel ? '#1d4ed8' : '#1e293b';
        ctx.fillText(label, x, y + r + 3);
      }
    }
    state.dirty = false;
  }

  function loop() {
    if (state.active) {
      tick();
      if (state.dirty) draw();
    }
    requestAnimationFrame(loop);
  }

  // ---------- 命中检测 ----------
  function hitNode(sx, sy) {
    const [wx, wy] = screenToWorld(sx, sy);
    for (let i = state.nodes.length - 1; i >= 0; i--) {
      const n = state.nodes[i];
      if (!state.visibleIds.has(n.id)) continue;
      const r = radiusOf(n) + 4 / state.scale;
      if ((wx - n.x) ** 2 + (wy - n.y) ** 2 <= r * r) return n;
    }
    return null;
  }

  function hitEdge(sx, sy) {
    const [wx, wy] = screenToWorld(sx, sy);
    const tol = 6 / state.scale;
    let best = null, bestDist = tol;
    for (const e of state.visibleEdges) {
      const ax = e.a.x, ay = e.a.y, bx = e.b.x, by = e.b.y;
      const dx = bx - ax, dy = by - ay;
      const len2 = dx * dx + dy * dy;
      if (len2 < 1e-6) continue;
      let t = ((wx - ax) * dx + (wy - ay) * dy) / len2;
      if (t < 0.04 || t > 0.96) continue;
      const px = ax + t * dx, py = ay + t * dy;
      const d = Math.hypot(wx - px, wy - py);
      if (d < bestDist) { bestDist = d; best = e; }
    }
    return best;
  }

  function localPos(e) {
    const r = canvas.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }

  canvas.addEventListener('mousedown', e => {
    const [sx, sy] = localPos(e);
    const node = hitNode(sx, sy);
    state.dragMoved = false;
    if (node) {
      state.drag = { kind: 'node', node, sx, sy };
    } else {
      state.drag = { kind: 'pan', sx, sy, tx: state.tx, ty: state.ty };
      canvas.classList.add('dragging');
    }
  });

  window.addEventListener('mousemove', e => {
    if (!state.active) return;
    const [sx, sy] = localPos(e);
    if (state.drag) {
      const dx = sx - state.drag.sx, dy = sy - state.drag.sy;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) state.dragMoved = true;
      if (state.drag.kind === 'pan') {
        state.tx = state.drag.tx + dx;
        state.ty = state.drag.ty + dy;
        state.dirty = true;
      } else {
        const [wx, wy] = screenToWorld(sx, sy);
        state.drag.node.x = wx;
        state.drag.node.y = wy;
        reheat();
      }
      return;
    }
    const node = hitNode(sx, sy);
    const edge = node ? null : hitEdge(sx, sy);
    const hover = node ? { kind: 'node', id: node.id } : (edge ? { kind: 'edge', key: edge.key } : null);
    const changed = JSON.stringify(hover) !== JSON.stringify(state.hover);
    state.hover = hover;
    if (changed) state.dirty = true;
    if (node) {
      tooltip.innerHTML = `<b>${esc(node.label)}</b>${esc(node.type)} · ${esc(node.description.slice(0, 120) || '无描述')}`;
      tooltip.style.display = 'block';
      tooltip.style.left = Math.min(sx + 14, state.w - 315) + 'px';
      tooltip.style.top = Math.min(sy + 14, state.h - 80) + 'px';
      canvas.style.cursor = 'pointer';
    } else if (edge) {
      tooltip.innerHTML = `<b>${esc(edge.source)} → ${esc(edge.target)}</b>${esc(edge.description.slice(0, 120) || '无描述')}`;
      tooltip.style.display = 'block';
      tooltip.style.left = Math.min(sx + 14, state.w - 315) + 'px';
      tooltip.style.top = Math.min(sy + 14, state.h - 80) + 'px';
      canvas.style.cursor = 'pointer';
    } else {
      tooltip.style.display = 'none';
      canvas.style.cursor = 'grab';
    }
  });

  window.addEventListener('mouseup', e => {
    if (!state.drag) return;
    const [sx, sy] = localPos(e);
    const drag = state.drag;
    state.drag = null;
    canvas.classList.remove('dragging');
    if (!state.dragMoved) {
      const node = hitNode(sx, sy);
      if (node) state.selected = { kind: 'node', id: node.id };
      else {
        const edge = hitEdge(sx, sy);
        state.selected = edge ? { kind: 'edge', key: edge.key } : null;
      }
      recomputeVisibility();
      renderDetail();
      state.dirty = true;
    }
  });

  canvas.addEventListener('dblclick', e => {
    const [sx, sy] = localPos(e);
    const node = hitNode(sx, sy);
    if (node) {
      state.selected = { kind: 'node', id: node.id };
      renderDetail();
      openEditor('editNode');
    }
  });

  canvas.addEventListener('wheel', e => {
    e.preventDefault();
    const [sx, sy] = localPos(e);
    const [wx, wy] = screenToWorld(sx, sy);
    const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    state.scale = Math.max(0.08, Math.min(4, state.scale * factor));
    state.tx = sx - wx * state.scale;
    state.ty = sy - wy * state.scale;
    state.dirty = true;
  }, { passive: false });

  // ---------- 右侧详情面板 ----------
  function fieldHtml(key, val) {
    return `<div class="side-field"><div class="k">${esc(key)}</div>` +
      `<div class="v">${esc(val || '（空）')}</div></div>`;
  }

  function renderDetail() {
    const sel = state.selected;
    if (!sel) {
      detailEl.innerHTML = '点击画布中的节点或关系边，查看并编辑其属性。'
        + (neighborEl.checked ? '<div style="margin-top:8px;color:var(--muted);font-size:12px">「仅看邻域」模式下，先选中一个节点即可聚焦其直接关联。</div>' : '');
      return;
    }
    if (sel.kind === 'node') {
      const n = state.byId.get(sel.id);
      if (!n) { state.selected = null; renderDetail(); return; }
      const edges = state.edges.filter(e => e.source === n.id || e.target === n.id);
      const links = edges.map(e => {
        const other = e.source === n.id ? e.target : e.source;
        return `<button class="side-link-item" data-act="selectEdge" data-key="${esc(e.key)}">`
          + `${esc(other)}<small>${esc((e.description || '').slice(0, 70))}</small></button>`;
      }).join('');
      detailEl.innerHTML = `
        <div class="side-title">${esc(n.label)}</div>
        <span class="side-badge" style="background:${typeColor(n.type)}">${esc(n.type)}</span>
        <div class="side-actions">
          <button class="primary" data-act="edit">编辑节点</button>
          <button class="danger" data-act="delete">删除节点</button>
        </div>
        ${fieldHtml('描述', n.description)}
        ${fieldHtml('source_id', n.source_id)}
        ${fieldHtml('file_path', n.file_path)}
        <div class="side-links"><div class="k">关联关系（${edges.length}）</div>${links || '（无）'}</div>`;
    } else {
      const e = state.edgeByKey.get(sel.key);
      if (!e) { state.selected = null; renderDetail(); return; }
      detailEl.innerHTML = `
        <div class="side-title">${esc(e.source)} → ${esc(e.target)}</div>
        <span class="side-badge" style="background:#64748b">关系</span>
        <div class="side-actions">
          <button class="primary" data-act="edit">编辑关系</button>
          <button class="danger" data-act="delete">删除关系</button>
        </div>
        ${fieldHtml('描述', e.description)}
        ${fieldHtml('keywords', e.keywords)}
        ${fieldHtml('weight', e.weight)}
        ${fieldHtml('source_id', e.source_id)}
        ${fieldHtml('file_path', e.file_path)}
        <div class="side-links"><div class="k">端点</div>
          <button class="side-link-item" data-act="selectNode" data-id="${esc(e.source)}">${esc(e.source)}</button>
          <button class="side-link-item" data-act="selectNode" data-id="${esc(e.target)}">${esc(e.target)}</button>
        </div>`;
    }
  }

  detailEl.addEventListener('click', ev => {
    const btn = ev.target.closest('[data-act]');
    if (!btn) return;
    const act = btn.dataset.act;
    if (act === 'selectNode') {
      state.selected = { kind: 'node', id: btn.dataset.id };
      recomputeVisibility();
      renderDetail();
      state.dirty = true;
    } else if (act === 'selectEdge') {
      state.selected = { kind: 'edge', key: btn.dataset.key };
      recomputeVisibility();
      renderDetail();
      state.dirty = true;
    } else if (act === 'edit') {
      openEditor(state.selected.kind === 'node' ? 'editNode' : 'editEdge');
    } else if (act === 'delete') {
      deleteSelected();
    }
  });

  // ---------- 编辑弹窗 ----------
  const EDITOR_META = {
    createNode: { title: '新增节点', method: 'POST', url: '/api/graph/nodes' },
    editNode: { title: '编辑节点', method: 'PUT', url: '/api/graph/nodes' },
    createEdge: { title: '新增关系边', method: 'POST', url: '/api/graph/edges' },
    editEdge: { title: '编辑关系边', method: 'PUT', url: '/api/graph/edges' },
  };
  let editorMode = null;

  function inputField(name, label, value, opts = {}) {
    const req = opts.required ? ' <em>*</em>' : '';
    const tip = opts.tip ? `<div class="tip">${esc(opts.tip)}</div>` : '';
    let ctrl;
    if (opts.hidden) {
      return `<input type="hidden" name="${name}" value="${esc(value)}" />`;
    }
    if (opts.textarea) {
      ctrl = `<textarea name="${name}"${opts.required ? ' required' : ''} placeholder="${esc(opts.placeholder || '')}">${esc(value)}</textarea>`;
    } else {
      ctrl = `<input name="${name}" type="${opts.type || 'text'}" value="${esc(value)}"`
        + (opts.required ? ' required' : '')
        + (opts.datalist ? ` list="${opts.datalist}"` : '')
        + (opts.step ? ` step="${opts.step}"` : '')
        + (opts.readonly ? ' readonly style="background:var(--bg);color:var(--muted)"' : '')
        + ` placeholder="${esc(opts.placeholder || '')}" />`;
    }
    return `<div class="ge-field"><label>${esc(label)}${req}</label>${ctrl}${tip}</div>`;
  }

  function datalistHtml() {
    const names = [...new Set(state.nodes.map(n => n.id))];
    const types = [...state.typeCounts.keys()];
    return `<datalist id="nodeNameList">${names.map(n => `<option value="${esc(n)}"></option>`).join('')}</datalist>`
      + `<datalist id="entityTypeList">${types.map(t => `<option value="${esc(t)}"></option>`).join('')}</datalist>`;
  }

  function friendlyErr(msg) {
    if (/节点重复/.test(msg)) return msg;
    if (/already exists/i.test(msg)) {
      const m = msg.match(/'([^']+)'/);
      return '节点重复：' + (m ? '「' + m[1] + '」' : '该名称') + '已存在于图谱中，不能新增（可选中已有节点直接编辑）';
    }
    if (/does not exist/i.test(msg)) return '指定的节点不存在，请从候选列表中选择现有实体';
    if (/cannot be empty/i.test(msg)) return '必填内容不能为空';
    return msg;
  }

  function checkDuplicateNodeName() {
    const input = editForm.querySelector('[name="entity_name"]');
    if (!input) return false;
    const name = input.value.trim();
    const dup = !!name && state.byId.has(name);
    input.style.borderColor = dup ? '#dc2626' : '';
    document.getElementById('geSubmit').disabled = dup;
    if (dup) {
      editErr.style.color = '#b91c1c';
      editErr.textContent = '节点重复：「' + name + '」已存在于图谱中，不能新增（可选中该节点直接编辑）';
    } else {
      editErr.style.color = 'var(--muted)';
      editErr.textContent = '带 * 的字段为必填项';
    }
    return dup;
  }

  function openEditor(mode) {
    editorMode = mode;
    editErr.textContent = '带 * 的字段为必填项';
    editErr.style.color = 'var(--muted)';
    editTitle.textContent = EDITOR_META[mode].title;
    const types = [...state.typeCounts.keys()];
    let html = datalistHtml();
    if (mode === 'createNode') {
      html += inputField('entity_name', '实体名称', '', { required: true, placeholder: '例如：张三' });
      html += inputField('entity_type', '实体类型', types.includes('person') ? 'person' : 'UNKNOWN',
        { datalist: 'entityTypeList', tip: '如 person / organization / location / image，可自定义' });
      html += inputField('description', '描述', '', { required: true, textarea: true, placeholder: '实体的详细说明' });
      html += '<div class="row">' + inputField('source_id', 'source_id', 'manual_creation')
        + inputField('file_path', 'file_path', 'manual_creation') + '</div>';
    } else if (mode === 'editNode') {
      const n = state.byId.get(state.selected && state.selected.id);
      if (!n) return;
      html += inputField('entity_name', '原名称', n.id, { hidden: true });
      html += inputField('new_name', '实体名称（可改名）', n.id, { required: true, tip: '改名会自动迁移所有关联边' });
      html += inputField('entity_type', '实体类型', n.type, { datalist: 'entityTypeList' });
      html += inputField('description', '描述', n.description, { required: true, textarea: true });
      html += '<div class="row">' + inputField('source_id', 'source_id', n.source_id)
        + inputField('file_path', 'file_path', n.file_path) + '</div>';
    } else if (mode === 'createEdge') {
      html += '<div class="row">'
        + inputField('src_id', '起点实体', '', { required: true, datalist: 'nodeNameList', placeholder: '选择或输入已有实体' })
        + inputField('tgt_id', '终点实体', '', { required: true, datalist: 'nodeNameList', placeholder: '选择或输入已有实体' })
        + '</div>';
      html += inputField('description', '关系描述', '', { required: true, textarea: true, placeholder: '例如：张三与李四是好朋友' });
      html += '<div class="row">' + inputField('keywords', 'keywords', '', { placeholder: '逗号分隔关键词' })
        + inputField('weight', 'weight', '1.0', { type: 'number', step: '0.1' }) + '</div>';
      html += '<div class="row">' + inputField('source_id', 'source_id', 'manual_creation')
        + inputField('file_path', 'file_path', 'manual_creation') + '</div>';
    } else if (mode === 'editEdge') {
      const e = state.edgeByKey.get(state.selected && state.selected.key);
      if (!e) return;
      html += inputField('source', '原起点', e.source, { hidden: true });
      html += inputField('target', '原终点', e.target, { hidden: true });
      html += '<div class="row">'
        + inputField('new_source', '起点实体', e.source, { required: true, datalist: 'nodeNameList' })
        + inputField('new_target', '终点实体', e.target, { required: true, datalist: 'nodeNameList' })
        + '</div>';
      html += '<div class="tip" style="margin:-4px 0 4px">修改起点或终点会删除旧关系并建立新关系</div>';
      html += inputField('description', '关系描述', e.description, { required: true, textarea: true });
      html += '<div class="row">' + inputField('keywords', 'keywords', e.keywords)
        + inputField('weight', 'weight', String(e.weight), { type: 'number', step: '0.1' }) + '</div>';
      html += '<div class="row">' + inputField('source_id', 'source_id', e.source_id)
        + inputField('file_path', 'file_path', e.file_path) + '</div>';
    }
    editForm.innerHTML = html;
    editModal.style.display = 'flex';
    if (mode === 'createNode') {
      const nameInput = editForm.querySelector('[name="entity_name"]');
      if (nameInput) nameInput.addEventListener('input', checkDuplicateNodeName);
    }
    const first = editForm.querySelector('input:not([type=hidden]), textarea');
    if (first) first.focus();
  }

  function closeEditor() {
    editModal.style.display = 'none';
    editorMode = null;
  }

  document.getElementById('geClose').onclick = closeEditor;
  document.getElementById('geCancel').onclick = closeEditor;
  // 「保存」按钮位于 form 之外，需手动触发提交（同时保留浏览器必填校验）
  document.getElementById('geSubmit').onclick = () => editForm.requestSubmit();
  editForm.addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.tagName !== 'TEXTAREA') {
      e.preventDefault();
      editForm.requestSubmit();
    }
  });
  editModal.onclick = e => { if (e.target === editModal) closeEditor(); };

  editForm.addEventListener('submit', async e => {
    e.preventDefault();
    if (!editorMode) return;
    const meta = EDITOR_META[editorMode];
    const body = Object.fromEntries(new FormData(editForm).entries());
    if (body.weight !== undefined && body.weight !== '') body.weight = Number(body.weight);
    if (editorMode === 'createNode' && checkDuplicateNodeName()) return;
    editErr.textContent = '';
    const btn = document.getElementById('geSubmit');
    btn.disabled = true;
    try {
      const resp = await fetch(meta.url, {
        method: meta.method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
      closeEditor();
      if (data.stats && window.updateStatus) window.updateStatus(data.stats);
      await loadGraph(true);
      // 提交后自动选中刚创建/修改的对象
      if (editorMode === 'createNode') state.selected = { kind: 'node', id: data.entity_name };
      else if (editorMode === 'editNode') state.selected = { kind: 'node', id: data.entity_name };
      else if (editorMode === 'createEdge' || editorMode === 'editEdge') {
        state.selected = { kind: 'edge', key: edgeKey(data.source, data.target) };
      }
      recomputeVisibility();
      renderDetail();
      toast('已保存：' + meta.title);
    } catch (err) {
      editErr.style.color = '#b91c1c';
      editErr.textContent = '保存失败：' + friendlyErr(err.message);
    } finally {
      if (editorMode === 'createNode') checkDuplicateNodeName();
      else btn.disabled = false;
    }
  });

  async function deleteSelected() {
    const sel = state.selected;
    if (!sel) return;
    if (sel.kind === 'node') {
      const n = state.byId.get(sel.id);
      if (!n) return;
      if (!confirm(`确定删除节点「${n.id}」吗？\n将同时删除它关联的 ${n.degree} 条关系边。\n（删除前会自动备份图谱）`)) return;
      try {
        const resp = await fetch('/api/graph/nodes', {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ entity_name: n.id }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
        state.selected = null;
        if (data.stats && window.updateStatus) window.updateStatus(data.stats);
        await loadGraph(true);
        toast('已删除节点：' + n.id);
      } catch (err) { toast('删除失败：' + err.message, true); }
    } else {
      const e = state.edgeByKey.get(sel.key);
      if (!e) return;
      if (!confirm(`确定删除关系「${e.source} — ${e.target}」吗？\n（删除前会自动备份图谱）`)) return;
      try {
        const resp = await fetch('/api/graph/edges', {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source: e.source, target: e.target }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
        state.selected = null;
        if (data.stats && window.updateStatus) window.updateStatus(data.stats);
        await loadGraph(true);
        toast('已删除关系：' + e.source + ' — ' + e.target);
      } catch (err) { toast('删除失败：' + err.message, true); }
    }
  }

  // ---------- 加载与菜单交互 ----------
  async function loadGraph(autoFit) {
    if (state.loading) return;
    state.loading = true;
    loading.style.display = 'flex';
    try {
      const resp = await fetch('/api/graph');
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
      prepare(data.nodes || [], data.edges || []);
      if (data.stats && window.updateStatus) window.updateStatus(data.stats);
      state.loaded = true;
      renderDetail();
      if (autoFit !== false) fitView();
    } catch (err) {
      toast('加载图谱失败：' + err.message, true);
    } finally {
      state.loading = false;
      loading.style.display = 'none';
      state.dirty = true;
    }
  }

  function enter() {
    state.active = true;
    resizeCanvas();
    if (!state.loaded) loadGraph(true);
    else { recomputeVisibility(); renderDetail(); state.dirty = true; }
  }

  document.getElementById('addNodeBtn').onclick = () => openEditor('createNode');
  document.getElementById('addEdgeBtn').onclick = () => {
    if (state.nodes.length < 2) { toast('至少需要 2 个节点才能建立关系', true); return; }
    openEditor('createEdge');
  };
  document.getElementById('graphFit').onclick = () => fitView();
  document.getElementById('graphReload').onclick = () => loadGraph(false);
  searchEl.addEventListener('input', recomputeVisibility);
  typeEl.addEventListener('change', recomputeVisibility);
  labelsEl.addEventListener('change', () => { state.dirty = true; });
  neighborEl.addEventListener('change', recomputeVisibility);
  window.addEventListener('resize', () => {
    if (state.active) { resizeCanvas(); state.dirty = true; }
  });

  window.GraphView = {
    enter,
    leave: () => { state.active = false; tooltip.style.display = 'none'; },
    load: () => { if (state.loaded) loadGraph(false); },
    isActive: () => state.active,
  };
  requestAnimationFrame(loop);
})();
