const chatEl = document.getElementById('chat');
const qEl = document.getElementById('q');
const modeEl = document.getElementById('mode');
const sendEl = document.getElementById('send');

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function inlineFmt(s) {
  return escapeHtml(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>');
}
function renderMarkdown(text) {
  const lines = String(text || '').replace(/\\\\/g, '\\').replace(/\r\n/g, '\n').split('\n');
  let html = '', listType = '', inRefs = false;
  const closeList = () => { if (listType) { html += '</' + listType + '>'; listType = ''; } };
  const closeRefs = () => { if (inRefs) { html += '</details>'; inRefs = false; } };
  for (const raw of lines) {
    const line = raw.trimEnd();
    if (!line.trim()) { closeList(); continue; }
    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      closeList();
      const title = h[2].trim();
      if (/^references?$/i.test(title)) {
        closeRefs();
        inRefs = true;
        html += '<details class="refs"><summary>参考来源</summary>';
        continue;
      }
      if (/^response$/i.test(title)) continue;
      closeRefs();
      const level = Math.min(h[1].length + 2, 6);
      html += '<h' + level + '>' + inlineFmt(title) + '</h' + level + '>';
      continue;
    }
    const ul = line.match(/^\s*[-*+]\s+(.*)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (ul || ol) {
      const type = ul ? 'ul' : 'ol';
      if (listType !== type) { closeList(); html += '<' + type + '>'; listType = type; }
      html += '<li>' + inlineFmt((ul || ol)[1]) + '</li>';
      continue;
    }
    closeList();
    closeRefs();
    html += '<p>' + inlineFmt(line) + '</p>';
  }
  closeList();
  closeRefs();
  return html;
}

function addMessage(role, text) {
  const row = document.createElement('div');
  row.className = 'msg ' + role;
  if (role === 'user') {
    const b = document.createElement('div');
    b.className = 'bubble';
    b.textContent = text;
    row.appendChild(b);
  } else {
    const wrap = document.createElement('div');
    wrap.className = 'answer-wrap';
    const who = document.createElement('div');
    who.className = 'who';
    who.textContent = '知识图谱';
    const b = document.createElement('div');
    b.className = 'bubble';
    b.innerHTML = renderMarkdown(text);
    wrap.appendChild(who);
    wrap.appendChild(b);
    row.appendChild(wrap);
  }
  chatEl.appendChild(row);
  chatEl.scrollTop = chatEl.scrollHeight;
  return row;
}

function addImages(row, images) {
  if (!images || !images.length) return;
  const grid = document.createElement('div');
  grid.className = 'images';
  for (const im of images) {
    const card = document.createElement('div');
    card.className = 'img-card';
    const img = document.createElement('img');
    img.src = im.url;
    img.alt = im.name;
    img.onclick = () => {
      document.getElementById('lbimg').src = im.url;
      document.getElementById('lightbox').style.display = 'flex';
    };
    const meta = document.createElement('div');
    meta.className = 'img-meta';
    const name = document.createElement('div');
    name.className = 'img-name';
    name.textContent = im.name;
    name.title = im.path;
    const desc = document.createElement('div');
    desc.className = 'img-desc';
    desc.textContent = im.desc || '（无文字说明）';
    const score = document.createElement('div');
    score.className = 'img-score';
    score.textContent = '相关度 ' + im.score;
    meta.appendChild(name); meta.appendChild(desc); meta.appendChild(score);
    card.appendChild(img); card.appendChild(meta);
    grid.appendChild(card);
  }
  row.querySelector('.answer-wrap').appendChild(grid);
  chatEl.scrollTop = chatEl.scrollHeight;
}

function addLoading() {
  const row = document.createElement('div');
  row.className = 'msg loading-msg';
  row.innerHTML = '<div class="loading-pill"><span class="spinner"></span><span>正在检索知识图谱</span><span class="loading-dots"><i></i><i></i><i></i></span></div>';
  chatEl.appendChild(row);
  chatEl.scrollTop = chatEl.scrollHeight;
  return row;
}

async function ask(text) {
  const query = (text || qEl.value).trim();
  if (!query) return;
  qEl.value = '';
  addMessage('user', query);
  const loading = addLoading();
  try {
    const resp = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, mode: modeEl.value })
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const data = await resp.json();
    loading.remove();
    const row = addMessage('assistant', data.answer || '（无回答）');
    addImages(row, data.images);
  } catch (e) {
    loading.remove();
    addMessage('assistant', '请求失败：' + e.message);
  }
  chatEl.scrollTop = chatEl.scrollHeight;
}

sendEl.onclick = () => ask();

// 顶部菜单：对话 / 知识图谱
const navMenu = document.getElementById('navMenu');
function switchView(view) {
  document.body.dataset.view = view;
  for (const b of navMenu.querySelectorAll('.tab')) {
    b.classList.toggle('active', b.dataset.view === view);
  }
  if (view === 'graph') {
    if (window.GraphView) window.GraphView.enter();
  } else if (window.GraphView) {
    window.GraphView.leave();
  }
  if (view === 'config' && window.ConfigView) window.ConfigView.enter();
}
navMenu.addEventListener('click', e => {
  const b = e.target.closest('.tab');
  if (b) switchView(b.dataset.view);
});
document.body.dataset.view = 'chat';

document.getElementById('reloadGraph').onclick = async () => {
  try {
    const resp = await fetch('/api/reload', { method: 'POST' });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
    updateStatus(data.stats);
    if (window.GraphView) window.GraphView.load();
    addSystemMessage('已从 rag_storage 重新加载图谱：' + data.stats.nodes + ' 实体 / ' + data.stats.edges + ' 关系');
  } catch (e) {
    addSystemMessage('刷新图谱失败：' + e.message);
  }
};
qEl.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask(); }
});
document.getElementById('lightbox').onclick = () => {
  document.getElementById('lightbox').style.display = 'none';
};

const upModal = document.getElementById('uploadModal');
const fileInput = document.getElementById('fileInput');
const dropZone = document.getElementById('dropZone');
const upLog = document.getElementById('upLog');
const startUpload = document.getElementById('startUpload');
let pendingFiles = [];

function updateStatus(s) {
  const backend = s.graph_backend ? ' · ' + s.graph_backend : '';
  document.getElementById('st').textContent = `图谱 ${s.nodes} 实体 / ${s.edges} 关系 / ${s.images} 张图片${backend}`;
}
function addSystemMessage(text) {
  const row = document.createElement('div');
  row.className = 'msg';
  const b = document.createElement('div');
  b.className = 'bubble';
  b.style.background = 'var(--accent-soft)';
  b.style.borderColor = '#bfdbfe';
  b.style.fontSize = '12px';
  b.textContent = text;
  row.appendChild(b);
  chatEl.appendChild(row);
  chatEl.scrollTop = chatEl.scrollHeight;
}
function setFiles(files) {
  pendingFiles = files;
  startUpload.disabled = !files.length;
  upLog.innerHTML = '';
  for (const f of files) {
    const d = document.createElement('div');
    d.textContent = '待上传：' + f.name + ' (' + Math.max(1, Math.round(f.size / 1024)) + ' KB)';
    upLog.appendChild(d);
  }
}
document.getElementById('openUpload').onclick = () => { upModal.style.display = 'flex'; };
document.getElementById('closeUpload').onclick = () => { upModal.style.display = 'none'; };
upModal.onclick = e => { if (e.target === upModal) upModal.style.display = 'none'; };
dropZone.onclick = () => fileInput.click();
fileInput.onchange = () => setFiles([...fileInput.files]);
dropZone.ondragover = e => { e.preventDefault(); dropZone.classList.add('over'); };
dropZone.ondragleave = () => dropZone.classList.remove('over');
dropZone.ondrop = e => { e.preventDefault(); dropZone.classList.remove('over'); setFiles([...e.dataTransfer.files]); };

// 轮询后端入库进度：每 1.5 秒拉取一次 /api/upload/progress，
// 将当前阶段写入 line（阶段 x/y：{stage}，已用 xx 秒），返回 stop() 用于结束轮询。
function pollUploadProgress(line) {
  let timer = null;
  let stopped = false;
  const tick = async () => {
    if (stopped) return;
    try {
      const resp = await fetch('/api/upload/progress');
      if (!resp.ok) return;
      const p = await resp.json();
      if (p.busy) {
        const stage = p.stage_total ? ('阶段 ' + p.stage_index + '/' + p.stage_total + '：') : '';
        line.textContent = '入库中：' + p.filename + ' —— ' + stage + p.stage + '（已用 ' + p.elapsed + ' 秒）';
        line.classList.add('stage');
      } else {
        line.textContent = '入库中：' + line.dataset.name + ' ...';
        line.classList.remove('stage');
      }
      upLog.scrollTop = upLog.scrollHeight;
    } catch (e) { /* 轮询失败忽略，等下一轮 */ }
  };
  timer = setInterval(tick, 1500);
  tick();
  return {
    stop() {
      stopped = true;
      if (timer) clearInterval(timer);
      line.classList.remove('stage');
    }
  };
}

async function uploadFiles() {
  if (!pendingFiles.length) return;
  startUpload.disabled = true;
  upLog.innerHTML = '';
  for (const f of pendingFiles) {
    const line = document.createElement('div');
    line.dataset.name = f.name;
    line.textContent = '入库中：' + f.name + ' ...';
    upLog.appendChild(line);
    const poll = pollUploadProgress(line);
    const fd = new FormData();
    fd.append('file', f);
    try {
      const resp = await fetch('/api/upload', { method: 'POST', body: fd });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
      const st = data.stats;
      line.textContent = '完成：' + f.name + '（' + data.method + '，图谱 ' + st.nodes + ' 实体 / ' + st.edges + ' 关系 / ' + st.images + ' 图片）';
      updateStatus(st);
      if (window.GraphView) window.GraphView.load();
      addSystemMessage('已入库 ' + f.name + '：' + data.method);
    } catch (e) {
      line.textContent = '失败：' + f.name + ' — ' + e.message;
    } finally {
      poll.stop();
    }
    upLog.scrollTop = upLog.scrollHeight;
  }
  pendingFiles = [];
  fileInput.value = '';
  startUpload.disabled = false;
}
startUpload.onclick = uploadFiles;

const IMAGE_EXTS = ['.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff', '.gif'];
const imageModal = document.getElementById('imageUploadModal');
const imageFileInput = document.getElementById('imageFileInput');
const imageDropZone = document.getElementById('imageDropZone');
const imageUpLog = document.getElementById('imageUpLog');
const startImageUpload = document.getElementById('startImageUpload');
let pendingImageFiles = [];

function extOf(name) {
  const i = name.lastIndexOf('.');
  return i < 0 ? '' : name.slice(i).toLowerCase();
}
function setImageFiles(files) {
  pendingImageFiles = files;
  startImageUpload.disabled = !files.length;
  imageUpLog.innerHTML = '';
  const imgs = new Map(), txts = new Set();
  for (const f of files) {
    const e = extOf(f.name);
    const stem = f.name.slice(0, f.name.length - e.length);
    if (e === '.txt') txts.add(stem);
    else if (IMAGE_EXTS.includes(e)) imgs.set(stem, f.name);
  }
  for (const [stem, name] of imgs) {
    const d = document.createElement('div');
    d.textContent = txts.has(stem)
      ? '待入库：' + name + ' + ' + stem + '.txt'
      : '未附带 txt：' + name + '（将尝试匹配 input/images/' + stem + '.txt）';
    if (!txts.has(stem)) d.style.color = '#b91c1c';
    imageUpLog.appendChild(d);
  }
  for (const stem of txts) {
    if (!imgs.has(stem)) {
      const d = document.createElement('div');
      d.textContent = '仅 txt：' + stem + '.txt（将匹配 input/images/ 中已有同名图片）';
      d.style.color = 'var(--muted)';
      imageUpLog.appendChild(d);
    }
  }
}
document.getElementById('openImageUpload').onclick = () => { imageModal.style.display = 'flex'; };
document.getElementById('closeImageUpload').onclick = () => { imageModal.style.display = 'none'; };
imageModal.onclick = e => { if (e.target === imageModal) imageModal.style.display = 'none'; };
imageDropZone.onclick = () => imageFileInput.click();
imageFileInput.onchange = () => setImageFiles([...imageFileInput.files]);
imageDropZone.ondragover = e => { e.preventDefault(); imageDropZone.classList.add('over'); };
imageDropZone.ondragleave = () => imageDropZone.classList.remove('over');
imageDropZone.ondrop = e => { e.preventDefault(); imageDropZone.classList.remove('over'); setImageFiles([...e.dataTransfer.files]); };

async function uploadImages() {
  if (!pendingImageFiles.length) return;
  startImageUpload.disabled = true;
  const fd = new FormData();
  for (const f of pendingImageFiles) fd.append('files', f);
  const line = document.createElement('div');
  line.textContent = '正在解析并入库图片与说明...';
  imageUpLog.appendChild(line);
  // 图片入库也轮询进度（复用同一全局进度状态）
  let timer = null, stopped = false;
  const tick = async () => {
    if (stopped) return;
    try {
      const resp = await fetch('/api/upload/progress');
      if (!resp.ok) return;
      const p = await resp.json();
      if (p.busy) {
        const stage = p.stage_total ? ('阶段 ' + p.stage_index + '/' + p.stage_total + '：') : '';
        line.textContent = '入库中：' + p.filename + ' —— ' + stage + p.stage + '（已用 ' + p.elapsed + ' 秒）';
        line.classList.add('stage');
      }
      imageUpLog.scrollTop = imageUpLog.scrollHeight;
    } catch (e) { /* 忽略 */ }
  };
  timer = setInterval(tick, 1500);
  tick();
  try {
    const resp = await fetch('/api/upload/images', { method: 'POST', body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
    line.textContent = '完成：入库 ' + data.count + ' 组图片（' + data.entities + ' 实体 / '
      + data.relationships + ' 关系），保存至 ' + data.saved_dir;
    updateStatus(data.stats);
    if (window.GraphView) window.GraphView.load();
    addSystemMessage('已入库 ' + data.count + ' 组图片及说明：' + data.images.join('、'));
  } catch (e) {
    line.textContent = '失败：' + e.message;
    line.style.color = '#b91c1c';
  } finally {
    stopped = true;
    if (timer) clearInterval(timer);
    line.classList.remove('stage');
  }
  imageUpLog.scrollTop = imageUpLog.scrollHeight;
  pendingImageFiles = [];
  imageFileInput.value = '';
  startImageUpload.disabled = false;
}
startImageUpload.onclick = uploadImages;

fetch('/api/status').then(r => r.json()).then(s => {
  updateStatus(s);
  const quick = ['知识图谱里有哪些内容？'];
  const box = document.getElementById('quick');
  for (const t of quick) {
    const b = document.createElement('button');
    b.textContent = t;
    b.onclick = () => ask(t);
    box.appendChild(b);
  }
}).catch(() => { });
