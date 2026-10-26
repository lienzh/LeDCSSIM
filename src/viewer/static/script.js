let _stickyErrUntil = 0;   // 错误信息粘到此时间戳, pollStatus 不覆盖
function setStatus(msg, cls) {
  // 保留光标位置指示器
  const cp = document.getElementById('cursorpos');
  const cpHtml = cp ? cp.outerHTML : '';
  document.getElementById('status').innerHTML =
    cpHtml + (cls ? `<span class="${cls}">${msg}</span>` : msg);
  if (cls === 'err') {
    _stickyErrUntil = Date.now() + 15000;   // 错误持续 15 秒不被定时刷新覆盖
    try { console.error('[viewer]', msg); } catch(e) {}   // 同步到 DevTools 永久留底
    showErr(msg);                           // 同步到 errBox (可选中/复制, 持久到关掉)
  }
}

// ===== 错误持久面板 (可复制) =====
function showErr(msg) {
  const box = document.getElementById('errBox');
  const span = document.getElementById('errMsg');
  if (!box || !span) return;
  // 文本化 (去掉 HTML 标记, 便于复制原始内容)
  const tmp = document.createElement('div'); tmp.innerHTML = msg;
  const text = (tmp.textContent || tmp.innerText || msg).trim();
  span.textContent = text;
  box.style.display = 'block';
}
function closeErr() { document.getElementById('errBox').style.display = 'none'; }
async function copyErr() {
  const txt = document.getElementById('errMsg').textContent || '';
  try {
    await navigator.clipboard.writeText(txt);
    setStatus('✓ 已复制错误到剪贴板', 'ok');
  } catch (e) {
    // 退路: 旧浏览器
    const ta = document.createElement('textarea');
    ta.value = txt; document.body.appendChild(ta);
    ta.select(); document.execCommand('copy'); document.body.removeChild(ta);
    setStatus('✓ 已复制 (兼容模式)', 'ok');
  }
}

// ===== OPC 端点切换 (本地 / VM) =====
let _epCfg = null;   // {mode, local, vm, url, running}
async function refreshEndpoint() {
  try {
    const r = await fetch('/api/opc/endpoint');
    _epCfg = await r.json();
    const bl = document.getElementById('btnEpLocal');
    const bv = document.getElementById('btnEpVm');
    const url = document.getElementById('epUrl');
    if (bl) bl.className = (_epCfg.mode === 'local') ? 'primary' : '';
    if (bv) bv.className = (_epCfg.mode === 'vm') ? 'primary' : '';
    if (url) url.textContent = _epCfg.url || '';
  } catch(e) { /* 忽略 */ }
}
async function setEndpoint(mode) {
  const r = await fetch('/api/opc/endpoint', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({mode: mode}),
  });
  const d = await r.json();
  if (!d.ok) { setStatus('✗ ' + d.error, 'err'); return; }
  await refreshEndpoint();
  refreshProbe();  // 切换后立即拉一次探活结果 (后端 set_endpoint_mode 已触发探活)
  setStatus(`✓ OPC 端点切到 [${mode==='vm'?'VM':'本地'}] ${d.url}`, 'ok');
}
async function editVmIp() {
  if (!_epCfg) await refreshEndpoint();
  const cur = (_epCfg && _epCfg.vm) || 'opc.tcp://192.168.135.142:9440';
  const v = prompt('VM 的 OPC URL (含协议+端口):', cur);
  if (!v) return;
  const r = await fetch('/api/opc/endpoint', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({mode: (_epCfg && _epCfg.mode) || 'local', vm: v.trim()}),
  });
  const d = await r.json();
  if (!d.ok) { setStatus('✗ ' + d.error, 'err'); return; }
  await refreshEndpoint();
  refreshProbe();
  setStatus(`✓ VM URL 已更新: ${d.vm}`, 'ok');
}

// ===== OPC 端点可达性探活 — 3s 自动刷新 =====
// 端点旁的 [⏳/🟢/🔴] 状态点, 切换/改 URL 后立即重探一次, 不需用户点【▶ 运行】
async function refreshProbe() {
  try {
    const r = await fetch('/api/opc/probe');
    const d = await r.json();
    const el = document.getElementById('epProbe');
    if (!el) return;
    if (d.running) {
      el.textContent = '🟢';
      el.title = `OPC 循环运行中 — ${d.url}`;
    } else if (d.ok === true) {
      el.textContent = `🟢 ${d.latency_ms}ms`;
      el.title = `端口可达 (${d.host}:${d.port}, 探测 ${d.latency_ms}ms) — 可以点【▶ 运行】`;
    } else if (d.ok === false) {
      el.textContent = '🔴';
      el.title = `不通: ${d.error || '未知错误'}  (${d.url})`;
    } else {
      el.textContent = '⏳';
      el.title = '探活中…';
    }
  } catch(e) { /* 忽略 */ }
}
async function probeNow() {
  // 用户主动点状态点 → 立即强制探一次
  const el = document.getElementById('epProbe');
  if (el) { el.textContent = '⏳'; el.title = '探活中…'; }
  try {
    await fetch('/api/opc/probe', {method: 'POST'});
  } catch(e) { /* 忽略 */ }
  refreshProbe();
}
async function loadProjects(){
  try{
    const d = await (await fetch('/api/project')).json();
    const sel = document.getElementById('projSel');
    sel.innerHTML = '';
    for (const p of d.projects){
      const o = document.createElement('option');
      o.value = p.name; o.textContent = p.display;
      if (p.name === d.active) o.selected = true;
      sel.appendChild(o);
    }
  }catch(e){ /* 工程 API 不可用时下拉留空, 不影响其它功能 */ }
}
async function switchProject(){
  const sel = document.getElementById('projSel');
  const name = sel.value;
  if (!confirm('切换到工程 [' + name + '] ?\n编辑器/状态/端点将切到该工程 (内存 RS/LAG 状态清空)。\n未保存的编辑内容会丢失 (切换前自动备份一份)。')){
    await loadProjects(); return;
  }
  // 切换前把 editor 现状备份进当前工程 (沿用 loadScript/autoGen 的惯例)
  try{
    const cur = document.getElementById('editor').value;
    if (cur && cur.trim()){
      await fetch('/api/script/backup', {method:'POST',
          headers:{'Content-Type':'application/json'},
          body: JSON.stringify({content: cur, reason: 'before-switch'})});
    }
  }catch(e){ /* 备份失败不阻塞切换 */ }
  const r = await fetch('/api/project', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({name})});
  const d = await r.json();
  if (!d.ok){ alert(d.error || '切换失败'); await loadProjects(); return; }
  location.reload();
}
loadProjects();
setInterval(refreshProbe, 3000);  // 3s 轮询

// ===== UI 重启 viewer 进程 =====
async function restartViewer() {
  if (!confirm('重启 viewer 进程?\n\n要求:\n• OPC 循环必须先停止\n• 浏览器会自动重连并刷新 (约 3 秒)\n• 内存里的脚本未保存的部分会丢, 已保存的脚本/状态镜像不受影响')) return;
  setStatus('⏳ 重启 viewer 中, 等新进程上线...', 'warn');
  try {
    const r = await fetch('/api/viewer/restart', {method: 'POST'});
    if (r.status === 409) {
      const d = await r.json();
      setStatus('✗ ' + d.error, 'err');
      return;
    }
    // 收到 200 后, 老进程 300ms 后就会退出 — 之后所有 fetch 会失败直到新进程起来
  } catch(e) {
    // 网络异常 — 也可能是老进程已经退了, 没事, 继续轮询新进程
  }
  // 轮询新进程: 每 500ms 试一次 /api/script/status, 最多 20 次 (10s)
  let tries = 0;
  const maxTries = 20;
  const probe = setInterval(async () => {
    tries++;
    try {
      const r = await fetch('/api/script/status', {cache: 'no-cache'});
      if (r.ok) {
        clearInterval(probe);
        setStatus('✓ 新 viewer 已上线, 正在刷新页面...', 'ok');
        setTimeout(() => location.reload(), 300);
        return;
      }
    } catch(e) { /* 还没起来 */ }
    if (tries >= maxTries) {
      clearInterval(probe);
      setStatus('✗ 重启超时 (10s), 请手动 F5 刷新; 若仍不行回终端看输出', 'err');
    }
  }, 500);
}

// ===== 语法高亮 =====
// 函数名来自后端统一函数表 (src/dsl/functions.py + 模型注册表), 由 script.html 注入 DSL_FUNCS
const FN_NAMES = DSL_FUNCS.map(f => f.name);
const FN_RE = new RegExp('\\b(' + FN_NAMES.join('|') + ')\\b(?=\\s*\\()', 'g');

function escHtml2(s) {
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

// 单行染色 — 不做合法性检查 (避免每次输入重计算红底, 拖累性能)
// 合法性靠【保存】按钮做一次性 parser 校验, 错了再跳错行
function hlLine(raw) {
  const trimmed = raw.trim();
  if (!trimmed) return escHtml2(raw) || ' ';
  if (trimmed.startsWith('#')) {
    return `<span class="hl-comment">${escHtml2(raw)}</span>`;
  }
  // 设备模板关键字行: DEFINE 名(形参) / USE 名(实参) / END / INCLUDE 文件
  const mk = raw.match(/^(\s*)(DEFINE|USE|END|INCLUDE)\b(.*)$/);
  if (mk) {
    return escHtml2(mk[1]) + `<span class="hl-macro">${mk[2]}</span>` + escHtml2(mk[3]);
  }
  // 行尾 # 注释
  let codeRaw = raw, cmtRaw = '';
  const m = raw.match(/(\s+#.*)$/);
  if (m) { codeRaw = raw.slice(0, m.index); cmtRaw = m[1]; }
  // 按 = 切两边染色; 没 = 也按整段染色, 不报错
  const eqIdx = codeRaw.indexOf('=');
  const body = eqIdx < 0
    ? colorPart(codeRaw)
    : colorPart(codeRaw.slice(0, eqIdx)) + '<span class="hl-op">=</span>' + colorPart(codeRaw.slice(eqIdx + 1));
  return body + (cmtRaw ? `<span class="hl-comment">${escHtml2(cmtRaw)}</span>` : '');
}

function colorPart(s) {
  // 拆 token 顺序:括号描述 → 函数名 → 短码 → 数字
  // 用 placeholder 避免重复替换
  let out = escHtml2(s);
  // 描述括号 (含半角/全角)
  out = out.replace(/(（[^）]*）|\([^()]*\))/g, '<span class="hl-desc">$1</span>');
  // 函数名 (大写跟着左括号)
  out = out.replace(FN_RE, '<span class="hl-fn">$1</span>');
  // 中间变量 $xxx — data-token 让悬停 elementFromPoint 直接拿到, 不用算坐标
  out = out.replace(/\$[A-Za-z_]\w*/g, m => `<span class="hl-var" data-token="${m}">${m}</span>`);
  // 短码 DPU3013.XXX[.YYY...] — 同上
  out = out.replace(/\bDPU\d{4}(?:\.[A-Z]+\d*[A-Z]*\w*)+/g,
                    m => `<span class="hl-tag" data-token="${m}">${m}</span>`);
  // 数字 (整数 / 小数 / 负数)
  out = out.replace(/(?<![\w.])(-?\d+(?:\.\d+)?)\b/g,
                    '<span class="hl-num">$1</span>');
  // 中缀运算符 + - * / ^ (不影响已染色的 hl-* span 标签里的运算符,
  //  因为标签里的 + - 出现在 class= 之外被忽略 — 我们只染色独立的)
  // 简化处理: 这里不在 span 内做替换会破坏标签结构,所以只在 escape 后的"裸字符"前做.
  // 由于 span 里的属性值是引号包裹的, 不含 + - * / ^,直接替换是安全的.
  out = out.replace(/(\^|\*\*|[+\-*/])(?![^<]*>)/g,
                    '<span class="hl-mathop">$1</span>');
  return out;
}

// debounce 高亮 / 行号 / 补全 — 输入连续时合并到最后一次
let _hlTimer = null, _acTimer = null, _lnTimer = null;
const HIGHLIGHT_FULL_LIMIT = 40000;
const HIGHLIGHT_WINDOW_BUFFER = 45;
const HIGHLIGHT_WINDOW_GUARD = 12;
let _hlCache = { text: null, mode: '', start: 0, end: 0 };
let _hlLinesText = null;
let _hlLines = [];
function scheduleHighlight() {
  if (_hlTimer) clearTimeout(_hlTimer);
  _hlTimer = setTimeout(() => { _hlTimer = null; runHighlight(); }, 180);
}
function scheduleAC() {
  if (_acTimer) clearTimeout(_acTimer);
  _acTimer = setTimeout(() => { _acTimer = null; updateAC(); }, 60);
}
function scheduleLineNums() {
  if (_lnTimer) clearTimeout(_lnTimer);
  _lnTimer = setTimeout(() => { _lnTimer = null; updateLineNums(); }, 120);
}

// 解析错误/警告: {行号 → 文本}, 由 validateScript() 维护
let _errLines = new Map();
let _warnLines = new Map();

function _invalidateHighlight() {
  _hlCache = { text: null, mode: '', start: 0, end: 0 };
  _hlLinesText = null;
  _hlLines = [];
}

function _getHighlightLines(val) {
  if (val !== _hlLinesText) {
    _hlLinesText = val;
    _hlLines = val.split('\n');
  }
  return _hlLines;
}

function _highlightLine(raw, lineNo) {
  let lineHtml = hlLine(raw);
  if (_errLines.has(lineNo)) {
    const msg = _errLines.get(lineNo).replace(/"/g, '&quot;');
    return `<span class="hl-bad" title="✗ ${msg}">${lineHtml}</span>`;
  }
  if (_warnLines.has(lineNo)) {
    // 字符级: 每个全角字符单独 hl-warn-char (描述括号 hl-desc 跨度内的全角不标 — 那里允许中文)
    lineHtml = markFullwidthChars(lineHtml);
  }
  return lineHtml;
}

function _syncHighlightScroll(ed) {
  const hl = document.getElementById('hl');
  const ms = document.getElementById('hlMeasure');
  if (hl) { hl.scrollTop = ed.scrollTop; hl.scrollLeft = ed.scrollLeft; }
  if (ms) { ms.scrollTop = ed.scrollTop; ms.scrollLeft = ed.scrollLeft; }
}

function _textOffsetIn(root, node, offset) {
  if (!root || !node || !root.contains(node)) return null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let pos = 0, n;
  while ((n = walker.nextNode())) {
    if (n === node) return pos + offset;
    pos += n.nodeValue.length;
  }
  return null;
}

function _caretOffsetFromPoint(ed, x, y) {
  const hl = document.getElementById('hl');
  const ms = document.getElementById('hlMeasure');
  if (!ms) return null;
  const origEd = ed.style.pointerEvents;
  const origHl = hl ? hl.style.pointerEvents : '';
  const origMs = ms.style.pointerEvents;
  ed.style.pointerEvents = 'none';
  if (hl) hl.style.pointerEvents = 'none';
  ms.style.pointerEvents = 'auto';
  let range = null;
  try {
    if (document.caretRangeFromPoint) {
      range = document.caretRangeFromPoint(x, y);
      if (range) {
        const off = _textOffsetIn(ms, range.startContainer, range.startOffset);
        if (off !== null) return off;
      }
    }
    if (document.caretPositionFromPoint) {
      const pos = document.caretPositionFromPoint(x, y);
      if (pos) {
        const off = _textOffsetIn(ms, pos.offsetNode, pos.offset);
        if (off !== null) return off;
      }
    }
  } finally {
    ed.style.pointerEvents = origEd;
    if (hl) hl.style.pointerEvents = origHl;
    ms.style.pointerEvents = origMs;
  }
  return null;
}

function _lineIndexAtOffset(lines, offset) {
  if (offset === null || offset === undefined || Number.isNaN(offset)) return null;
  let pos = 0;
  for (let i = 0; i < lines.length; i++) {
    const next = pos + lines[i].length;
    if (offset <= next) return i;
    pos = next + 1;  // \n
  }
  return Math.max(0, lines.length - 1);
}

function _estimatedVisibleLineWindow(ed, totalLines) {
  const cs = window.getComputedStyle(ed);
  const fontSize = parseFloat(cs.fontSize) || 12;
  const lineHeight = parseFloat(cs.lineHeight) || fontSize * 1.5;
  const first = Math.max(0, Math.floor(ed.scrollTop / lineHeight));
  const visible = Math.ceil(ed.clientHeight / lineHeight) + 1;
  const start = Math.max(0, first - HIGHLIGHT_WINDOW_BUFFER);
  const end = Math.min(totalLines, first + visible + HIGHLIGHT_WINDOW_BUFFER);
  return { first, last: first + visible, start, end };
}

function _visibleLineWindow(ed, lines) {
  const ms = document.getElementById('hlMeasure');
  if (ms && ms.textContent !== ed.value) ms.textContent = ed.value || '';
  _syncHighlightScroll(ed);

  const rect = ed.getBoundingClientRect();
  const x = Math.min(rect.right - 12, rect.left + 24);
  const topY = Math.min(rect.bottom - 8, rect.top + 12);
  const botY = Math.max(rect.top + 8, rect.bottom - 12);
  const topOffset = _caretOffsetFromPoint(ed, x, topY);
  const botOffset = _caretOffsetFromPoint(ed, x, botY);
  const firstLine = _lineIndexAtOffset(lines, topOffset);
  const lastLine = _lineIndexAtOffset(lines, botOffset);
  if (firstLine === null || lastLine === null) {
    return _estimatedVisibleLineWindow(ed, lines.length);
  }
  const first = Math.max(0, Math.min(firstLine, lastLine));
  const last = Math.min(lines.length, Math.max(firstLine, lastLine) + 1);
  const start = Math.max(0, first - HIGHLIGHT_WINDOW_BUFFER);
  const end = Math.min(lines.length, last + HIGHLIGHT_WINDOW_BUFFER);
  return { first, last, start, end };
}

function _renderHighlightedWindow(lines, start, end) {
  const prefix = start > 0 ? escHtml2(lines.slice(0, start).join('\n')) + '\n' : '';
  const body = lines.slice(start, end)
    .map((raw, idx) => _highlightLine(raw, start + idx + 1))
    .join('\n');
  const suffix = end < lines.length ? '\n' + escHtml2(lines.slice(end).join('\n')) : '';
  return prefix + body + suffix;
}

function runHighlight() {
  const ed = document.getElementById('editor');
  const hl = document.getElementById('hl');
  if (!ed || !hl) return;
  const val = ed.value || '';
  if (val.length <= HIGHLIGHT_FULL_LIMIT && val === _hlCache.text && _hlCache.mode === 'full') {
    // 文本没变, 只同步滚动
    _syncHighlightScroll(ed);
    return;
  }
  const lines = _getHighlightLines(val);
  if (val.length <= HIGHLIGHT_FULL_LIMIT) {
    hl.innerHTML = lines.map((raw, i) => _highlightLine(raw, i + 1)).join('\n');
    _hlCache = { text: val, mode: 'full', start: 0, end: lines.length };
    const ms = document.getElementById('hlMeasure');
    if (ms) ms.textContent = '';
    _syncHighlightScroll(ed);
    return;
  }

  // 大脚本只 token 化当前视窗附近的行。前后未进入窗口的文本保留为纯文本,
  // 用来维持 textarea 与高亮层的换行/滚动布局一致。
  const win = _visibleLineWindow(ed, lines);
  if (val === _hlCache.text && _hlCache.mode === 'window' &&
      win.first >= _hlCache.start + HIGHLIGHT_WINDOW_GUARD &&
      win.last <= _hlCache.end - HIGHLIGHT_WINDOW_GUARD) {
    _syncHighlightScroll(ed);
    return;
  }
  hl.innerHTML = _renderHighlightedWindow(lines, win.start, win.end);
  _hlCache = { text: val, mode: 'window', start: win.start, end: win.end };
  _syncHighlightScroll(ed);
}

// 把行 HTML 里的全角字符单独标 (避开 hl-desc 描述跨度 — 描述里允许中文)
// 输入是 hlLine 已染色的 HTML, 全角字符要么在 hl-desc 里(跳), 要么在裸文本里(标)
const FULLWIDTH_NAME = {
  '（': '左括号 (=半角 \"(\")',
  '）': '右括号 (=半角 \")\")',
  '，': '逗号 (=半角 \",\")',
  '；': '分号 (=半角 \";\")',
  '：': '冒号 (=半角 \":\")',
  '。': '句号 (=半角 \".\")',
  '？': '问号 (=半角 \"?\")',
  '！': '叹号 (=半角 \"!\")',
};
function markFullwidthChars(html) {
  // 用 token re 一次扫: 整段 hl-desc span 或 单个全角字符
  const re = /<span class="hl-desc">[\s\S]*?<\/span>|[（），；：。？！]/g;
  return html.replace(re, m => {
    if (m.startsWith('<')) return m;        // 保留描述跨度不动
    const name = FULLWIDTH_NAME[m] || m;
    return `<span class="hl-warn-char" title="⚠ 全角 ${name}">${m}</span>`;
  });
}

// ===== 组态错误标注 (每行单独解析, 错的行底色 + 鼠标悬停看错因) =====
async function validateScript() {
  const c = document.getElementById('editor').value || '';
  try {
    const r = await fetch('/api/script/validate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({content: c})
    });
    const d = await r.json();
    const em = new Map(); for (const e of (d.errors   || [])) em.set(e.line, e.msg);
    const wm = new Map(); for (const w of (d.warnings || [])) wm.set(w.line, w.msg);
    // 没有变化就别重渲, 省 CPU
    let same = em.size === _errLines.size && wm.size === _warnLines.size;
    if (same) for (const [k, v] of em) if (_errLines.get(k) !== v) { same = false; break; }
    if (same) for (const [k, v] of wm) if (_warnLines.get(k) !== v) { same = false; break; }
    if (!same) {
      _errLines = em;
      _warnLines = wm;
      _invalidateHighlight();   // 强制下一次 runHighlight 重渲
      runHighlight();
    }
    // 错误 + 警告 badge (不打扰: 都 0 就清掉)
    const badge = document.getElementById('errBadge');
    if (badge) {
      const parts = [];
      if (em.size > 0) parts.push(`<span style="background:#c33;color:#fff;padding:1px 8px;border-radius:3px;font-weight:bold;cursor:pointer" onclick="gotoFirstErr()" title="点击跳到第一处">✗ ${em.size} 错(行 ${[...em.keys()].slice(0,5).join(',')}${em.size>5?'...':''})</span>`);
      if (wm.size > 0) parts.push(`<span style="background:#c90;color:#fff;padding:1px 8px;border-radius:3px;font-weight:bold;cursor:pointer" onclick="gotoFirstWarn()" title="点击跳到第一处 (全角字符等)">⚠ ${wm.size} 警告(行 ${[...wm.keys()].slice(0,5).join(',')}${wm.size>5?'...':''})</span>`);
      if (parts.length) {
        badge.innerHTML = parts.join(' ');
        badge.style.display = '';
        badge.style.background = 'transparent';
        badge.style.padding = '0';
      } else {
        badge.style.display = 'none';
      }
    }
  } catch(e) { /* 网络错忽略 */ }
}

let _valTimer = null;
function scheduleValidate() {
  if (_valTimer) clearTimeout(_valTimer);
  _valTimer = setTimeout(() => { _valTimer = null; validateScript(); }, 600);
}

// 编辑时不再后台校验, 用户改完保存才校验 (类似编译)
// 改了之后徽章先变灰说"未校验", 提醒用户下一步是保存
function markValidateStale() {
  const badge = document.getElementById('errBadge');
  if (!badge) return;
  badge.innerHTML = '<span style="background:#888;color:#fff;padding:1px 8px;border-radius:3px;font-weight:normal;" title="点击 [💾 保存] 或 [▶ 运行] 后校验">⏸ 未校验 (改后请保存)</span>';
  badge.style.display = '';
  badge.style.background = 'transparent';
  badge.style.padding = '0';
}

// ===== 行号 + 光标位置 =====
// 高频: 滚动时只同步行号 scrollTop(不重 split, 不重渲染)
function syncLineNumsScroll() {
  const ed = document.getElementById('editor');
  const ln = document.getElementById('lineNums');
  if (ed && ln) ln.scrollTop = ed.scrollTop;
}
// 低频: 行号文本 + 光标位置(只在 input/click/键盘变更光标时调)
function updateLineNums() {
  const ed = document.getElementById('editor');
  const ln = document.getElementById('lineNums');
  // 行数:用换行符计数,不 split(更快)
  const v = ed.value || '';
  let lines = 1;
  for (let i = 0; i < v.length; i++) if (v.charCodeAt(i) === 10) lines++;
  if (ln.dataset.lines !== String(lines)) {
    const arr = new Array(lines);
    for (let i = 0; i < lines; i++) arr[i] = (i + 1);
    ln.textContent = arr.join('\n');
    ln.dataset.lines = String(lines);
    ln.style.minWidth = lines >= 1000 ? '48px' : (lines >= 100 ? '40px' : '32px');
  }
  ln.scrollTop = ed.scrollTop;
  updateCursorPos();
}

function updateCursorPos() {
  const ed = document.getElementById('editor');
  const cp = document.getElementById('cursorpos');
  if (!ed || !cp) return;
  const pos = ed.selectionStart;
  const before = ed.value.slice(0, pos);
  const lineNo = before.split('\n').length;
  const colNo = pos - (before.lastIndexOf('\n') + 1) + 1;
  const total = (ed.value || '').split('\n').length;
  cp.textContent = `行 ${lineNo} 列 ${colNo} · 共 ${total} 行`;
}

// 跳到指定行(N 从 1 起)
function jumpToLine(n) {
  const ed = document.getElementById('editor');
  const lines = ed.value.split('\n');
  if (n < 1) n = 1;
  if (n > lines.length) n = lines.length;
  let pos = 0;
  for (let i = 0; i < n - 1; i++) pos += lines[i].length + 1;
  ed.focus();
  ed.setSelectionRange(pos, pos + (lines[n-1] || '').length);
  const lh = parseFloat(getComputedStyle(ed).lineHeight) || 18;
  ed.scrollTop = Math.max(0, (n - 1) * lh - ed.clientHeight / 3);
  updateLineNums();
}

// Ctrl+/ 注释切换 — 选区/当前行批量加 / 去 '# '
function toggleComment() {
  const ed = document.getElementById('editor');
  const s = ed.selectionStart, e = ed.selectionEnd;
  const before = ed.value.slice(0, s);
  const after = ed.value.slice(e);
  const lineStart = before.lastIndexOf('\n') + 1;
  let endNl = after.indexOf('\n');
  if (endNl < 0) endNl = after.length;
  const lineEnd = e + endNl;
  const block = ed.value.slice(lineStart, lineEnd);
  const lines = block.split('\n');
  const nonEmpty = lines.filter(l => l.trim());
  const allCommented = nonEmpty.length > 0 && nonEmpty.every(l => /^\s*#/.test(l));
  const newLines = allCommented
    ? lines.map(l => l.replace(/^(\s*)#\s?/, '$1'))
    : lines.map(l => l.trim() ? '# ' + l : l);
  const newBlock = newLines.join('\n');
  ed.value = ed.value.slice(0, lineStart) + newBlock + ed.value.slice(lineEnd);
  ed.setSelectionRange(lineStart, lineStart + newBlock.length);
  updateLineNums();
  scheduleHighlight();
}

// Tab / Shift+Tab 选区整体缩进
function indentSel(dedent) {
  const ed = document.getElementById('editor');
  const s = ed.selectionStart, e = ed.selectionEnd;
  const before = ed.value.slice(0, s);
  const after = ed.value.slice(e);
  const lineStart = before.lastIndexOf('\n') + 1;
  let endNl = after.indexOf('\n');
  if (endNl < 0) endNl = after.length;
  const lineEnd = e + endNl;
  const block = ed.value.slice(lineStart, lineEnd);
  const lines = block.split('\n');
  const newLines = dedent
    ? lines.map(l => l.replace(/^( {1,2}|\t)/, ''))
    : lines.map(l => '  ' + l);
  const newBlock = newLines.join('\n');
  ed.value = ed.value.slice(0, lineStart) + newBlock + ed.value.slice(lineEnd);
  ed.setSelectionRange(lineStart, lineStart + newBlock.length);
  updateLineNums();
  scheduleHighlight();
}

function gotoLine() {
  const ed = document.getElementById('editor');
  const total = (ed.value || '').split('\n').length;
  const ans = prompt(`跳到第几行?(1 ~ ${total})`, '');
  if (!ans) return;
  const n = parseInt(ans, 10);
  if (!n || n < 1 || n > total) { alert('行号非法'); return; }
  // 计算目标行起始字符位置
  const lines = ed.value.split('\n');
  let pos = 0;
  for (let i = 0; i < n - 1; i++) pos += lines[i].length + 1;
  ed.focus();
  ed.setSelectionRange(pos, pos + (lines[n-1] || '').length);
  // 滚动到可见
  const lineHeight = parseFloat(getComputedStyle(ed).lineHeight) || 18;
  ed.scrollTop = Math.max(0, (n - 1) * lineHeight - ed.clientHeight / 3);
  updateLineNums();
}

// 全局: {OPC 完整节点 → 信号名}, 实时值显示用
//   tagDescMap     — 脚本里 DPU3013.AI(信号名) 自定义描述 (优先)
//   symbolsDescMap — 从点表 (CSV) 加载的标准描述 (兜底)
let tagDescMap = {};
let symbolsDescMap = {};

function rebuildSymbolsDescMap() {
  symbolsDescMap = {};
  for (const s of symbols) {
    if (!s.desc) continue;
    // 把 label (DPU3013.AI010502 或 DPU3013.SH0500.PRO21120.IN) 转完整节点
    const label = s.label;
    let full;
    if (label.startsWith('$')) {
      full = label;
    } else if (label.includes('.SH') || label.split('.').length > 2) {
      full = `ns=0;s=${label}`;
    } else {
      const [dpu, point] = label.split('.', 2);
      full = `ns=0;s=${dpu}.HW.${point}.PV`;
    }
    symbolsDescMap[full] = s.desc;
  }
}

function rebuildDescMap() {
  const content = document.getElementById('editor').value || '';
  tagDescMap = {};
  // HW 单段: DPU3013.AI010502(信号名)
  let m;
  const reHw = /\b(DPU\d{4})\.([A-Z]+\d+)\s*\(([^)]+)\)/g;
  while ((m = reHw.exec(content)) !== null) {
    tagDescMap[`ns=0;s=${m[1]}.HW.${m[2]}.PV`] = m[3].trim();
  }
  // SH 多段: DPU3013.SH0500.PRO21120.IN(信号名)
  const reSh = /\b(DPU\d{4}\.SH\d+\.[A-Z]+\d+\.[A-Z]+)\s*\(([^)]+)\)/g;
  while ((m = reSh.exec(content)) !== null) {
    tagDescMap[`ns=0;s=${m[1]}`] = m[2].trim();
  }
  // 中间变量: $tmp_flow(描述)
  const reVar = /(\$[A-Za-z_]\w*)\s*\(([^)]+)\)/g;
  while ((m = reVar.exec(content)) !== null) {
    tagDescMap[m[1]] = m[2].trim();
  }
}

async function loadScript() {
  // 如果 editor 有内容,先 confirm + 备份(防误操作冲掉)
  const cur = document.getElementById('editor').value;
  // 首次启动时不弹 (editor 默认 placeholder, value 是空)
  if (cur.trim()) {
    if (!confirm('从盘重新加载 script.txt 会覆盖当前 editor 内容。\n点确定将先备份当前 editor;取消放弃。')) return;
    await fetch('/api/script/backup', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({content: cur, reason: 'before-reload'})});
  }
  const r = await fetch('/api/script');
  const d = await r.json();
  document.getElementById('editor').value = d.content || '';
  setStatus(d.exists ? `已加载 (${d.size} 字节)` : `脚本文件不存在,可新建或点【自动生成样本】`, 'ok');
  rebuildDescMap(); scheduleHighlight(); updateLineNums();
}

async function saveScript() {
  const c = document.getElementById('editor').value;
  const r = await fetch('/api/script', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({content: c})});
  const d = await r.json();
  // 在线下装就让用户看到 ♻ 标记 (区别于普通保存)
  const icon = d.ok ? (d.hot_swapped ? '♻' : '✓') : '✗';
  setStatus(d.ok ? `${icon} ${d.msg}` : `✗ ${d.error}`, d.ok ? 'ok' : 'err');
  if (d.ok) {
    rebuildDescMap();
    validateScript();   // 保存成功 → 触发一次校验
    // A: 镜像面板正打开 → 刷新内存 vs 磁盘对照 (后端已自动 prune 过期 state)
    const sm = document.getElementById('snapmodal');
    if (sm && sm.style.display && sm.style.display !== 'none') {
      refreshSnapInfo();
    }
    return;
  }
  // 解析错误 → 自动跳到错误行
  const m = (d.error || '').match(/第\s*(\d+)\s*行/);
  if (m) jumpToLine(parseInt(m[1], 10));
}

async function runIt() {
  const c = document.getElementById('editor').value;
  // 先保存
  const sr = await fetch('/api/script', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({content: c})});
  const sd = await sr.json();
  if (!sd.ok) { setStatus(`✗ 保存失败: ${sd.error}`, 'err'); return; }
  validateScript();   // 保存通过 → 触发一次完整校验 (徽章从 "未校验" 翻成 "✓N 错 / ⚠N 警告" 真实结果)
  // 启动
  const r = await fetch('/api/script/run', {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({dt: 1.0})});
  const d = await r.json();
  setStatus(d.ok ? `▶ ${d.msg}` : `✗ ${d.msg || d.error}`, d.ok ? 'run' : 'err');
}

async function stopIt() {
  const r = await fetch('/api/script/stop', {method: 'POST'});
  const d = await r.json();
  setStatus(d.ok ? `■ ${d.msg}` : d.msg, d.ok ? 'ok' : '');
  // 立刻拉一次状态, 不等 1 秒轮询 — 否则切端点又被拦 "请先停止"
  pollStatus();
}

// ===== 帮助文档 =====
const HELP_HTML = `
<h2>1. DSL 基础</h2>
<p>每行一个赋值,格式 <code>左边 = 右边</code>。<code>#</code> 开头是注释。右边支持<b>完整中缀表达式 + 函数嵌套</b>。</p>
<pre># 注释行
DPU3013.AI010502 = DPU3013.AQ010101          # 直通
DPU3013.AI010502(指令) = DPU3013.AQ010101(反馈)   # 括号内是信号名(可读性, 解析忽略)
DPU3013.AI010502 = 50.0                       # 写常数
DPU3013.AI010604 = (DPU3013.SH0500.PRO27137.IN / 250) ^ 2   # 中缀表达式
$tmp = LIMIT(DPU3001.AI010101 + DPU3002.AI010101, 0, 100)    # 嵌套调用
DPU3013.AI010502 = $tmp * 0.5                  # 中间变量参与计算</pre>

<h3>1.0 运算符</h3>
<p>优先级(高 → 低):</p>
<table>
  <tr><th>运算符</th><th>优先级</th><th>结合</th><th>等价函数</th></tr>
  <tr><td><code>( )</code></td><td>最高</td><td>—</td><td>分组</td></tr>
  <tr><td><code>-x</code> (一元)</td><td>1</td><td>右</td><td>取负</td></tr>
  <tr><td><code>^</code> 或 <code>**</code></td><td>2</td><td>右</td><td>POW(x, n)</td></tr>
  <tr><td><code>*</code> <code>/</code></td><td>3</td><td>左</td><td>MUL / DIV</td></tr>
  <tr><td><code>+</code> <code>-</code></td><td>4</td><td>左</td><td>ADD / SUB</td></tr>
</table>
<p>逻辑运算继续用 <code>AND/OR/NOT</code> 函数(没引入 <code>&&</code> / <code>||</code>)。</p>
<p>短码 <code>DPU3013.AI010502</code> 自动展开为 <code>ns=0;s=DPU3013.HW.AI010502.PV</code>。左边是 <code>AI/DI</code> 时直接写 <code>PV</code>。</p>

<h3>1.05 多目标赋值(批量同值)</h3>
<p>左边用 <b>逗号</b> 分隔多个目标,共享同一个右边表达式:</p>
<pre># 30 个 DI 一次置 0
DPU3044.DI010207, DPU3044.DI020206, DPU3044.DI010210 = 0

# 共享一个 RS 锁存 (state 也共享)
DPU3001.DI020401, DPU3002.DI020501 = RS(DPU3013.DQ010201, DPU3013.DQ010202)

# 描述括号里的逗号不影响切分
DPU3013.AI010604(主给水流量1), DPU3013.AI020404(主给水流量2) = 50</pre>

<h3>1.1 中间变量 (<code>$xxx</code>)</h3>
<p>用 <code>$</code> 前缀声明,任意命名 (字母/下划线开头)。<b>不写 OPC, 不读 OPC</b>, 只在仿真内存里传递,免去把无意义的中间结果通过 OPC 转一手:</p>
<pre># 给水流量缩放并限幅, 再分发给多个反馈
$fw_kgps = MUL(DPU3013.AQ_total_tph, 0.2778)
$fw_safe = LIMIT($fw_kgps, 0, 1500)
DPU3001.AI010101 = $fw_safe
DPU3002.AI010101 = $fw_safe
DPU3003.AI010101 = $fw_safe</pre>
<p>类型不强制:<code>real / bool</code> 都行,根据右边函数返回类型自动适配。
<b>使用顺序</b>:先 <code>$x = ...</code>(赋值)后引用;同周期内顺序计算。
如果"用了之后再赋值"会有一拍延迟(用上一周期的值),工程上一般可接受。</p>

<p><b>信号名注释</b>:跟 OPC 节点一样,中间变量也支持 <code>$xxx(描述)</code> 写法 — 括号里随便写中文,解析器自动忽略,纯可读性:</p>
<pre># 带名字, 维护时一眼看明白每个变量代表什么物理量
$Vh_A(A磨进口热风调门指令) = DPU3002.AQ010402(A磨进口热风电动调节风门指令)
$Vc_A(A磨进口冷风调门指令) = DPU3002.AQ010403(A磨进口冷风电动调节风门指令)
$M_A(A给煤机给煤指令)      = DPU3002.AQ010401(A给煤机给煤指令)

# LHS / RHS 都可以带, 也可以只 LHS 带 RHS 不带
$Vsum_A(总有效风量) = $Vh_A(热风) + $Vc_A(冷风) * 0.5

# 描述里的逗号不会被当多目标切分
$Tmix(混合温度, 加权平均) = ADD(MUL($Vh_A, 200), MUL($Vc_A, 25)) / ($Vh_A + $Vc_A)</pre>

<h2>2. 函数库</h2>
<p>右边支持函数调用、嵌套调用和中缀表达式。函数参数较长时可以换行书写,解析器会在括号闭合后按一条语句处理。</p>
<pre>$flow = CHAR($x,
  0,0,
  50,120,
  100,260
)</pre>

<h3>锁存/逻辑</h3>
<table>
  <tr><th>函数</th><th>含义</th><th>示例</th></tr>
  <tr><td class="fn">RS(S, R)</td>
      <td>SR 锁存:S=1→Q=1,R=1→Q=0,都=0→保持。开反馈用。</td>
      <td class="ex">DI020401 = RS(DQ_开命令, DQ_关命令)</td></tr>
  <tr><td class="fn">RS_NOT(S, R)</td>
      <td>等价于 NOT(RS(S, R))。关反馈用。</td>
      <td class="ex">DI020402 = RS_NOT(DQ_开命令, DQ_关命令)</td></tr>
  <tr><td class="fn">NOT(x)</td>
      <td>取反。x 真则假, x 假则真。</td>
      <td class="ex">DI_关位 = NOT(DI_开位)</td></tr>
  <tr><td class="fn">AND(a, b)</td><td>逻辑与</td><td class="ex">允许 = AND(条件1, 条件2)</td></tr>
  <tr><td class="fn">OR(a, b)</td><td>逻辑或</td><td class="ex">报警 = OR(高报, 低报)</td></tr>
</table>

<h3>算术</h3>
<table>
  <tr><th>函数</th><th>含义</th><th>示例</th></tr>
  <tr><td class="fn">ADD(a, b)</td><td>a + b</td><td class="ex">AI_总流量 = ADD(AI_A流量, AI_B流量)</td></tr>
  <tr><td class="fn">SUB(a, b)</td><td>a − b</td><td class="ex">偏差 = SUB(测量值, 设定值)</td></tr>
  <tr><td class="fn">MUL(a, b)</td><td>a × b (常用于单位换算)</td><td class="ex">AI_kg/s = MUL(AI_t/h, 0.2778)</td></tr>
  <tr><td class="fn">DIV(a, b)</td><td>a ÷ b (b=0 时返 0)</td><td class="ex">AI_压差_MPa = DIV(AI_压差_kPa, 1000)</td></tr>
  <tr><td class="fn">POW(x, n)</td><td>x 的 n 次方</td><td class="ex">$sq = POW($flow_norm, 2)</td></tr>
  <tr><td class="fn">SQRT(x)</td><td>开平方 (x &lt; 0 返 0)</td><td class="ex">AI_v = SQRT(AI_压差)</td></tr>
  <tr><td class="fn">ABS(x)</td><td>绝对值</td><td class="ex">$dev = ABS(SUB(AI_测量, 设定))</td></tr>
  <tr><td class="fn">MAX(a, b) / MIN(a, b)</td><td>取大 / 取小</td><td class="ex">AI_最高温 = MAX(AI_T1, AI_T2)</td></tr>
  <tr><td class="fn">LIMIT(x, lo, hi)</td><td>限幅: max(lo, min(hi, x))</td><td class="ex">AI_反馈 = LIMIT(AQ_指令, 0, 100)</td></tr>
</table>

<h3>选择 / 仿真</h3>
<table>
  <tr><th>函数</th><th>含义</th><th>示例</th></tr>
  <tr><td class="fn">SEL(cond, a, b)</td>
      <td>cond 真返 a, 否则返 b (相当于 if-then-else)</td>
      <td class="ex">AI_选用 = SEL(DI_用A, AI_A测量, AI_B测量)</td></tr>
  <tr><td class="fn">LAG(x, T)</td>
      <td>一阶滞后: y[k] = y[k-1] + dt/T·(x − y[k-1])。<br>
          T = 时间常数(秒)。模拟阀门/汽机响应延迟。</td>
      <td class="ex">AI_流量反馈 = LAG(AQ_阀位指令, 3.0)</td></tr>
  <tr><td class="fn">CHAR(x, x0,y0, x1,y1, ...)</td>
      <td>折线特性曲线(变长)。<br>
          按 (x,y) 点对定义,段内线性插值,端点外取最近值。<br>
          至少 2 个点(5 参数),参数总数必须是奇数。</td>
      <td class="ex">$flow = CHAR(AI_x, 0,0, 25,5, 50,50, 75,80, 100,100)</td></tr>
</table>

<h3>协调模型 — USC-OTBT 660MW / 1000MW</h3>
<p>基于论文 Fan/Su/Wang/Lee 2021 (Energy 226:120425) 的 CCS 动态模型。
   <b>实例化 → 读管脚</b>:工厂函数 <code>CCS_660(...)</code>、<code>CCS_660_BYPASS(...)</code> 或 <code>CCS_1000(...)</code> 返回一个模型实例,绑到 <code>$实例名</code>;
   后续用 <code>$实例名.PST/.HM/.NE</code> 读 3 个输出管脚。参数文件:
   <code>config/ccs_models/usc-otbt-660mw.yaml</code> / <code>config/ccs_models/usc-otbt-1000mw.yaml</code>。</p>
<table>
  <tr><th>语法</th><th>含义</th></tr>
  <tr><td class="fn">$inst = CCS_660(uB, Dfw, ut)</td>
      <td>实例化 YQ3 660MW 静态曲线校准 preset, 绑到 <code>$inst</code>。
          <code>uB</code>=煤量指令(kg/s), <code>Dfw</code>=给水流量(kg/s), <code>ut</code>=调门开度(0~1)。
          每周期推进一步, 同一周期内被多次赋值不会重复积分。</td></tr>
  <tr><td class="fn">$inst = CCS_660_BYPASS(uB, Dfw, ut, grid, Dbp)</td>
      <td>YQ3 660MW 兼容高旁/并网模型。
          <code>grid</code>=并网信号(0/1),<code>Dbp</code>=高旁蒸汽流量(kg/s, 在 DSL 外部计算)。
          汽压/焓动态使用汽机流量+高旁流量; 负荷动态只使用汽机流量;<code>grid=0</code> 时 <code>NE</code> 输出为 0。</td></tr>
  <tr><td class="fn">$inst = CCS_1000(uB, Dfw, ut)</td>
      <td>实例化论文 1000MW 模型, 其他用法同上。</td></tr>
  <tr><td class="fn">$inst.PST</td><td>主汽压力 (MPa)</td></tr>
  <tr><td class="fn">$inst.HM</td><td>分离器焓 (kJ/kg)</td></tr>
  <tr><td class="fn">$inst.NE</td><td>机组负荷 (MW)</td></tr>
</table>
<p>调用示例:</p>
<pre># 1. 实例化 (1 次)
$YQ3(协调模型) = CCS_660(DPU3013.AQ_UB, DPU3013.AQ_DFW, DPU3013.AQ_UT)
# 2. 读管脚 (任意次, 自由组合)
DPU3013.AI_PST(主汽压力)  = $YQ3.PST
DPU3013.AI_HM (分离器焓)  = $YQ3.HM
DPU3013.AI_NE (机组负荷)  = $YQ3.NE

# 兼容高旁/并网: 高旁流量 Dbp 在脚本里自行计算
$YQ3_BP = CCS_660_BYPASS($Model_uB/3.6, $Model_DFW/3.6, $Model_ut/100, $GridOn, $Dbp)</pre>
<p><b>状态管理</b>:模型内部 4 个状态量(rB/pm/hm/Ne)+ 煤粉 τ=20s 延迟队列。
   点【🗑 重置初值】或【🔥 清空状态】会按对应 yaml seed 重置;启动后约 10 分钟收敛到当前输入对应的稳态。
   <b>论文模型</b>静态参数 R²: k1=0.71、λ=0.88(残差较大),稳态 Ne 误差最大 6.6%(论文 Table 7)— 这是论文模型本身的精度,非实现 bug。</p>

<h3>水蒸气热力性质 — STEAM_T</h3>
<p>给焓 + 压力,计算水蒸气温度。后端走 IAPWS-IF97 工业标准,自动识别亚饱和水 / 过热蒸汽 / 超临界区。</p>
<table>
  <tr><th>函数</th><th>含义</th><th>入参 / 输出</th></tr>
  <tr><td class="fn">STEAM_T(h, p)</td>
      <td>水蒸气温度 (°C)</td>
      <td><code>h</code>: 比焓 (kJ/kg, 范围 10~4500)<br>
          <code>p</code>: 压力 (MPa, 范围 0.001~100)<br>
          越界返 SkipCycle (诊断面板可查)</td></tr>
</table>
<p>调用示例:</p>
<pre># 主蒸汽温度: 论文 THA 工况 (15.589 MPa, 3578 kJ/kg) → 600°C
DPU3013.AI_Tst(主汽温度) = STEAM_T(DPU3013.AQ_HST, DPU3013.AQ_PST)
# 给水温度: 跟焓压一起算 (跟 CCS 模型 hfw 配套)
DPU3013.AI_Tfw(给水温度) = STEAM_T(DPU3013.AQ_HFW, DPU3013.AQ_PECO)
# 跟协调模型搭: 用 $YQ3.HM 当焓输入算分离器温度
$T_sep(分离器温度) = STEAM_T($YQ3.HM, $YQ3.PST)
DPU3013.AI_TM = $T_sep</pre>

<h3>设备模板 — DEFINE / USE / INCLUDE</h3>
<p>多台同类设备 (A~F 磨、A/B 侧风机) 的模型写一次, 每台 USE 一行展开; 展开是纯文本替换, 运行时与手写完全一样。
模板体只引用 <code>$</code> 变量, 点号在接口层绑定。报错行号指回本编辑器里的行 (附展开出处)。</p>
<table>
  <tr><th>写法</th><th>含义</th></tr>
  <tr><td class="fn">INCLUDE coal_mill.dsl</td><td>引入模板库: 先找本工程目录, 再找平台库 config/dsl_lib/ (同一文件只引一次)</td></tr>
  <tr><td class="fn">DEFINE 名(形参, ...)<br>... <br>END</td><td>定义模板, 体内用 <code>{形参}</code> 占位; 可先用后定义, 模板内可再 USE</td></tr>
  <tr><td class="fn">USE 名(实参, ...)</td><td>在此处展开一份 (实参只允许字母/数字/下划线/点/负号)</td></tr>
</table>
<pre># 平台库 config/dsl_lib/coal_mill.dsl 里的 COAL_MILL(X, RUN) 需要接口变量:
#   $Feeder_{X}_StartCmd/StopCmd  $Mill_{X}_StartCmd/StopCmd  $Mill_{X}_HotCmd/ColdCmd/CoalCmd
INCLUDE coal_mill.dsl
$Mill_A_StartCmd = DPU3002.DQ060613(A磨煤机启指令)     # 接口层: 绑定点号
...
USE COAL_MILL(A, Mill)                                # 模型层: 一行展开整台磨
DPU3002.DI060301(A磨煤机启状态) = $Mill_A_Run          # 反馈写出</pre>
<p>查看展开结果: <code>py -3.12 -m src.cli expand -n</code>。编辑器会把"引用了后面才定义的 $var"的行标黄 (该行读到的是上一周期值)。</p>

<h2>3. 快捷键</h2>
<table>
  <tr><th>键</th><th>动作</th></tr>
  <tr><td><span class="kbd">@关键字</span></td><td>触发自动补全(支持中英文模糊)</td></tr>
  <tr><td><span class="kbd">↑</span><span class="kbd">↓</span></td><td>补全列表上下移,跨页自动翻</td></tr>
  <tr><td><span class="kbd">PgUp</span><span class="kbd">PgDn</span></td><td>补全列表整页跳</td></tr>
  <tr><td><span class="kbd">Tab</span> / <span class="kbd">Enter</span></td><td>插入选中项,补全关闭</td></tr>
  <tr><td><b><span class="kbd">Ctrl</span>+<span class="kbd">Enter</span> / <span class="kbd">Shift</span>+<span class="kbd">Enter</span> / <span class="kbd">Shift</span>+<span class="kbd">Tab</span></b></td>
      <td><b>连选模式</b>:插入后自动加 <code>, @&lt;上次关键字&gt;</code>,补全留着继续搜(常见场景:挑几个同类点)。
      <br>需要换关键字时,直接用退格删掉后缀再敲新词;<code>@</code> 不删的话 popup 会一直留着。
      <br><b>注</b>:<code>Ctrl+Tab</code> 被浏览器拦截切标签页,用上面三种或 <code>Shift+Tab</code>。
      <br>鼠标:<b>Ctrl+左键 / Shift+左键</b> 也是连选。</td></tr>
  <tr><td><span class="kbd">Esc</span></td><td>关闭补全</td></tr>
  <tr><td><span class="kbd">Ctrl</span>+<span class="kbd">G</span></td><td>跳转到指定行</td></tr>
  <tr><td><span class="kbd">Ctrl</span>+<span class="kbd">/</span></td><td>注释/取消注释 当前行或选中块</td></tr>
  <tr><td><span class="kbd">Tab</span></td><td>选中块整体缩进 2 空格(无选区时插 2 空格)</td></tr>
  <tr><td><span class="kbd">Shift</span>+<span class="kbd">Tab</span></td><td>选中块反缩进</td></tr>
  <tr><td><span class="kbd">F1</span></td><td>本帮助</td></tr>
  <tr><td><span class="kbd">Ctrl</span>+<span class="kbd">F</span></td><td>浏览器原生查找(可搜 textarea 内容)</td></tr>
</table>

<h2>4. 语法高亮颜色</h2>
<table>
  <tr><th>颜色</th><th>含义</th><th>示例</th></tr>
  <tr><td><span style="background:#888;color:#fff;padding:0 6px">灰</span></td><td>注释 / 描述括号</td><td><code style="color:#888"># 注释</code></td></tr>
  <tr><td><span style="background:#90c;color:#fff;padding:0 6px">紫</span></td><td>中间变量 $xxx</td><td><code style="color:#90c">$fw_safe</code></td></tr>
  <tr><td><span style="background:#06a;color:#fff;padding:0 6px">蓝</span></td><td>函数名</td><td><code style="color:#06a">RS LAG LIMIT</code></td></tr>
  <tr><td><span style="background:#a50;color:#fff;padding:0 6px">棕</span></td><td>模板关键字</td><td><code style="color:#a50">DEFINE USE END INCLUDE</code></td></tr>
  <tr><td><span style="background:#048;color:#fff;padding:0 6px">深蓝</span></td><td>OPC 短码</td><td><code style="color:#048">DPU3013.AI010502</code></td></tr>
  <tr><td><span style="background:#c60;color:#fff;padding:0 6px">橙</span></td><td>数字常数</td><td><code style="color:#c60">50.0 3 -1.5</code></td></tr>
</table>

<h2>5. 实战示例</h2>

<h3>4.1 电机闭环(开反馈 + 关反馈)</h3>
<pre># A 给煤机: 启/停指令双稳态锁存
DPU3002.DI060301(A给煤机运行) = RS(DPU3002.DQ060202(启A给煤机), DPU3002.DQ060201(停A给煤机))
DPU3002.DI060302(A给煤机跳位) = RS_NOT(DPU3002.DQ060202(启A给煤机), DPU3002.DQ060201(停A给煤机))</pre>

<h3>4.2 阀门动叶 — AI 直通 + 一阶滞后</h3>
<pre># 直通: 指令立即等于反馈 (理想动作)
DPU3016.AI010301(动叶反馈) = DPU3016.AQ090201(动叶指令)
# 一阶滞后: 模拟执行机构 3 秒响应
DPU3016.AI010301(动叶反馈) = LAG(DPU3016.AQ090201(动叶指令), 3.0)</pre>

<h3>4.3 单位换算 / 限幅</h3>
<pre># 给水流量 t/h → kg/s
DPU3013.AI_kgps = MUL(DPU3013.AQ_tph, 0.2778)
# 阀门反馈限在 0~100 %
DPU3016.AI_反馈 = LIMIT(DPU3016.AQ_指令, 0, 100)</pre>

<h3>4.4 联锁逻辑</h3>
<pre># 允许启动 = 油压正常 AND 温度正常
DPU3030.DI_允许 = AND(DPU3030.DI_油压正常, DPU3030.DI_温度正常)
# 任一保护动作即跳闸
DPU3030.DI_跳闸 = OR(DPU3030.DI_轴温保护, DPU3030.DI_振动保护)</pre>

<h3>4.5 选择(冗余测量)</h3>
<pre># 用 A 测量优先, 故障切 B
DPU3013.AI_用 = SEL(DPU3013.DI_A正常, DPU3013.AI_A测量, DPU3013.AI_B测量)</pre>

<h2>6. 脚本备份</h2>
<p>每次会冲掉 editor 的操作都<b>自动备份</b>当前脚本到 <code>工程目录的 script_backups/</code>(保留最近 30 个):</p>
<ul>
<li>【💾 保存】 → <code>_save</code></li>
<li>【📝 生成样本】 → <code>_before-gen</code></li>
<li>【📚 备份历史 → 加载】 → <code>_before-restore</code></li>
</ul>
<p>反悔随时在【📚 备份历史】里找时间戳还原。</p>

<h2>7. 运行前工作流(下载 / 上载 / 预演)</h2>
<p>正常运行 ▶ 前一般要做的 3 步,从左到右就是工具栏顺序:</p>

<table>
  <tr><th>按钮</th><th>方向</th><th>用途</th><th>何时用</th></tr>
  <tr><td><b style="background:#06a;color:#fff;padding:1px 8px">📤 下载</b></td>
      <td>磁盘镜像 → 内存 → (运行后) → 工程</td>
      <td>把保存的算法历史状态还原回来</td>
      <td>本项目 viewer 重启 / NTVDPU 重启后</td></tr>
  <tr><td><b style="background:#a06;color:#fff;padding:1px 8px">📥 上载</b></td>
      <td>工程 → 本项目内存</td>
      <td>读 DCS 当前值, 锚定 LAG/RS state, 第 1 周期写出 = 工程现状 → 无扰起步</td>
      <td>工程状态变了 (VM 镜像还原 / CCMStudio 重下组态 / DCS 端被人改 AI)</td></tr>
  <tr><td><b style="background:#0a8;color:#fff;padding:1px 8px">🔍 预演</b></td>
      <td>(只读+算, 不写)</td>
      <td>干运行一周期, 显示每个 OPC LHS 的 (算出 vs DCS 现状 vs 差值 vs 风险)</td>
      <td>上载后, 运行前, 验证脚本</td></tr>
</table>

<h3>📤 下载(状态镜像管理)</h3>
<p>镜像 = <b>运行时锁存状态</b>(RS 触发器 Q 值 / LAG 累积值 / $var 当前值)。文件 <code>data/state_snapshot.json</code>(VS Code 可直接打开看)。点 📤 下载打开管理面板:</p>
<ul>
<li>【💾 保存镜像】 — 当前内存状态落盘。<b>空内存自动拦截</b>,防误覆盖。前一份留 <code>.bak</code></li>
<li>【📤 下载镜像】 — 磁盘 → 内存。清 last_written → 跑起来后所有 LHS 强制重写一次,等于把保存状态"下载"回工程</li>
<li>【🗑 删除镜像】 — 删磁盘文件</li>
<li>【⏮ 重置初值】 — 清 LAG/$var 内存,RS 保留,镜像保留 → 下周期 LAG 跟踪脚本输入立即稳态(改了脚本系数想立即看新稳态时用)</li>
<li>【🔥 清空状态】 — 核弹级:清 RS/LAG/$var + 删镜像</li>
<li>详情表显示每个 RS/LAG/$var 当前值 + <b>"用在哪几个赋值行"</b></li>
</ul>

<h3>📥 上载(4 步无扰跟踪起步)</h3>
<ol>
<li>检查 OPC 状态(单独探活, ~10ms,不通直接给清晰错)</li>
<li>读 DCS 当前值 — 所有 LHS(用于锚定 LAG/RS state)+ 所有 RHS 引用的 OPC 节点(灌进面板"读取"列)</li>
<li>无扰跟踪同步:
  <ul>
  <li>LAG: <code>lag_state[key] = DCS 值</code>(<b>不跨 $var 边界</b>,避免温度值塞给煤量 LAG)</li>
  <li>RS: <code>Q = DCS 值</code></li>
  <li>RS_NOT: <code>Q = NOT DCS 值</code>(反算,因为 RS_NOT 输出 = NOT Q)</li>
  <li><code>last_written = {}</code>(强制下周期重写)</li>
  <li>读到的 DCS 值灌进 <code>last_read</code> — 右侧"实时值"面板"读取"列立刻反映</li>
  </ul>
</li>
<li>等用户点【▶ 运行】, 第 1 周期写出 = DCS 现状 → 0 跳变, 后续按各 τ 平滑过渡到算法目标</li>
</ol>
<p><b>前置</b>:OPC 循环必须已停(避免抢 NTVDPU session)。</p>

<h3>🔍 预演(风险评估)</h3>
<p>读 DCS 现状 → 用脚本算一周期 → 比较"算出来要写的" vs "DCS 现在的实际值" → 评估风险:</p>
<ul>
<li><b style="color:#c00">🔴 风险</b>(差 ≥ 50%) — 大概率公式错 / 量纲不对 / 写死常数跟 DCS 量级不一致</li>
<li><b style="color:#c80">🟠 警告</b>(差 10-50%) — 可能锚定不到位 / 单位换算缺失</li>
<li><b style="color:#a80">🟡 一般</b>(差 1-10%) — 小偏差, 通常无害</li>
<li><b style="color:#080">🟢 一致</b>(差 &lt; 1%) — 公式跟 DCS 现状吻合,运行安全</li>
<li><b style="color:#888">⚪ 无读值</b> — DCS 不返回 / 节点不存在</li>
</ul>
<p><b>判定容忍度</b>:LAG/RS 类(预期已被 📥 上载锚定)更严格(0.5% / 5%);其他类宽松(1% / 10% / 50%)。</p>
<p><b>推荐序列</b>:📥 上载 → 🔍 预演 → 检查 🔴 / 🟠 项 → 没问题 → ▶ 运行;有问题 → 改脚本 → 重新预演直到清零。</p>

<h2>8. NTVDPU / VM 重启场景</h2>
<p>viewer 加了 <b>OPC 自动重连</b>(连续 10 周期读失败触发);重连成功后内存 RS/LAG/$var 状态保留, last_written 自动清空 → 下周期所有 LHS 强制重写一次。所以 NTVDPU 只重启 / 试用授权 2h 重启 → <b>不需要手动干预</b>。</p>
<p>需要手动操作的情况:</p>
<table>
  <tr><th>场景</th><th>动作</th></tr>
  <tr><td>仅 NTVDPU 试用授权重启,viewer 没动</td><td>无需操作, OPC 自动重连接管</td></tr>
  <tr><td>viewer 进程也重启了</td><td>📤 下载 → 拉回上次保存的内存状态 → ▶ 运行</td></tr>
  <tr><td>VM 镜像还原(NTVDPU 端 AI 跳了)</td><td>📥 上载 → 锚定到工程现状 → ▶ 运行</td></tr>
  <tr><td>CCMStudio 重下了组态,逻辑变了</td><td>📥 上载 + 🔍 预演 双管齐下</td></tr>
</table>

<h2>9. 诊断面板</h2>
<p>【🩺 诊断】 — 一键收集运行状态 / 失败统计 / 日志,沟通时点【📋 复制全部】贴给同事。</p>
<p>状态栏会出现的 badge(直接点开打开诊断):</p>
<ul>
<li><b style="background:#a0c;color:#fff;padding:0 4px">⛔ N 对跳过</b> — 右边某节点持续读不到 → 整对赋值无效(常见:SH 段端子 NTVDPU 没暴露读权限)</li>
<li><b style="background:#c00;color:#fff;padding:0 4px">⚠ 写后未生效</b> — 写了但 DCS 端持续多周期明显不一致(常见:DI 上游被组态强驱动)</li>
<li><b style="background:#c60;color:#fff;padding:0 4px">写失败 N 节点</b> — OPC server 拒绝写(BadTypeMismatch 等)</li>
<li><b style="background:#888;color:#fff;padding:0 4px">读失败 N 节点</b> — OPC 节点不存在 / 卡件未连</li>
</ul>

<h2>10. 事件时间线 / 错误标注 / 配置项</h2>

<h3>📜 事件 (工具栏)</h3>
<p>显式事件时间线(新→旧, 仅当前 viewer 进程内存,最近 200 条)。记录:</p>
<ul>
<li>▶ 启动 / ■ 停止 OPC 循环</li>
<li>🔗 OPC 重连成功 / ⚠ OPC 断连</li>
<li>📸 镜像保存 / 📤 下载镜像 / 🔥 清空状态 / ⏮ 重置初值</li>
<li>📥 上载 (含 LAG/RS 同步个数)</li>
<li>💾 保存脚本 / ✏ 重命名 $var 描述</li>
<li>🔌 OPC 端点切换</li>
</ul>
<p>用法:数据"调变" / 系统行为不符预期时,先翻一下 📜 事件,确认是不是热重启 / 自动重连 / 锚定操作引起的。</p>

<h3>错误标注(parse 校验,自动后台跑)</h3>
<p>编辑器输入 600ms 后自动校验,错的行直接在编辑器里标:</p>
<ul>
<li><span style="background:#fcc;text-decoration:underline wavy #c00;padding:0 4px">红波浪 + 浅红底</span> — parse 错(无 =, 未知函数, 括号不闭等), 悬停看错因</li>
<li><span style="background:#fb3;color:#900;border:1px solid #c60;border-radius:2px;padding:0 2px">单字符黄红框</span> — 全角字符(<code>（），；：。？！</code> 中文输入法残留),悬停看是哪个</li>
<li>顶部 badge: <span style="background:#c33;color:#fff;padding:0 6px;border-radius:2px;font-weight:bold;font-size:10px">✗ N 错(行 X,Y...)</span> + <span style="background:#c90;color:#fff;padding:0 6px;border-radius:2px;font-weight:bold;font-size:10px">⚠ N 警告</span> — 点击跳到第一处</li>
</ul>

<h3>$var 描述同步编辑 (右侧实时值面板)</h3>
<p>$var 行右边有 ✏ 按钮,点开改描述,自动同步到脚本里<b>所有出现位置</b>(LHS + 所有 RHS 引用),自动备份。OPC 点 (DPU.XXX) 没 ✏ — 它们的描述从 CSV 点表来,只读。</p>

<h3>悬停看变量实时值</h3>
<p>鼠标放任意 <code>$var</code> 或 <code>DPU.XXX</code> 上,200ms 后弹浮窗显示:</p>
<ul>
<li><code>$var = 25.345 (中间变量)</code></li>
<li><code>DPU.AI = 写: 60.30  读: 60.30</code></li>
<li><code>DPU.DI = 写: TRUE  读: TRUE</code></li>
</ul>
<p>用浏览器 DOM 元素探测(<code>data-token</code> 属性 + elementFromPoint),换行/中文/Tab 都不会偏。</p>

<h3>OPC 端点切换 (工具栏: OPC 本地 / VM)</h3>
<p>配置文件 <code>projects/&lt;工程&gt;/opc_endpoints.yaml</code>(机器相关,<code>.gitignore</code> 排除):</p>
<pre>mode: local                          # local | vm  (上次选择)
local: opc.tcp://127.0.0.1:9440      # NTVDPU 跑在本机
vm:    opc.tcp://192.168.31.39:9440  # NTVDPU 跑在虚拟机, LAN IP 视实际改</pre>
<p>点 [本地] / [VM] 立即持久化 + 下次点 ▶ 运行 用新地址。点 ✎ 改 VM URL(IP 变了不用打开 yaml,UI 直接改)。<b>运行中不允许切换</b>,会提示先停。</p>

<h3>实时值面板的智能刷新</h3>
<ul>
<li>OPC 停止时不重写 HTML(数据没变,省 CPU,不破坏选中)</li>
<li>用户在面板里选中文字时跳过那一帧(不冲掉选中)</li>
<li>筛选框改变时强制重渲(<code>renderValsForced</code>)</li>
</ul>

<h3>🔧 初始化(工程辅助下拉,低频)</h3>
<p>工具栏第 2 行【🔧 初始化 ▾】下拉里:</p>
<ul>
<li>📝 生成样本 — 按白名单自动生成样本脚本(电机/阀门段)</li>
<li>🔄 刷新点表 — 点表 CSV 改了后重新加载 @ 补全数据(无需重启)</li>
<li>🔌 OPC 浏览 — 从 NTVDPU 浏览实际点表(兜底, CSV 没同步时用)</li>
</ul>
<p>这些一般只在工程初次建立时用,日常用不到所以折叠收纳。</p>

<h2>11. 常见问题</h2>
<h3>Q: @ 搜不到点?</h3>
<p>① 中文输入法 — 拼音期间不弹,选完字才搜。② 该点不在已扫的 DPU CSV 里 — 点【🔄 刷新点表】。③ 关键词太严,试 <b>空格分多个词</b>(<code>@A给煤 启</code>)。</p>

<h3>Q: 改了脚本怎么生效?</h3>
<p>点【💾 保存】然后点【▶ 运行】 — 已经在跑会 <b>热重启</b>(状态栏提示 ♻),自动接管新 pairs。RS/LAG/$var 状态不丢。</p>

<h3>Q: 保存失败提示"第 N 行错"?</h3>
<p>保存按钮自动跳到错误行并选中整行,根据状态栏提示修。常见:括号不闭合、参数个数不对、未知函数名(大小写敏感)、运算符前后空格。</p>

<h3>Q: DI 写不进 / 写后未生效?</h3>
<p>① DI 通道 OPC <b>可直接写 PV</b>(NT6000 有 1 秒延迟),正常情况下应生效。② 如果【🩺 诊断 → 写后未生效】持续报某些 DI,说明 <b>DCS 组态层有上游块在驱动它</b>,我们写完下个扫描周期被覆盖。<b>解决</b>:CCMStudio 端断开 DI 上游 / 改用 MUX / 写组态软点(SH 段)。</p>

<h3>Q: SH 段读到 None 怎么办?</h3>
<p><code>DPU.SH0xxx.PROxxxxx.IN</code> 是组态块输入端子,NTVDPU 通常 <b>不让外部读这种节点</b>(返回 None)→ 整对赋值被静默跳过(⛔ badge)。解决:CCMStudio 把 IN 上游断线,或改用同块的 <code>.OUT</code> 端子。</p>

<h3>Q: NTVDPU 试用授权到期重启怎么办?</h3>
<p>看 <b>第 8 节</b>(NTVDPU / VM 重启场景) — 简版:仅 NTVDPU 重启不用管(自动重连),viewer 自己被重启了点 📤 下载,VM 镜像还原后点 📥 上载。</p>

<h3>Q: 镜像里 RS 全是 0?</h3>
<p>说明你保存时内存里就没有 RS 状态(可能 viewer 刚重启 / 脚本没运行 / 全部 SkipCycle 中)。先【▶ 运行】跑一会儿让 RS 算出值,再保存。<b>空内存保存已被拦截</b>,防止误覆盖。</p>

<h3>Q: 嵌套函数 / 中缀运算符支持吗?</h3>
<p>✓ 都支持。可写 <code>LIMIT(MUL(x, 0.5), 0, 100)</code> 或 <code>LIMIT(x * 0.5, 0, 100)</code> 或 <code>(x / 250) ^ 2</code>。中间变量 <code>$xxx</code> 在表达式里也通用。</p>

<p style="margin-top:24px;color:#888;font-size:11px;border-top:1px dotted #ccc;padding-top:10px">
按 <span class="kbd">Esc</span> 或点 × 关闭。
</p>
`;

function openHelp() {
  document.getElementById('helpbody').innerHTML = HELP_HTML;
  document.getElementById('helpmodal').style.display = 'block';
}
function closeHelp() {
  document.getElementById('helpmodal').style.display = 'none';
}

// ===== 诊断模态 =====
let _lastDebug = null;
async function openDebug() {
  document.getElementById('dbgbody').innerHTML = '<span style="color:#999">载入中...</span>';
  document.getElementById('dbgmodal').style.display = 'block';
  try {
    const r = await fetch('/api/script/debug');
    const d = await r.json();
    _lastDebug = d;
    document.getElementById('dbgbody').innerHTML = renderDebug(d);
  } catch (e) {
    document.getElementById('dbgbody').innerHTML = `<span style="color:#c00">载入失败: ${e}</span>`;
  }
}
function closeDebug() { document.getElementById('dbgmodal').style.display = 'none'; }

// ===== 模型参数调试 =====
let _modelParamData = null;

function _escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

async function openModelParams() {
  document.getElementById('modelmodal').style.display = 'block';
  await refreshModelParams();
}
function closeModelParams() {
  document.getElementById('modelmodal').style.display = 'none';
}

async function refreshModelParams() {
  const body = document.getElementById('modelParamBody');
  body.innerHTML = '<div style="padding:24px;color:#999;text-align:center">载入中...</div>';
  try {
    const r = await fetch('/api/model/params');
    const d = await r.json();
    if (!d.ok) {
      body.innerHTML = `<div style="padding:24px;color:#c00">${_escHtml(d.error || '载入失败')}</div>`;
      return;
    }
    _modelParamData = d;
    const sel = document.getElementById('modelParamSelect');
    const old = sel.value;
    sel.innerHTML = '';
    for (const name of Object.keys(d.models || {})) {
      sel.add(new Option(`${name} — ${d.models[name].name || ''}`, name));
    }
    if (old && d.models[old]) sel.value = old;
    else if (d.models.CCS_660) sel.value = 'CCS_660';
    renderModelParams();
  } catch (e) {
    body.innerHTML = `<div style="padding:24px;color:#c00">载入失败: ${_escHtml(e)}</div>`;
  }
}

function renderModelParams() {
  if (!_modelParamData) return;
  const fname = document.getElementById('modelParamSelect').value;
  const m = _modelParamData.models[fname];
  const body = document.getElementById('modelParamBody');
  document.getElementById('modelParamPath').textContent =
    `覆盖文件: ${_modelParamData.path || ''}`;
  if (!m || !m.rows || !m.rows.length) {
    body.innerHTML = '<div style="padding:24px;color:#999;text-align:center">该模型没有可调试字段</div>';
    return;
  }
  const rows = m.rows.map(r => {
    const val = (r.effective === null || r.effective === undefined) ? '' : r.effective;
    const ov = r.overridden
      ? `<span style="background:#fff3cd;color:#a60;padding:1px 5px;border-radius:2px;font-weight:bold">覆盖</span>`
      : `<span style="color:#aaa">默认</span>`;
    return `<tr style="border-bottom:1px solid #eee">
      <td style="padding:5px 8px;width:150px"><b>${_escHtml(r.label)}</b><br><code style="color:#048">${_escHtml(r.path)}</code></td>
      <td style="padding:5px 8px;text-align:right;width:90px;color:#666">${r.base}</td>
      <td style="padding:5px 8px;width:120px">
        <input data-param-path="${_escHtml(r.path)}" value="${_escHtml(val)}"
               type="number" step="any"
               style="width:110px;font-family:Consolas,monospace;font-size:11px;padding:2px 4px;text-align:right">
      </td>
      <td style="padding:5px 8px;width:50px;color:#666">${_escHtml(r.unit || '')}</td>
      <td style="padding:5px 8px;width:56px;text-align:center">${ov}</td>
      <td style="padding:5px 8px;color:#666">${_escHtml(r.desc || '')}</td>
    </tr>`;
  }).join('');
  body.innerHTML = `<table style="width:100%;border-collapse:collapse;font-size:11px;">
    <thead><tr style="background:#222;color:#eee;position:sticky;top:0">
      <th style="padding:5px 8px;text-align:left">参数</th>
      <th style="padding:5px 8px;text-align:right">基准值</th>
      <th style="padding:5px 8px;text-align:left">当前有效值</th>
      <th style="padding:5px 8px;text-align:left">单位</th>
      <th style="padding:5px 8px;text-align:center">状态</th>
      <th style="padding:5px 8px;text-align:left">作用</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
}

async function saveModelParams() {
  const fname = document.getElementById('modelParamSelect').value;
  if (!fname) return;
  const values = {};
  document.querySelectorAll('#modelParamBody input[data-param-path]').forEach(inp => {
    values[inp.dataset.paramPath] = inp.value;
  });
  const r = await fetch('/api/model/params', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({model: fname, values})
  });
  const d = await r.json();
  if (!d.ok) {
    setStatus(`✗ ${d.error || '模型参数保存失败'}`, 'err');
    alert(d.error || '模型参数保存失败');
    return;
  }
  setStatus(`🧪 ${d.msg}`, 'ok');
  await refreshModelParams();
}

async function resetModelParams() {
  const fname = document.getElementById('modelParamSelect').value;
  if (!fname) return;
  if (!confirm(`恢复 ${fname} 的默认模型参数?\n\n会删除该模型在当前工程 model_overrides.yaml 里的覆盖项。`)) return;
  const r = await fetch('/api/model/params/reset', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({model: fname})
  });
  const d = await r.json();
  if (!d.ok) {
    setStatus(`✗ ${d.error || '恢复默认失败'}`, 'err');
    alert(d.error || '恢复默认失败');
    return;
  }
  setStatus(`↩ ${d.msg}`, 'ok');
  await refreshModelParams();
}

// ===== 事件时间线 =====
async function openEvents() {
  document.getElementById('evtmodal').style.display = 'block';
  await refreshEvents();
}
function closeEvents() { document.getElementById('evtmodal').style.display = 'none'; }

const EVT_STYLE = {
  'run':       { bg: '#e6f4ea', color: '#0a0', label: '运行' },
  'stop':      { bg: '#eee',    color: '#555', label: '停止' },
  'opc':       { bg: '#e0f0ff', color: '#06a', label: 'OPC' },
  'opc-err':   { bg: '#fee',    color: '#c33', label: 'OPC 错' },
  'snapshot':  { bg: '#fff4d6', color: '#a60', label: '镜像' },
  'state':     { bg: '#fde',    color: '#c33', label: '状态' },
  'save':      { bg: '#f0f0f0', color: '#444', label: '保存' },
  'endpoint':  { bg: '#e0f0ff', color: '#06a', label: '端点' },
  'error':     { bg: '#fcc',    color: '#900', label: '错' },
};
function _fmtTs(ts) {
  const d = new Date(ts * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function _ageStr(ts) {
  const dt = Date.now() / 1000 - ts;
  if (dt < 60) return `${dt.toFixed(0)}s 前`;
  if (dt < 3600) return `${(dt / 60).toFixed(0)}m 前`;
  return `${(dt / 3600).toFixed(1)}h 前`;
}
async function refreshEvents() {
  const body = document.getElementById('evtbody');
  body.innerHTML = '<div style="padding:20px;color:#999">载入中...</div>';
  try {
    const r = await fetch('/api/script/events');
    const d = await r.json();
    const evs = d.events || [];
    if (!evs.length) {
      body.innerHTML = '<div style="padding:30px;color:#999;text-align:center">还没事件 — 启动 / 保存镜像 / 切端点 后会出现在这里</div>';
      return;
    }
    body.innerHTML = evs.map(e => {
      const s = EVT_STYLE[e.category] || { bg: '#f5f5f5', color: '#666', label: e.category };
      const detail = (e.detail && Object.keys(e.detail).length)
        ? `<div style="color:#888;font-size:10px;margin-top:2px;margin-left:78px">${
            Object.entries(e.detail).map(([k, v]) =>
              `${k}=${JSON.stringify(v).replace(/"/g, '')}`).join(' · ')
          }</div>` : '';
      return `<div style="padding:5px 14px;border-bottom:1px solid #f0f0f0;display:flex;align-items:flex-start;gap:10px;">
        <span style="color:#888;font-size:10px;min-width:60px">${_fmtTs(e.ts)}</span>
        <span style="background:${s.bg};color:${s.color};padding:1px 6px;border-radius:2px;
              font-size:10px;font-weight:bold;min-width:42px;text-align:center">${s.label}</span>
        <div style="flex:1">
          <div>${e.msg}</div>
          ${detail}
        </div>
        <span style="color:#aaa;font-size:10px;white-space:nowrap">${_ageStr(e.ts)}</span>
      </div>`;
    }).join('');
  } catch (e) {
    body.innerHTML = `<div style="padding:20px;color:#c00">载入失败: ${e}</div>`;
  }
}

async function resetState() {
  if (!confirm('清空 RS/LAG/中间变量 持久状态?\n用于"从头开始"仿真. 当前运行中的循环不受影响, 但本次开始所有锁存重置.')) return;
  const r = await fetch('/api/script/reset_state', {method: 'POST'});
  const d = await r.json();
  setStatus(d.ok ? `✓ ${d.msg}` : '✗ 失败', d.ok ? 'ok' : 'err');
  await refreshSnapInfo();   // 跟其他几个状态操作一致, 不再跳到诊断面板
}

async function reinitState() {
  if (!confirm('重置初值?\n\n· 清掉 LAG 一阶滞后内存 → 下周期所有 LAG 跟踪当前输入立即稳态(不再爬升)\n· 清掉 $中间变量 → 下周期按脚本重新计算\n· 清掉 last_written 写缓存 → 强制重写一遍同步 DCS\n· 保留 RS 锁存(开/关命令历史不丢)\n· 保留磁盘镜像文件\n\n适用: 改了脚本系数后想立即看到新稳态, 不想等 LAG 慢慢爬过去')) return;
  const r = await fetch('/api/script/reinit', {method: 'POST'});
  const d = await r.json();
  setStatus(d.ok ? `⏮ ${d.msg}` : '✗ 失败', d.ok ? 'ok' : 'err');
  openSnapshot();   // 刷新面板看清空效果
}

// ===== 下拉折叠菜单 (低频按钮组) =====
function toggleDropdown(id, ev) {
  // 先关其他所有下拉
  document.querySelectorAll('.dropdown-menu').forEach(m => {
    if (m.id !== id) m.style.display = 'none';
  });
  const d = document.getElementById(id);
  if (d) d.style.display = (d.style.display === 'none' || d.style.display === '') ? 'block' : 'none';
  if (ev) ev.stopPropagation();
}
function closeDropdown(id) {
  const d = document.getElementById(id);
  if (d) d.style.display = 'none';
}
// 点击外部 → 关掉所有下拉
document.addEventListener('click', (e) => {
  if (!e.target.closest('.dropdown-wrap')) {
    document.querySelectorAll('.dropdown-menu').forEach(m => m.style.display = 'none');
  }
});

// ===== 🔍 干运行预演 =====
let _dryrunData = null;
async function dryrunPreview() {
  document.getElementById('dryrunmodal').style.display = 'block';
  document.getElementById('dryrunbody').innerHTML =
    '<div style="padding:30px;color:#999;text-align:center">读 DCS 中, 模拟一周期...</div>';
  document.getElementById('dryrunsummary').innerHTML = '';
  try {
    const r = await fetch('/api/script/dryrun_preview', {method: 'POST'});
    const d = await r.json();
    if (!d.ok) {
      document.getElementById('dryrunbody').innerHTML =
        `<div style="padding:30px;color:#c00;text-align:center">✗ ${d.error}</div>`;
      return;
    }
    _dryrunData = d;
    // 汇总
    const s = d.summary;
    document.getElementById('dryrunsummary').innerHTML =
      `读 ${s.nodes_read} 节点 · 算 ${s.total} 个 OPC LHS · ` +
      `<span style="color:#c00;font-weight:bold">🔴 风险 ${s.risk}</span> · ` +
      `<span style="color:#c80;font-weight:bold">🟠 警告 ${s.warning}</span> · ` +
      `<span style="color:#a80">🟡 一般 ${s.info}</span> · ` +
      `<span style="color:#080">🟢 一致 ${s.ok}</span> · ` +
      `<span style="color:#888">⚪ 无读值 ${s.no_actual + s.non_numeric}</span> · ` +
      `跳过 ${s.skipped}`;
    renderDryrun();
  } catch (e) {
    document.getElementById('dryrunbody').innerHTML =
      `<div style="padding:30px;color:#c00">载入失败: ${e}</div>`;
  }
}
function closeDryrun() { document.getElementById('dryrunmodal').style.display = 'none'; }

function renderDryrun() {
  if (!_dryrunData) return;
  const items = _dryrunData.items;
  const showRisk = document.getElementById('drFltRisk').checked;
  const showWarn = document.getElementById('drFltWarn').checked;
  const showInfo = document.getElementById('drFltInfo').checked;
  const showOk   = document.getElementById('drFltOk').checked;
  const showNoAct= document.getElementById('drFltNoAct').checked;
  const kw = (document.getElementById('drFltKw').value || '').toLowerCase().trim();
  const filtered = items.filter(it => {
    if (it.risk === 'risk' && !showRisk) return false;
    if (it.risk === 'warning' && !showWarn) return false;
    if (it.risk === 'info' && !showInfo) return false;
    if (it.risk === 'ok' && !showOk) return false;
    if ((it.risk === 'no_actual' || it.risk === 'non_numeric') && !showNoAct) return false;
    if (kw) {
      const desc = (tagDescMap[it.lhs] || '').toLowerCase();
      if (!(it.lhs_short.toLowerCase().includes(kw) ||
            (it.kind||'').toLowerCase().includes(kw) ||
            desc.includes(kw))) return false;
    }
    return true;
  });
  const styleByRisk = {
    risk:     { bg: '#fee', color: '#c00', label: '🔴 风险' },
    warning:  { bg: '#fff3e0', color: '#c80', label: '🟠 警告' },
    info:     { bg: '#fffce0', color: '#a80', label: '🟡 一般' },
    ok:       { bg: '#f0f7f0', color: '#080', label: '🟢 一致' },
    no_actual:{ bg: '#f5f5f5', color: '#888', label: '⚪ 无读值' },
    non_numeric:{bg:'#f5f5f5', color:'#888', label: '⚪ 非数值' },
  };
  function fmtNum(v) {
    if (v === null || v === undefined) return '—';
    if (typeof v === 'boolean') return v ? 'TRUE' : 'FALSE';
    if (typeof v === 'number') return v.toFixed(3);
    return String(v);
  }
  // 描述从 tagDescMap (脚本里 (信号名称) 解析得来), 没有就空
  if (Object.keys(tagDescMap).length === 0) rebuildDescMap();
  const rows = filtered.slice(0, 500).map(it => {
    const sty = styleByRisk[it.risk] || styleByRisk.ok;
    const diffStr = (it.diff === null || it.diff === undefined) ? '—'
                   : (it.diff >= 0 ? '+' : '') + it.diff.toFixed(3);
    const relStr = (it.rel === null || it.rel === undefined) ? '' : ` (${(it.rel*100).toFixed(2)}%)`;
    const desc = tagDescMap[it.lhs] || '';
    return `<tr style="background:${sty.bg};border-bottom:1px solid #eee">
      <td style="padding:3px 8px"><span style="color:${sty.color};font-weight:bold">${sty.label}</span></td>
      <td style="padding:3px 8px"><code style="color:#048">${it.lhs_short}</code></td>
      <td style="padding:3px 8px;color:#222">${desc}</td>
      <td style="padding:3px 8px;color:#888">${it.kind}</td>
      <td style="padding:3px 8px;text-align:right"><b>${fmtNum(it.computed)}</b></td>
      <td style="padding:3px 8px;text-align:right;color:#06a">${fmtNum(it.actual)}</td>
      <td style="padding:3px 8px;text-align:right;color:${sty.color}"><b>${diffStr}</b>${relStr}</td>
    </tr>`;
  }).join('');
  document.getElementById('dryrunbody').innerHTML =
    `<table style="width:100%;border-collapse:collapse;font-size:11px;">
      <thead><tr style="background:#222;color:#eee;position:sticky;top:0;">
        <th style="padding:5px 8px;text-align:left;width:78px">风险</th>
        <th style="padding:5px 8px;text-align:left;width:170px">LHS 短码</th>
        <th style="padding:5px 8px;text-align:left">信号名称</th>
        <th style="padding:5px 8px;text-align:left;width:60px">类型</th>
        <th style="padding:5px 8px;text-align:right;width:90px">算出 (写入)</th>
        <th style="padding:5px 8px;text-align:right;width:90px">DCS 现状</th>
        <th style="padding:5px 8px;text-align:right;width:160px">差 (相对)</th>
      </tr></thead><tbody>${rows}</tbody></table>` +
    (filtered.length > 500 ? `<div style="padding:6px 12px;color:#999">... 还有 ${filtered.length-500} 项, 加筛选缩小</div>` : '');
}

async function syncLagFromDcs() {
  if (!confirm('上载?\n\n方向: 工程 (NTVDPU) → 本项目\n\n4 步流程:\n  1. 检查 OPC 状态 (确认工程可达, 不行直接给清晰错误)\n  2. 读 DCS 当前值 — 所有直接写 OPC 的 LHS (含 LAG / RS / RS_NOT)\n  3. 无扰跟踪处理:\n       · LAG (含嵌套, 穿过 $var/LIMIT 等): lag_state = DCS 值\n       · RS (合位/开位等): Q = DCS 值\n       · RS_NOT (跳位/关位等): Q = NOT DCS 值 (反算)\n       · last_written 清空, 第 1 周期强制重写\n  4. 接着点【▶ 运行】, 第 1 周期写出去 = DCS 现状 → 零跳变,\n     后续按各 τ 平滑过渡到算法目标\n\n· 只动 LAG / RS state (RS_NOT 也用同一个 rs_state)\n· $var / 镜像文件 / 配置 都不变\n· 普通编辑保存的工作流不受影响\n\n前置: OPC 循环必须已停\n典型场景: VM 镜像还原 / CCMStudio 重下组态 / DCS 端被人工改过')) return;
  setStatus('📥 正在 4 步上载 (OPC 检查 → 读 → 无扰同步 → 待运行)...', 'run');
  try {
    const r = await fetch('/api/script/reinit_from_dcs', {method: 'POST'});
    const d = await r.json();
    if (d.ok) {
      const msg = `📥 上载成功\n\n${d.msg || ''}`;
      setStatus(msg, 'ok');
      alert(msg);
      // 拉新 status (含刚灌进的 last_read), 强制刷一次面板 (停止状态下 panel 被冻结 skip)
      await pollStatus();
      renderValsForced();
    } else {
      const msg = `📥 上载失败\n\n${d.msg || d.error || '未知错误'}`;
      setStatus(`✗ ${d.msg || d.error || '上载失败'}`, 'err');
      alert(msg);
    }
  } catch (e) {
    const msg = `📥 上载请求失败\n\n${e}`;
    setStatus(`✗ 上载请求失败: ${e}`, 'err');
    alert(msg);
  }
}

async function openSnapshot() {
  document.getElementById('snapmodal').style.display = 'block';
  await refreshSnapInfo();
}
function closeSnapshot() { document.getElementById('snapmodal').style.display = 'none'; }

async function refreshSnapInfo() {
  const [infoR, stR] = await Promise.all([
    fetch('/api/script/state/info?detail=1'),
    fetch('/api/script/status'),
  ]);
  const info = await infoR.json();
  const st = await stR.json();
  const box = document.getElementById('snapinfo');
  const restoreBtn = document.getElementById('snapRestoreBtn');
  const delBtn = document.getElementById('snapDeleteBtn');

  // 顶部:内存 vs 磁盘对照表
  const memN = {rs: st.memory_rs_count||0, lag: st.memory_lag_count||0, var: st.memory_var_count||0};
  const dskN = {rs: info.exists ? info.rs_count : '—',
                lag: info.exists ? info.lag_count : '—',
                var: info.exists ? info.var_count : '—'};
  let html = `<table style="width:100%;font-size:12px;border-collapse:collapse;margin-bottom:10px;">
    <tr style="background:#f5f5f5;border-bottom:1px solid #ccc">
      <th style="text-align:left;padding:4px 8px;width:120px"></th>
      <th style="text-align:center;padding:4px 8px">RS 触发器</th>
      <th style="text-align:center;padding:4px 8px">LAG</th>
      <th style="text-align:center;padding:4px 8px">中间变量 $</th>
    </tr>
    <tr style="border-bottom:1px dotted #ddd">
      <td style="padding:3px 8px;color:#666">💾 当前内存</td>
      <td style="text-align:center;padding:3px 8px"><b style="color:#048">${memN.rs}</b></td>
      <td style="text-align:center;padding:3px 8px"><b style="color:#048">${memN.lag}</b></td>
      <td style="text-align:center;padding:3px 8px"><b style="color:#048">${memN.var}</b></td>
    </tr>
    <tr>
      <td style="padding:3px 8px;color:#666">📸 磁盘镜像</td>
      <td style="text-align:center;padding:3px 8px"><b style="color:#06a">${dskN.rs}</b></td>
      <td style="text-align:center;padding:3px 8px"><b style="color:#06a">${dskN.lag}</b></td>
      <td style="text-align:center;padding:3px 8px"><b style="color:#06a">${dskN.var}</b></td>
    </tr>
  </table>`;

  if (!info.exists) {
    html += `<div style="color:#888;text-align:center;padding:10px">还没有保存过镜像</div>`;
    box.innerHTML = html;
    restoreBtn.disabled = true; restoreBtn.style.opacity = 0.4;
    delBtn.disabled = true; delBtn.style.opacity = 0.4;
    return;
  }
  if (info.error) {
    html += `<div style="color:#c00">镜像文件存在但读取失败: ${info.error}</div>`;
    box.innerHTML = html;
    return;
  }
  html += `<div style="color:#888;font-size:11px;margin-bottom:8px">
    保存时间 <b>${info.saved_at}</b> (${info.age_s} 秒前) ·
    文件 <code style="font-size:10px">${info.path||'(当前工程 state/state_snapshot.json)'}</code> · ${info.size_bytes} B
  </div>`;

  // 详情表
  function fmtV(v) {
    if (v === true) return '<b style="color:#0a0">1</b>';
    if (v === false) return '<b style="color:#c00">0</b>';
    if (typeof v === 'number') return Number.isInteger(v) ? v : v.toFixed(3);
    return String(v);
  }
  function escH(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

  if ((info.rs_detail || []).length) {
    html += `<details style="margin-top:10px" open>
      <summary style="cursor:pointer;color:#048;font-weight:bold;font-size:12px;padding:4px 0">▼ RS 触发器 (${info.rs_detail.length} 个)</summary>
      <div style="max-height:240px;overflow:auto;border:1px solid #ddd;margin-top:4px">
        <table style="width:100%;border-collapse:collapse;font-size:11px;font-family:monospace">
          <thead><tr style="background:#f5f5f5;position:sticky;top:0">
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">S (开指令)</th>
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">R (关指令)</th>
            <th style="text-align:center;padding:3px 6px;width:36px;border-bottom:1px solid #ccc">Q</th>
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">用在</th>
          </tr></thead><tbody>`;
    for (const it of info.rs_detail) {
      const [s, r] = it.args;
      const users = (it.users || []).map(escH).join('<br>') || '<span style="color:#aaa">(无引用)</span>';
      html += `<tr style="border-bottom:1px dotted #eee">
        <td style="padding:2px 6px;white-space:nowrap">${escH(s||'')}</td>
        <td style="padding:2px 6px;white-space:nowrap">${escH(r||'')}</td>
        <td style="text-align:center;padding:2px 6px">${fmtV(it.value)}</td>
        <td style="padding:2px 6px;color:#048">${users}</td>
      </tr>`;
    }
    html += `</tbody></table></div></details>`;
  }

  if ((info.lag_detail || []).length) {
    html += `<details style="margin-top:8px" open>
      <summary style="cursor:pointer;color:#048;font-weight:bold;font-size:12px;padding:4px 0">▼ LAG 一阶滞后 (${info.lag_detail.length} 个)</summary>
      <div style="max-height:160px;overflow:auto;border:1px solid #ddd;margin-top:4px">
        <table style="width:100%;border-collapse:collapse;font-size:11px;font-family:monospace">
          <thead><tr style="background:#f5f5f5;position:sticky;top:0">
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">输入</th>
            <th style="text-align:right;padding:3px 6px;width:50px;border-bottom:1px solid #ccc">T</th>
            <th style="text-align:right;padding:3px 6px;width:70px;border-bottom:1px solid #ccc">y</th>
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">用在</th>
          </tr></thead><tbody>`;
    for (const it of info.lag_detail) {
      const users = (it.users || []).map(escH).join('<br>') || '<span style="color:#aaa">(无引用)</span>';
      html += `<tr style="border-bottom:1px dotted #eee">
        <td style="padding:2px 6px">${escH(it.args[0]||'')}</td>
        <td style="text-align:right;padding:2px 6px">${escH(it.args[1]||'')}</td>
        <td style="text-align:right;padding:2px 6px">${fmtV(it.value)}</td>
        <td style="padding:2px 6px;color:#048">${users}</td>
      </tr>`;
    }
    html += `</tbody></table></div></details>`;
  }

  if (Object.keys(info.var_detail || {}).length) {
    html += `<details style="margin-top:8px" open>
      <summary style="cursor:pointer;color:#048;font-weight:bold;font-size:12px;padding:4px 0">▼ 中间变量 $xxx (${Object.keys(info.var_detail).length} 个)</summary>
      <div style="max-height:160px;overflow:auto;border:1px solid #ddd;margin-top:4px">
        <table style="width:100%;border-collapse:collapse;font-size:11px;font-family:monospace">
          <thead><tr style="background:#f5f5f5;position:sticky;top:0">
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">变量名</th>
            <th style="text-align:right;padding:3px 6px;width:80px;border-bottom:1px solid #ccc">当前值</th>
          </tr></thead><tbody>`;
    for (const [k, v] of Object.entries(info.var_detail)) {
      html += `<tr style="border-bottom:1px dotted #eee">
        <td style="padding:2px 6px;color:#90c"><b>${escH(k)}</b></td>
        <td style="text-align:right;padding:2px 6px">${fmtV(v)}</td>
      </tr>`;
    }
    html += `</tbody></table></div></details>`;
  }

  // 历史副本 (每次保存自动留时间戳, 最多 30 个)
  try {
    const bkR = await fetch('/api/script/state/backups');
    const bkData = await bkR.json();
    const items = bkData.items || [];
    html += `<details style="margin-top:10px" ${items.length ? 'open' : ''}>
      <summary style="cursor:pointer;color:#048;font-weight:bold;font-size:12px;padding:4px 0">
        ▼ 📚 历史副本 (${items.length} 份, 最多留 30)
      </summary>`;
    if (!items.length) {
      html += `<div style="color:#888;padding:6px 4px">还没有历史副本 — 每次【💾 保存镜像】会在 <code>data/snapshot_backups/</code> 自动留一份带时戳的副本</div>`;
    } else {
      html += `<div style="max-height:200px;overflow:auto;border:1px solid #ddd;margin-top:4px">
        <table style="width:100%;border-collapse:collapse;font-size:11px;font-family:monospace">
          <thead><tr style="background:#f5f5f5;position:sticky;top:0">
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">保存时间</th>
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ccc">文件名</th>
            <th style="text-align:right;padding:3px 6px;width:60px;border-bottom:1px solid #ccc">大小</th>
            <th style="text-align:center;padding:3px 6px;width:130px;border-bottom:1px solid #ccc">操作</th>
          </tr></thead><tbody>`;
      for (const it of items) {
        const when = new Date(it.ts * 1000).toLocaleString('zh-CN');
        const sz = it.size < 1024 ? `${it.size} B` : `${(it.size/1024).toFixed(1)} KB`;
        html += `<tr style="border-bottom:1px dotted #eee">
          <td style="padding:2px 6px">${when}</td>
          <td style="padding:2px 6px;color:#666">${it.name}</td>
          <td style="text-align:right;padding:2px 6px;color:#888">${sz}</td>
          <td style="text-align:center;padding:2px 6px">
            <button onclick="restoreBackup('${it.name}')" style="font-size:10px;padding:1px 6px;background:#06a;color:#fff;border:0;cursor:pointer" title="把这份历史镜像下载进内存">📤 恢复</button>
            <button onclick="deleteBackup('${it.name}')" style="font-size:10px;padding:1px 6px;background:#999;color:#fff;border:0;cursor:pointer" title="删除这份历史副本">🗑</button>
          </td>
        </tr>`;
      }
      html += `</tbody></table></div>`;
    }
    html += `</details>`;
  } catch(e) { /* 列历史失败不影响主视图 */ }

  box.innerHTML = html;
  restoreBtn.disabled = false; restoreBtn.style.opacity = 1;
  delBtn.disabled = false; delBtn.style.opacity = 1;
}

async function restoreBackup(name) {
  if (!confirm(`恢复历史副本 "${name}" 到内存?\n\n会覆盖当前 RS/LAG/$var 内存. 跑起来后所有 LHS 强制重写一遍.`)) return;
  setStatus('恢复历史镜像中...', 'run');
  const r = await fetch('/api/script/state/restore', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({path: name})});
  const d = await r.json();
  setStatus(d.ok ? `📤 已从 ${name} 恢复 (RS ${d.restored.rs}/LAG ${d.restored.lag}/$var ${d.restored.var})`
                : `✗ ${d.error}`, d.ok ? 'ok' : 'err');
  if (d.ok) refreshSnapInfo();
}

async function deleteBackup(name) {
  if (!confirm(`删除历史副本 "${name}"?\n\n不影响主镜像 data/state_snapshot.json. 操作不可撤销.`)) return;
  const r = await fetch('/api/script/state/backup/delete', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({path: name})});
  const d = await r.json();
  setStatus(d.ok ? `🗑 已删除 ${name}` : `✗ ${d.error}`, d.ok ? 'ok' : 'err');
  if (d.ok) refreshSnapInfo();
}

async function saveSnapshot() {
  // 先看内存里实际有多少
  const st = await (await fetch('/api/script/status')).json();
  const memN = `RS ${st.memory_rs_count||0} / LAG ${st.memory_lag_count||0} / $var ${st.memory_var_count||0}`;
  // 先看磁盘上现有镜像有多少
  const info = await (await fetch('/api/script/state/info')).json();
  const diskN = info.exists
    ? `RS ${info.rs_count} / LAG ${info.lag_count} / $var ${info.var_count} (${info.saved_at})`
    : '(还没有镜像)';
  const memEmpty = !st.memory_rs_count && !st.memory_lag_count && !st.memory_var_count;

  let prompt = `保存当前内存状态到镜像?\n\n当前内存: ${memN}\n磁盘镜像: ${diskN}\n\n`;
  if (memEmpty) {
    prompt += '⚠ 警告: 内存里全是空状态! 保存会用空状态覆盖已有镜像.\n';
    prompt += '建议先点【▶ 运行】跑一段时间, 让 RS 触发器算出值再保存.\n\n';
    prompt += '仍要强制保存空状态? (会覆盖磁盘镜像)';
    if (!confirm(prompt)) return;
    // 强制保存
    const r = await fetch('/api/script/state/save', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({force: true})});
    const d = await r.json();
    setStatus(d.ok ? `⚠ 已用空状态覆盖镜像` : '✗ ' + d.error, d.ok ? 'warn' : 'err');
  } else {
    if (!confirm(prompt + '点确定保存(会覆盖磁盘上的镜像).')) return;
    const r = await fetch('/api/script/state/save', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: '{}'});
    const d = await r.json();
    const msg = d.ok ? `✓ 镜像已保存: RS ${d.saved.rs} / LAG ${d.saved.lag} / $var ${d.saved.var}` : '✗ ' + d.error;
    setStatus(msg, d.ok ? 'ok' : 'err');
  }
  await refreshSnapInfo();
}

async function restoreSnapshot() {
  const info = await (await fetch('/api/script/state/info')).json();
  if (!info.exists) return;
  if (!confirm(`下载镜像?\n方向: 磁盘镜像 → 本项目内存 → (运行后) 工程\n镜像保存于: ${info.saved_at} (${info.age_s} 秒前)\n含: RS ${info.rs_count} / LAG ${info.lag_count} / $var ${info.var_count}\n\n当前内存状态会被覆盖.`)) return;
  const r = await fetch('/api/script/state/restore', {method: 'POST'});
  const d = await r.json();
  const msg = d.ok ? `📤 已下载 (镜像 ${d.saved_at}): RS ${d.restored.rs} / LAG ${d.restored.lag} / $var ${d.restored.var}` : '✗ ' + d.error;
  setStatus(msg, d.ok ? 'ok' : 'err');
  await refreshSnapInfo();
}

async function deleteSnapshot() {
  if (!confirm('删除镜像文件?\n删除后无法恢复,要重新保存才能再用.')) return;
  const r = await fetch('/api/script/state/delete', {method: 'POST'});
  const d = await r.json();
  setStatus(d.ok ? '✓ 镜像已删除' : '✗ ' + (d.error||''), d.ok ? 'ok' : 'err');
  await refreshSnapInfo();
}

// ===== OPC 点表增减 =====
let _ioItems = [];
let _ioProbe = {};
let _ioSearchTimer = null;

function _ioKey(it) {
  return `${(it.dpu||'').toUpperCase()}|${(it.name||'').toUpperCase()}`;
}
function debouncedIoSearch() {
  clearTimeout(_ioSearchTimer);
  _ioSearchTimer = setTimeout(searchIoPoints, 250);
}
function openIoManager() {
  document.getElementById('iomodal').style.display = 'block';
  searchIoPoints();
}
function closeIoManager() {
  document.getElementById('iomodal').style.display = 'none';
}
async function searchIoPoints() {
  const mode = document.getElementById('ioMode').value;
  const kw = document.getElementById('ioKw').value || '';
  const dpu = document.getElementById('ioDpu').value || '';
  const url = mode === 'selected' ? '/api/io/points/selected' : '/api/io/points/search';
  const qs = new URLSearchParams({q: kw, dpu, limit: mode === 'selected' ? '500' : '300'});
  const body = document.getElementById('ioBody');
  const sum = document.getElementById('ioSummary');
  body.innerHTML = '<div style="padding:18px;color:#888">搜索中...</div>';
  try {
    const r = await fetch(`${url}?${qs.toString()}`);
    const d = await r.json();
    if (!d.ok) throw new Error(d.error || '搜索失败');
    _ioItems = d.items || [];
    sum.textContent = `${mode === 'selected' ? '已选 simple' : '原始备份'}: ${d.count || 0} 项${d.truncated ? ' (已截断, 请缩小筛选)' : ''}`;
    renderIoRows();
  } catch(e) {
    body.innerHTML = `<div style="padding:18px;color:#c00">搜索失败: ${escHtml(String(e))}</div>`;
  }
}
function renderIoRows() {
  const body = document.getElementById('ioBody');
  if (!_ioItems.length) {
    body.innerHTML = '<div style="padding:18px;color:#999">无匹配点</div>';
    return;
  }
  const rows = _ioItems.map((it, i) => {
    const key = _ioKey(it);
    const visible = (_ioProbe[key] !== undefined) ? _ioProbe[key] : it.opc_visible;
    const opc = visible === true ? '<span style="color:#080;font-weight:bold">已生效</span>'
      : visible === false ? '<span style="color:#c60;font-weight:bold">OPC未见</span>'
      : '<span style="color:#999">未校验</span>';
    const status = [
      it.in_simple ? '<span style="color:#080">simple</span>' : '<span style="color:#999">simple-</span>',
      it.in_filtered ? '<span style="color:#080">filtered</span>' : '<span style="color:#999">filtered-</span>',
    ].join(' / ');
    return `<tr style="border-bottom:1px dotted #eee">
      <td style="padding:3px 6px;text-align:center"><input type="checkbox" data-io-idx="${i}"></td>
      <td style="padding:3px 6px;color:#048;font-weight:bold">${escHtml(it.dpu||'')}</td>
      <td style="padding:3px 6px"><code>${escHtml(it.name||'')}</code></td>
      <td style="padding:3px 6px">${escHtml(it.desc||'')}</td>
      <td style="padding:3px 6px;color:#888">${escHtml(it.kks||'')}</td>
      <td style="padding:3px 6px;color:#888">${escHtml(it.dtype||'')}</td>
      <td style="padding:3px 6px">${status}</td>
      <td style="padding:3px 6px">${opc}</td>
    </tr>`;
  }).join('');
  body.innerHTML =
    `<table style="width:100%;border-collapse:collapse;font-size:11px;">
      <thead><tr style="background:#222;color:#eee;position:sticky;top:0;">
        <th style="width:34px;padding:4px 6px"><input type="checkbox" onchange="toggleIoAll(this.checked)"></th>
        <th style="width:78px;padding:4px 6px;text-align:left">DPU</th>
        <th style="width:155px;padding:4px 6px;text-align:left">测点名称</th>
        <th style="padding:4px 6px;text-align:left">描述</th>
        <th style="width:145px;padding:4px 6px;text-align:left">KKS</th>
        <th style="width:70px;padding:4px 6px;text-align:left">类型</th>
        <th style="width:125px;padding:4px 6px;text-align:left">点表状态</th>
        <th style="width:88px;padding:4px 6px;text-align:left">OPC</th>
      </tr></thead><tbody>${rows}</tbody></table>`;
}
function toggleIoAll(checked) {
  document.querySelectorAll('#ioBody input[data-io-idx]').forEach(cb => cb.checked = checked);
}
function getIoChecked() {
  return Array.from(document.querySelectorAll('#ioBody input[data-io-idx]:checked'))
    .map(cb => _ioItems[Number(cb.dataset.ioIdx)])
    .filter(Boolean);
}
async function addIoChecked() {
  const points = getIoChecked();
  if (!points.length) { setStatus('请先勾选要添加的点', 'err'); return; }
  const dpus = Array.from(new Set(points.map(p => p.dpu))).join(', ');
  if (!confirm(`添加 ${points.length} 个 OPC 通讯点到 filtered/simple?\n\n涉及 DPU: ${dpus}\n原始备份表不会被修改。`)) return;
  const d = await postIoChange('/api/io/points/add', points, '添加');
  if (d && d.ok) await afterIoChange(d, d.added || [], '添加');
}
async function removeIoChecked() {
  const points = getIoChecked();
  if (!points.length) { setStatus('请先勾选要删除的点', 'err'); return; }
  const dpus = Array.from(new Set(points.map(p => p.dpu))).join(', ');
  if (!confirm(`从 filtered/simple 删除 ${points.length} 个 OPC 通讯点?\n\n涉及 DPU: ${dpus}\n原始备份表不会被修改。`)) return;
  const d = await postIoChange('/api/io/points/remove', points, '删除');
  if (d && d.ok) await afterIoChange(d, d.removed || [], '删除');
}
async function postIoChange(url, points, verb) {
  setStatus(`${verb} OPC 通讯点中...`, 'run');
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({points}),
    });
    const d = await r.json();
    if (!d.ok) {
      setStatus(`✗ ${verb}失败: ${d.error || '未知错误'}`, 'err');
      return null;
    }
    setStatus(`✓ ${verb}完成, 已改 DPU: ${(d.touched_dpus||[]).join(', ') || '-'}`, 'ok');
    return d;
  } catch(e) {
    setStatus(`✗ ${verb}请求失败: ${e}`, 'err');
    return null;
  }
}
async function afterIoChange(result, changedPoints, verb) {
  await searchIoPoints();
  let probeMsg = '未执行 OPC 校验';
  if (changedPoints.length) {
    const p = await probeIoPoints(changedPoints);
    if (p && p.ok) {
      probeMsg = `OPC 浏览校验: 已生效 ${p.visible}, 未见 ${p.missing}`;
    }
  }
  const dpus = (result.touched_dpus || []).join(', ') || '-';
  const nt = result.nt6000 || {};
  const ntChanged = (nt.changed || []).filter(x => x.changed || x.removed).length;
  const ntSkipped = (nt.skipped || []).length;
  const ntMsg = `NT6000 工程点表: 写入 ${ntChanged} 份, 问题 ${ntSkipped} 项`;
  const ntWarn = ntSkipped
    ? `\n\nNT6000 未完全写入:\n${(nt.skipped || []).slice(0, 5).map(x => `- ${x.dpu || ''} ${x.reason || ''}`).join('\n')}`
    : '';
  alert(`${verb}完成。\n\n涉及 DPU: ${dpus}\n${ntMsg}\n${probeMsg}\n\n请在集成开发环境中重载点表, 并下装相应 DPU。OPC 浏览能看到才说明 DPU 侧已生效。${ntWarn}`);
}
async function probeIoChecked() {
  const points = getIoChecked();
  if (!points.length) { setStatus('请先勾选要校验的点', 'err'); return; }
  await probeIoPoints(points, true);
}
async function probeIoPoints(points, showAlert=false) {
  setStatus('OPC 浏览校验中...', 'run');
  try {
    const r = await fetch('/api/io/points/probe', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({points}),
    });
    const d = await r.json();
    if (!d.ok) {
      setStatus(`✗ OPC 校验失败: ${d.error || '未知错误'}`, 'err');
      return d;
    }
    _ioProbe = {};
    for (const it of d.items || []) _ioProbe[_ioKey(it)] = !!it.opc_visible;
    renderIoRows();
    setStatus(`✓ OPC 校验完成: 已生效 ${d.visible}, 未见 ${d.missing}`, d.missing ? 'err' : 'ok');
    if (showAlert) {
      alert(`OPC 浏览校验完成。\n\n端点: ${d.url}\nDPU: ${(d.dpus||[]).join(', ')}\n已生效: ${d.visible}\n未见: ${d.missing}\n\n未见的点需要重载并下装对应 DPU。`);
    }
    if (d.symbols_added) {
      await loadSymbols();
    }
    return d;
  } catch(e) {
    setStatus(`✗ OPC 校验请求失败: ${e}`, 'err');
    return null;
  }
}

function renderDebug(d) {
  function escH(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
  function tag(level) {
    const c = level === 'ERROR' ? '#c00' : level === 'WARNING' ? '#c80' : '#06a';
    return `<span style="color:${c};font-weight:bold;">${level}</span>`;
  }
  function ts(t) {
    const dt = new Date(t * 1000);
    return dt.toTimeString().slice(0, 8) + '.' + String(dt.getMilliseconds()).padStart(3, '0');
  }

  // 顶部状态
  let html = `<h3 style="margin:0 0 8px;border-bottom:1px solid #ccc;padding-bottom:4px;font-family:sans-serif">▶ 运行状态</h3>`;
  html += `<pre style="background:#f5f5f5;padding:8px;margin:0;font-size:11px">`;
  html += `运行中:        ${d.running ? '是' : '否'}\n`;
  html += `运行时长:      ${d.uptime_s.toFixed(1)}s\n`;
  html += `周期:          ${d.cycle_count}\n`;
  html += `OPC 读累计:    ${d.read_count}\n`;
  html += `OPC 写累计:    ${d.write_count}\n`;
  html += `脚本对数:      ${d.pairs_count}\n`;
  html += `OPC URL:       ${d.opc_url}\n`;
  html += `周期 dt:       ${d.dt}s\n`;
  html += `最近错:        ${d.last_error || '(无)'}`;
  html += `</pre>`;

  // 静默跳过 — RHS 读不到导致整对跳过 (最易被忽略的"安静失效")
  if (d.top_skipped && d.top_skipped.length) {
    html += `<h3 style="margin:14px 0 8px;border-bottom:2px solid #a0c;padding-bottom:4px;font-family:sans-serif;color:#a0c">⛔ 被跳过的赋值 (${d.top_skipped.length}) — RHS 节点读不到 → 整对赋值无效</h3>`;
    html += `<div style="background:#faf0fc;padding:8px;font-size:11px">`;
    html += `<div style="color:#666;margin-bottom:6px;font-size:10px">原因: 右边某个 OPC 节点持续 read=None → 求值时 SkipCycle → LHS 不写 → DCS 不变. 常见: ① SH 段端子 NTVDPU 没暴露读权限 ② OPC 节点拼错 ③ 节点存在但 NTVDPU 卡件未配置.</div>`;
    html += `<table style="width:100%;border-collapse:collapse;">`;
    html += `<tr style="background:#f0d6f5"><th style="text-align:left;padding:2px 6px">LHS (被跳的赋值)</th><th style="text-align:left;padding:2px 6px">读不到的源节点</th><th style="text-align:right;padding:2px 6px;width:60px">次数</th></tr>`;
    for (const [lhs, n, cause] of d.top_skipped) {
      const lhsShort = String(lhs).replace('ns=0;s=', '').replace('.HW.', '.').replace(/\.PV$/, '');
      const causeShort = String(cause).replace('ns=0;s=', '').replace('.HW.', '.').replace(/\.PV$/, '');
      html += `<tr style="border-bottom:1px dotted #ecd"><td style="padding:2px 6px"><code>${escH(lhsShort)}</code></td><td style="padding:2px 6px"><code style="color:#a0c">${escH(causeShort)}</code></td><td style="text-align:right;padding:2px 6px;font-weight:bold">${n}</td></tr>`;
    }
    html += `</table></div>`;
  }
  // 写后未生效 (跟 DCS 实际值对比)
  if (d.write_ineffective && d.write_ineffective.length) {
    html += `<h3 style="margin:14px 0 8px;border-bottom:2px solid #c00;padding-bottom:4px;font-family:sans-serif;color:#c00">⚠ 写后未生效 (${d.write_ineffective.length}) — 持续多周期明显不一致</h3>`;
    html += `<div style="background:#fef0f0;padding:8px;font-size:11px">`;
    html += `<div style="color:#666;margin-bottom:6px;font-size:10px">已扣除 NTVDPU 内部写入延迟和模拟量小偏差。常见原因: ① DI 上游被组态驱动 · ② SH 端子被组态覆盖 · ③ 点表类型或量程配置不匹配</div>`;
    html += `<table style="width:100%;border-collapse:collapse;">`;
    html += `<tr style="background:#fdd"><th style="text-align:left;padding:2px 6px">节点</th><th style="text-align:right;padding:2px 6px;width:60px">我们写</th><th style="text-align:right;padding:2px 6px;width:60px">DCS 实际</th><th style="text-align:right;padding:2px 6px;width:60px">持续</th></tr>`;
    for (const it of d.write_ineffective) {
      const w = it.wrote === true ? '1' : it.wrote === false ? '0' : (typeof it.wrote === 'number' ? it.wrote.toFixed(2) : String(it.wrote));
      const a = it.actual === true ? '1' : it.actual === false ? '0' : (typeof it.actual === 'number' ? it.actual.toFixed(2) : String(it.actual));
      const short = it.node.replace('ns=0;s=', '').replace('.HW.', '.').replace(/\.PV$/, '');
      html += `<tr style="border-bottom:1px dotted #fbb"><td style="padding:2px 6px"><code>${escH(short)}</code></td><td style="text-align:right;padding:2px 6px;color:#0a0;font-weight:bold">${w}</td><td style="text-align:right;padding:2px 6px;color:#c00;font-weight:bold">${a}</td><td style="text-align:right;padding:2px 6px;color:#666">${it.streak || 0}周期</td></tr>`;
    }
    html += `</table></div>`;
  }
  // pairs 摘要
  if (d.pairs_summary) {
    html += `<h3 style="margin:14px 0 8px;border-bottom:1px solid #ccc;padding-bottom:4px;font-family:sans-serif">▶ 脚本摘要</h3>`;
    html += '<div style="display:flex;gap:20px">';
    html += '<div><b>LHS 分类:</b><br>';
    for (const [k, v] of Object.entries(d.pairs_summary.lhs_by_type || {})) {
      html += `  ${escH(k)}: ${v}<br>`;
    }
    html += '</div>';
    html += '<div><b>函数使用:</b><br>';
    for (const [k, v] of Object.entries(d.pairs_summary.function_usage || {})) {
      html += `  ${escH(k)}: ${v}<br>`;
    }
    html += '</div></div>';
  }

  // 失败节点 Top
  if (d.top_read_fail && d.top_read_fail.length) {
    html += `<h3 style="margin:14px 0 8px;border-bottom:1px solid #ccc;padding-bottom:4px;font-family:sans-serif">▶ 读失败 Top 20</h3>`;
    html += '<pre style="background:#fef0f0;padding:8px;margin:0;font-size:11px">';
    for (const [node, n] of d.top_read_fail) html += `${String(n).padStart(6)}× ${escH(node)}\n`;
    html += '</pre>';
  }
  if (d.top_write_fail && d.top_write_fail.length) {
    html += `<h3 style="margin:14px 0 8px;border-bottom:1px solid #ccc;padding-bottom:4px;font-family:sans-serif">▶ 写失败 Top 20</h3>`;
    html += '<pre style="background:#fef0f0;padding:8px;margin:0;font-size:11px">';
    for (const [node, n] of d.top_write_fail) html += `${String(n).padStart(6)}× ${escH(node)}\n`;
    html += '</pre>';
  }

  // 日志
  html += `<h3 style="margin:14px 0 8px;border-bottom:1px solid #ccc;padding-bottom:4px;font-family:sans-serif">▶ 最近日志 (${(d.logs || []).length} 条)</h3>`;
  html += '<pre style="background:#fafafa;padding:8px;margin:0;font-size:11px;max-height:280px;overflow-y:auto">';
  for (const e of (d.logs || []).slice().reverse()) {
    html += `[${ts(e.ts)}] ${tag(e.level)} ${escH(e.logger)}: ${escH(e.msg)}\n`;
  }
  html += '</pre>';
  return html;
}

function copyDebug() {
  if (!_lastDebug) return;
  const d = _lastDebug;
  // 纯文本格式, 适合贴到聊天
  let txt = `=== LeDCSSIM 诊断报告 (${new Date().toISOString()}) ===\n\n`;
  txt += `[运行状态]\n`;
  txt += `  running=${d.running}, uptime=${d.uptime_s.toFixed(1)}s, cycle=${d.cycle_count}\n`;
  txt += `  read=${d.read_count}, write=${d.write_count}, pairs=${d.pairs_count}\n`;
  txt += `  opc=${d.opc_url}, dt=${d.dt}s\n`;
  txt += `  last_error: ${d.last_error || '(无)'}\n\n`;
  if (d.pairs_summary) {
    txt += `[脚本摘要]\n`;
    txt += `  LHS:  ${JSON.stringify(d.pairs_summary.lhs_by_type)}\n`;
    txt += `  函数: ${JSON.stringify(d.pairs_summary.function_usage)}\n\n`;
  }
  if (d.top_read_fail && d.top_read_fail.length) {
    txt += `[读失败 Top]\n`;
    for (const [node, n] of d.top_read_fail) txt += `  ${n}× ${node}\n`;
    txt += '\n';
  }
  if (d.top_write_fail && d.top_write_fail.length) {
    txt += `[写失败 Top]\n`;
    for (const [node, n] of d.top_write_fail) txt += `  ${n}× ${node}\n`;
    txt += '\n';
  }
  txt += `[日志 (最近 100 条)]\n`;
  const ts = t => new Date(t * 1000).toISOString().slice(11, 23);
  for (const e of d.logs || []) {
    txt += `  [${ts(e.ts)}] ${e.level} ${e.logger}: ${e.msg}\n`;
  }
  navigator.clipboard.writeText(txt).then(() => {
    setStatus('✓ 诊断报告已复制到剪贴板, 可粘贴', 'ok');
  }, err => {
    setStatus('✗ 复制失败: ' + err, 'err');
  });
}
// F1 打开帮助, Esc 关闭, 监听 Ctrl 状态(给 popup 显示连选模式)
document.addEventListener('keydown', (e) => {
  if (e.key === 'F1') { e.preventDefault(); openHelp(); }
  else if (e.key === 'Escape') {
    if (document.getElementById('helpmodal').style.display === 'block') closeHelp();
    if (document.getElementById('bkmodal').style.display === 'block') closeBackups();
    if (document.getElementById('dbgmodal').style.display === 'block') closeDebug();
    if (document.getElementById('modelmodal').style.display === 'block') closeModelParams();
    if (document.getElementById('iomodal').style.display === 'block') closeIoManager();
    if (document.getElementById('snapmodal').style.display === 'block') closeSnapshot();
  }
  // Ctrl/Shift 按下 — popup hdr 切"连选 ON"
  let changed = false;
  if ((e.key === 'Control' || e.ctrlKey) && !_ctrlDown) { _ctrlDown = true; changed = true; }
  if ((e.key === 'Shift' || e.shiftKey) && !_shiftDown) { _shiftDown = true; changed = true; }
  if (changed && acState.active) renderAC();
});
document.addEventListener('keyup', (e) => {
  let changed = false;
  if (e.key === 'Control' && _ctrlDown) { _ctrlDown = false; changed = true; }
  if (e.key === 'Shift' && _shiftDown) { _shiftDown = false; changed = true; }
  if (changed && acState.active) renderAC();
});
// 窗口失焦时也清掉 Ctrl/Shift 状态 (alt+tab 切走防止 stuck)
window.addEventListener('blur', () => {
  if (_ctrlDown || _shiftDown) {
    _ctrlDown = false; _shiftDown = false;
    if (acState.active) renderAC();
  }
});

async function makeBackup() {
  const r = await fetch('/api/script/backup', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({reason: 'manual'})});
  const d = await r.json();
  setStatus(d.ok ? `✓ ${d.msg}` : `✗ ${d.error}`, d.ok ? 'ok' : 'err');
}

async function openBackups() {
  document.getElementById('bkmodal').style.display = 'block';
  document.getElementById('bklist').innerHTML = '载入中...';
  const r = await fetch('/api/script/backups');
  const d = await r.json();
  const items = d.items || [];
  if (items.length === 0) {
    document.getElementById('bklist').innerHTML =
      '<div style="padding:20px;color:#999;text-align:center">还没有备份</div>';
    return;
  }
  document.getElementById('bklist').innerHTML =
    `<table style="width:100%;border-collapse:collapse;">` +
    `<thead style="background:#f8f8f8;position:sticky;top:0;">
       <tr style="border-bottom:1px solid #ccc;">
         <th style="text-align:left;padding:4px 10px;">时间</th>
         <th style="text-align:right;padding:4px 10px;">大小</th>
         <th style="text-align:left;padding:4px 10px;">文件名</th>
         <th style="text-align:center;padding:4px 10px;">操作</th>
       </tr>
     </thead><tbody>` +
    items.map(it => {
      const reason = (it.name.match(/script_\d+_\d+_(\w+)\.txt/) || [])[1] || '';
      const tag = reason ? `<span style="background:#eee;padding:0 4px;font-size:10px;color:#555;border-radius:2px;margin-left:6px;">${reason}</span>` : '';
      return `<tr style="border-bottom:1px solid #f0f0f0;">
        <td style="padding:3px 10px;font-family:monospace;">${it.mtime}${tag}</td>
        <td style="padding:3px 10px;text-align:right;color:#888;">${it.size} B</td>
        <td style="padding:3px 10px;font-family:monospace;color:#888;font-size:10px;">${it.name}</td>
        <td style="padding:3px 10px;text-align:center;">
          <button onclick="restoreBackup('${it.name}')"
                  style="font-size:11px;padding:2px 8px;cursor:pointer;">↩ 加载</button>
        </td>
      </tr>`;
    }).join('') +
    `</tbody></table>
     <div style="padding:8px 14px;color:#888;font-size:10px;border-top:1px solid #eee;">
       保留最近 ${d.keep} 个。超出自动清理(从旧的开始删)。
     </div>`;
}

function closeBackups() {
  document.getElementById('bkmodal').style.display = 'none';
}

async function restoreBackup(name) {
  if (!confirm(`把备份 ${name} 加载到编辑器?\n` +
               `当前 editor 内容会先打一个 "before-restore" 备份(不会丢)。\n` +
               `加载后不会自动保存,点【保存】才会写入当前工程的 script.txt。`)) return;
  // 1) 加载前: 把 editor 当前内容先备份(防 textarea.value=X 不进 undo 栈)
  const cur = document.getElementById('editor').value;
  if (cur.trim()) {
    await fetch('/api/script/backup', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({content: cur, reason: 'before-restore'})});
  }
  // 2) 取目标备份内容
  const r = await fetch('/api/script/backups/' + encodeURIComponent(name));
  const d = await r.json();
  if (d.error) { alert('加载失败: ' + d.error); return; }
  // 3) 灌入 editor
  document.getElementById('editor').value = d.content || '';
  rebuildDescMap(); scheduleHighlight(); updateLineNums();
  closeBackups();
  setStatus(`✓ 已加载 ${name} — 当前 editor 内容已备份, 反悔可在 📚 找 _before-restore`, 'ok');
}

async function genSample() {
  // 关键: 覆盖前先备份当前 script.txt(用户辛苦写的内容不会丢)
  if (document.getElementById('editor').value.trim()) {
    if (!confirm('当前编辑器有内容,自动生成会覆盖。\n点【确定】将先打一个备份后再生成;点【取消】放弃。')) return;
    await fetch('/api/script/backup', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({reason: 'before-gen'})});
  }
  const r = await fetch('/api/script/generate', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({only_analog: true})});
  const d = await r.json();
  if (d.ok) {
    document.getElementById('editor').value = d.content;
    rebuildDescMap(); scheduleHighlight(); updateLineNums();
    setStatus('✓ 已生成样本 (上一份已打备份, 见 📚 备份历史)', 'ok');
  } else {
    setStatus('✗ 生成失败', 'err');
  }
}

// 实时值缓存 — pollStatus 拉到后存这里, 筛选器变化时调用 renderVals 重渲染
let _valRows = [];   // [{full, short, dpu, code, desc, val, role}]

async function reloadSymbols() {
  setStatus('刷新点表中...', '');
  try {
    const r = await fetch('/api/script/symbols/reload', {method: 'POST'});
    const d = await r.json();
    symbols = d.items || [];
    rebuildSymbolsDescMap();
    setStatus(`✓ 点表已重载: ${d.count} 个点`, 'ok');
  } catch (e) {
    setStatus(`✗ 刷新失败: ${e}`, 'err');
  }
}

async function syncFromOPC() {
  if (!confirm('从 NTVDPU 实际浏览点表(连接 opc.tcp://localhost:9440)?\nCSV 已有的点保留描述/KKS,只补 OPC 里有但 CSV 没有的新点。')) return;
  setStatus('从 OPC 浏览中... (10-30秒)', 'run');
  try {
    const r = await fetch('/api/script/symbols/from_opc', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})});
    const d = await r.json();
    if (!d.ok) { setStatus(`✗ ${d.error}`, 'err'); return; }
    // 再拉一次 symbols 同步前端 (后端已合并到 _SYMBOLS_CACHE)
    const r2 = await fetch('/api/script/symbols');
    const d2 = await r2.json();
    symbols = d2.items || [];
    rebuildSymbolsDescMap();
    setStatus(`✓ ${d.msg}`, 'ok');
  } catch (e) {
    setStatus(`✗ OPC 浏览失败: ${e}`, 'err');
  }
}

// 停止时筛选框变了要强制重渲一次, 否则界面不响应 (inline onchange/oninput 调 renderValsForced)
let _forceVals = false;
function renderValsForced() { _forceVals = true; renderVals(); }

// 检查用户是否正在该 DOM 区域选中文字 — 是的话, 跳过本次刷新, 不打扰复制
function _hasActiveSelectionIn(el) {
  if (!el) return false;
  const sel = window.getSelection ? window.getSelection() : null;
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
  try {
    const r = sel.getRangeAt(0);
    if (r.toString().length === 0) return false;
    return el.contains(r.startContainer) || el.contains(r.endContainer);
  } catch(e) { return false; }
}

function renderVals() {
  // OPC 循环没在跑 → 数据冻结, 没必要重写 HTML (省 CPU + 不破坏选中)
  // 但筛选条件变了要重渲 (用 _forceVals 标记)
  if (_lastStatus && _lastStatus.running === false && !_forceVals) return;
  _forceVals = false;
  // 用户在面板里有选中文字 → 这一次别重写 HTML, 否则选中会被冲掉无法复制
  const valBox = document.querySelector('.values-panel') || document.getElementById('valTbl')?.parentElement;
  if (_hasActiveSelectionIn(valBox)) return;
  const dpuSel = document.getElementById('fltDpu').value;
  const codeSel = document.getElementById('fltCode').value;
  const roleSel = document.getElementById('fltRole').value;
  const kw = (document.getElementById('fltKw').value || '').toLowerCase().trim();

  function _isDiff(a, b) {
    if (a === null || b === null || a === undefined || b === undefined) return false;
    const norm = x => (x === true ? 1 : x === false ? 0 : x);
    const na = norm(a), nb = norm(b);
    if (typeof na === 'number' && typeof nb === 'number') return Math.abs(na - nb) > 0.01;
    return String(na) !== String(nb);
  }
  // 分组 → 多 code 集合 (筛选 "自定义模拟量" = 任一 SH 段端子类型)
  // 自定义开关量目前为空集; 后端有开关类组态块时往 _SWITCH 数组里加 (如 LOGIC/RS/SR 等)
  const CODE_GROUPS = {
    _ANALOG: ['IN', 'OUT', 'PV'],
    _SWITCH: [],
  };
  const filtered = _valRows.filter(r => {
    if (dpuSel && r.dpu !== dpuSel) return false;
    if (codeSel) {
      const codes = CODE_GROUPS[codeSel];
      if (codes) { if (!codes.includes(r.code)) return false; }
      else if (r.code !== codeSel) return false;
    }
    if (roleSel === 'diff') {
      if (!_isDiff(r.writeVal, r.readVal)) return false;
    } else if (roleSel && r.role !== roleSel) {
      return false;
    }
    if (kw && !(r.desc.toLowerCase().includes(kw) || r.short.toLowerCase().includes(kw))) return false;
    return true;
  });

  const cnt = document.getElementById('valsCount');
  cnt.textContent = filtered.length === _valRows.length
    ? `${filtered.length} 项`
    : `${filtered.length} / ${_valRows.length} 项`;

  const box = document.getElementById('vals');
  if (filtered.length === 0) {
    box.innerHTML = '<div style="color:#999;padding:6px">无匹配</div>';
    return;
  }
  const shown = filtered.slice(0, 200);
  // 统一格式: 布尔(true/false) 和小整数 0/1 一律显示 "0" / "1", 其他数字保留 2 位小数
  function fmtVal(v) {
    if (v === null || v === undefined) return '';
    if (v === true)  return '1';
    if (v === false) return '0';
    if (typeof v === 'number') {
      return Number.isInteger(v) ? String(v) : v.toFixed(2);
    }
    return String(v);
  }
  // 差异判断: 归一到 String 后比 (true=1, false=0, 数字差>0.01 算不同)
  function isDiff(a, b) {
    if (a === null || b === null || a === undefined || b === undefined) return false;
    const norm = x => (x === true ? 1 : x === false ? 0 : x);
    const na = norm(a), nb = norm(b);
    if (typeof na === 'number' && typeof nb === 'number') return Math.abs(na - nb) > 0.01;
    return String(na) !== String(nb);
  }
  box.innerHTML =
    '<table style="width:100%;border-collapse:collapse;font-size:11px;">' +
    '<thead><tr style="background:#f5f5f5;border-bottom:1px solid #ccc;">' +
    '<th style="text-align:left;padding:2px 6px;">tag</th>' +
    '<th style="text-align:right;padding:2px 6px;width:55px;">写入</th>' +
    '<th style="text-align:right;padding:2px 6px;width:55px;">读取</th>' +
    '</tr></thead><tbody>' +
    shown.map(r => {
      const wTxt = fmtVal(r.writeVal);
      const rTxt = fmtVal(r.readVal);
      const diff = isDiff(r.writeVal, r.readVal);
      // 差异行:整行淡红底,提示"写了但实际不一致"
      const rowBg = diff ? 'background:#fef0f0' : '';
      // $var 行加 ✏ 按钮: 改描述 → 后端同步到脚本所有出现位置
      const isVar = r.short.startsWith('$');
      const editBtn = isVar
        ? `<span onclick="editVarDesc('${r.short.replace(/'/g,"\\'")}', '${(r.desc||'').replace(/'/g,"\\'")}')"
                style="cursor:pointer;color:#06a;margin-left:6px;font-size:10px;user-select:none"
                title="✏ 改 ${r.short} 描述 (统一生效到脚本里所有出现位置)">✏</span>`
        : '';
      return `<tr style="border-bottom:1px dotted #eee;${rowBg}">
        <td style="padding:1px 6px;">
          <code style="font-size:10px;color:#048">${r.short}</code>
          ${r.desc ? `<span style="color:#666;font-size:10px;margin-left:4px">${r.desc}</span>` : ''}
          ${editBtn}
        </td>
        <td style="padding:1px 6px;text-align:right;font-weight:bold;color:${wTxt?'#0a0':'#ccc'};">${wTxt || '—'}</td>
        <td style="padding:1px 6px;text-align:right;font-weight:bold;color:${rTxt?'#06a':'#ccc'};">${rTxt || '—'}</td>
      </tr>`;
    }).join('') +
    '</tbody></table>' +
    (filtered.length > 200 ? `<div style="color:#999;padding:4px 6px;font-size:10px">... 还有 ${filtered.length - 200} 项,加筛选缩小范围</div>` : '');
}

async function editVarDesc(varName, currentDesc) {
  const v = prompt(`修改 ${varName} 的描述\n` +
                   `(会同步到脚本里所有出现位置: LHS + 所有 RHS 引用)\n\n` +
                   `禁用字符 ( ) # 换行 会自动替换`,
                   currentDesc || '');
  if (v === null) return;                       // 用户取消
  if (v.trim() === (currentDesc || '').trim()) return;  // 没改
  const r = await fetch('/api/script/var/rename_desc', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({var: varName, new_desc: v.trim()})
  });
  const d = await r.json();
  if (!d.ok) { setStatus('✗ ' + d.error, 'err'); return; }
  // 重新加载脚本到编辑器
  await loadScript();
  rebuildDescMap();
  updateLineNums();
  scheduleHighlight();
  validateScript();
  setStatus(`✏ ${d.msg}`, 'ok');
  // 立刻刷一次实时值面板, 让新描述马上显示
  pollStatus();
}

function refillDpuFilter(dpus) {
  const sel = document.getElementById('fltDpu');
  const cur = sel.value;
  // 已有的选项(除 "全部")的 value 集合
  const exist = new Set(Array.from(sel.options).map(o => o.value));
  for (const d of dpus) {
    if (!exist.has(d)) sel.add(new Option(d, d));
  }
  if (cur) sel.value = cur;
}

async function pollStatus() {
  try {
    const r = await fetch('/api/script/status');
    const s = await r.json();
    _lastStatus = s;   // 缓存给悬停 tooltip 用 (零接口/零延迟)
    let html;
    if (s.running) {
      const dot = s.last_error ? '<span class="dot err"></span>' : '<span class="dot run"></span>';
      // 负荷颜色 (近 20 周期平均)
      const lp = s.load_pct;
      let lcolor = '#060';  // 绿
      if (lp > 80) lcolor = '#c00';
      else if (lp > 50) lcolor = '#c80';
      // 负荷进度条
      const barWidth = Math.min(100, lp);
      const bar = `<span style="display:inline-block;vertical-align:middle;width:80px;height:8px;background:#eee;border:1px solid #aaa;margin:0 4px;">` +
                  `<span style="display:block;height:100%;width:${barWidth}%;background:${lcolor};"></span></span>`;
      // 健康度 badge: 静默跳过 / 写后未生效 / 写失败 / 读失败
      const warns = [];
      if (s.skipped_pairs > 0)
        warns.push(`<span onclick="openDebug()" style="cursor:pointer;background:#a0c;color:#fff;padding:1px 6px;border-radius:2px;font-weight:bold;">⛔ ${s.skipped_pairs} 对跳过 (源读不到)</span>`);
      if (s.write_ineffective > 0)
        warns.push(`<span onclick="openDebug()" style="cursor:pointer;background:#c00;color:#fff;padding:1px 6px;border-radius:2px;font-weight:bold;">⚠ 写后未生效 ${s.write_ineffective}</span>`);
      if (s.write_fail_nodes > 0)
        warns.push(`<span onclick="openDebug()" style="cursor:pointer;background:#c60;color:#fff;padding:1px 6px;border-radius:2px;" title="累计 ${s.write_fail_total} 次">写失败 ${s.write_fail_nodes} 节点</span>`);
      if (s.read_fail_nodes > 0)
        warns.push(`<span onclick="openDebug()" style="cursor:pointer;background:#888;color:#fff;padding:1px 6px;border-radius:2px;" title="累计 ${s.read_fail_total} 次">读失败 ${s.read_fail_nodes} 节点</span>`);
      const warnHtml = warns.length ? '  ' + warns.join(' ') : '';
      html = `${dot} <span class="run">运行中</span>  ` +
             `周期 <b>${s.cycle_count}</b> · 读 <b>${s.read_count}</b> · 写 <b>${s.write_count}</b>  ` +
             `已运行 ${s.uptime_s.toFixed(1)}s · ${s.pairs_count} 对${warnHtml}` +
             `\n通讯负荷 ${bar}<b style="color:${lcolor}">${lp.toFixed(1)}%</b>` +
             `  (周期实际 <b>${s.avg_cycle_ms}</b>ms / 设定 ${s.dt_ms}ms · 读 ${s.avg_read_ms}ms · 写 ${s.avg_write_ms}ms)`;
      if (s.last_error) html += `\n<span class="err">最近错: ${s.last_error}</span>`;
    } else {
      const cls = s.last_error ? 'err' : '';
      html = `<span class="dot"></span> 未运行` +
             (s.cycle_count > 0 ? ` (上次跑了 ${s.cycle_count} 周期, 末次负荷 ${s.load_pct}%)` : '');
      if (s.last_error) html += `\n<span class="err">最近错: ${s.last_error}</span>`;
    }
    // 错误信息 sticky 期间不覆盖 status 区域 (其它 panel 照常更新)
    // 用户正在 status 里选中文字, 也别重写, 否则复制不动
    const statusEl = document.getElementById('status');
    if (Date.now() >= _stickyErrUntil && !_hasActiveSelectionIn(statusEl)) {
      statusEl.innerHTML = html;
    }
    // 实时值 — 合并 last_values(写, LHS) + last_read(读, RHS 源)
    const written = s.last_values || {};
    const readVals = s.last_read || {};
    const rows = [];
    const allKeys = new Set([...Object.keys(written), ...Object.keys(readVals)]);
    const dpus = new Set();
    for (const k of allKeys) {
      // 解析三种节点:
      //   1) $tmp_var                              — 中间变量
      //   2) ns=0;s=DPU3013.HW.AI010502.PV         — HW 硬件单段
      //   3) ns=0;s=DPU3013.SH0500.PRO21120.IN     — SH 组态段
      let dpu, code, shortLabel, m;
      if (k.startsWith('$')) {
        dpu = '$中间'; code = 'VAR'; shortLabel = k;
      } else if ((m = k.match(/^ns=0;s=([A-Z]+\d+)\.HW\.([A-Z]+)(\d+)\.PV$/))) {
        dpu = m[1]; code = m[2]; shortLabel = `${dpu}.${m[2]}${m[3]}`;
      } else if ((m = k.match(/^ns=0;s=([A-Z]+\d+)\.(SH\d+\.[A-Z][A-Z0-9_]*)\.([A-Z][A-Z0-9_]*)$/))) {
        // 块名允许纯字母 (PROYR / AALMZML) / 带下划线, 跟后端 app.py:1089 同步放宽
        dpu = m[1]; code = m[3]; shortLabel = `${dpu}.${m[2]}.${m[3]}`;
      } else {
        continue;
      }
      dpus.add(dpu);
      const writeVal = (k in written) ? written[k] : null;
      const readVal  = (k in readVals) ? readVals[k] : null;
      // role: 同时有写读 = "对比",仅写 = "写",仅读 = "读"
      const role = (writeVal !== null && readVal !== null) ? '对比'
                 : (writeVal !== null) ? '写' : '读';
      rows.push({
        full: k, short: shortLabel, dpu, code,
        desc: tagDescMap[k] || symbolsDescMap[k] || '',
        writeVal, readVal, role,
      });
    }
    rows.sort((a, b) => a.short.localeCompare(b.short));
    _valRows = rows;
    refillDpuFilter([...dpus].sort());

    if (rows.length === 0) {
      document.getElementById('vals').innerHTML =
        `<div style="color:#999;padding:6px">${s.running ? '等待第一次读/写...' : '未运行'}</div>`;
      document.getElementById('valsCount').textContent = '';
    } else {
      renderVals();
    }
  } catch(e) {}
}

// ===== 自动补全 =====
let symbols = [];
let acState = { active: false, items: [], sel: 0, anchor: 0, page: 0, pageSize: 12 };
let _ctrlDown = false, _shiftDown = false;

// 从脚本里扫所有 $xxx 中间变量,作为补全符号(去重)
function extractIntermediates(text) {
  const seen = new Set();
  const re = /\$[A-Za-z_]\w*/g;
  let m;
  while ((m = re.exec(text || '')) !== null) seen.add(m[0]);
  return [...seen].map(name => ({
    label: name,
    desc: '(中间变量)',
    kks: '',
    code: 'VAR',
  }));
}

async function loadSymbols() {
  try {
    const r = await fetch('/api/script/symbols');
    const d = await r.json();
    symbols = d.items || [];
    rebuildSymbolsDescMap();
  } catch(e) { console.warn('symbols 加载失败', e); }
}

function escHtml(s) {
  return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function hl(s, kw) {
  if (!kw) return escHtml(s);
  const lo = s.toLowerCase(), kwlo = kw.toLowerCase();
  const i = lo.indexOf(kwlo);
  if (i < 0) return escHtml(s);
  return escHtml(s.slice(0,i)) + '<mark>' + escHtml(s.slice(i, i+kw.length)) + '</mark>' + escHtml(s.slice(i+kw.length));
}

function hideAC() {
  document.getElementById('acpopup').style.display = 'none';
  acState.active = false;
}

// 模糊匹配: 优先级 includes > 空格分 token (全包含) > 子序列(按字符顺序出现)
// 返回排序后的 matches (最多 50)
function fuzzyMatch(symbols, kw) {
  const k = kw.toLowerCase();
  const tokens = k.split(/[\s]+/).filter(Boolean);

  // 子序列匹配: pattern 的每个字符在 text 中按顺序出现
  function subseq(text, pat) {
    let i = 0;
    for (let j = 0; j < text.length && i < pat.length; j++) {
      if (text[j] === pat[i]) i++;
    }
    return i === pat.length;
  }

  // 所有字符都出现(无序兜底,容忍动词位置不一致)
  function allCharsIn(text, pat) {
    for (const c of pat) { if (!text.includes(c)) return false; }
    return true;
  }

  // 单字段评分
  function fieldScore(text, kwlo) {
    if (!text) return 0;
    const t = text.toLowerCase();
    if (t === kwlo) return 200;
    if (t.startsWith(kwlo)) return 150;
    if (t.includes(kwlo)) return 100;
    // 空格 token: 都包含算 70
    if (tokens.length > 1 && tokens.every(tk => t.includes(tk))) return 70;
    // 子序列(顺序): 50 — 适合"A一次风机跳闸"这种描述
    if (subseq(t, kwlo)) return 50;
    // 兜底: 所有字符都出现(无序) — 适合"停A给煤机"这种动词前置
    if (allCharsIn(t, kwlo)) return 25;
    return 0;
  }

  const scored = [];
  for (const s of symbols) {
    const sLab = fieldScore(s.label, k);
    const sDsc = fieldScore(s.desc || '', k);
    const sKks = fieldScore(s.kks || '', k);
    // 综合: 取最高 + 同时多字段命中加分
    let sc = Math.max(sLab, sDsc * 1.0, sKks * 0.6);
    if (sDsc > 0 && sLab > 0) sc += 10;  // 描述+短码都命中, 加分
    // 短描述加权 (越短越精确)
    if (sDsc >= 100 && s.desc && s.desc.length <= 12) sc += 15;
    if (sc > 0) scored.push([sc, s]);
  }
  scored.sort((a, b) => b[0] - a[0]);
  return scored.slice(0, 300).map(x => x[1]);   // 最多 300, 配合分页
}

function updateAC() {
  const ed = document.getElementById('editor');
  const pos = ed.selectionStart;
  const before = ed.value.slice(0, pos);
  // 触发: @后面跟非空白/非括号/非等号(可含中文/英文/数字)
  const m = before.match(/@([^\s@()=]*)$/);
  if (!m) { hideAC(); return; }
  const kw = m[1];
  // 把脚本里出现的中间变量加入符号池
  const varSyms = extractIntermediates(ed.value);
  const pool = symbols.concat(varSyms);
  let matches;
  if (kw.length === 0) {
    matches = pool.slice(0, 30);
  } else {
    matches = fuzzyMatch(pool, kw);
  }
  if (matches.length === 0) { hideAC(); return; }
  acState.items = matches;
  acState.sel = 0;
  acState.page = 0;
  acState.anchor = pos - m[0].length;  // @ 的位置
  acState.kw = kw;
  renderAC();
  positionAC();
}

function renderAC() {
  const pop = document.getElementById('acpopup');
  const kw = acState.kw || '';
  const total = acState.items.length;
  const ps = acState.pageSize;
  const totalPages = Math.max(1, Math.ceil(total / ps));
  // sel 同步到对应页
  acState.page = Math.min(Math.max(0, Math.floor(acState.sel / ps)), totalPages - 1);
  const startIdx = acState.page * ps;
  const endIdx = Math.min(startIdx + ps, total);
  const pageItems = acState.items.slice(startIdx, endIdx);

  const modeTag = (_ctrlDown || _shiftDown)
    ? `<span style="background:#0a0;color:#fff;padding:1px 6px;margin-right:4px;border-radius:2px">连选 ON</span>`
    : `<span style="color:#888">单选模式</span>`;
  const hdrBg = (_ctrlDown || _shiftDown) ? 'background:#063' : 'background:#111';
  const hdr = `<div class="ac-hdr" style="${hdrBg}">
    ${modeTag} 共 ${total} 项 · 第 ${acState.page+1}/${totalPages} 页 ·
    Ctrl/Shift + Enter / 点击 = 连选(<b>保留搜索词</b>, 改词请直接编辑后缀)
    <span style="float:right">
      <button type="button" class="ac-pgbtn" data-act="prev" ${acState.page<=0?'disabled':''}>◀</button>
      <button type="button" class="ac-pgbtn" data-act="next" ${acState.page>=totalPages-1?'disabled':''}>▶</button>
    </span>
  </div>`;

  const rows = pageItems.map((it, j) => {
    const globalIdx = startIdx + j;
    return `<div class="ac-item ${globalIdx===acState.sel?'sel':''}" data-i="${globalIdx}">
      <span class="ac-label">${hl(it.label, kw)}</span>
      <span class="ac-code">${it.code}</span>
      <span class="ac-desc">${hl(it.desc||'(无描述)', kw)}</span>
      <span class="ac-kks">${hl(it.kks||'', kw)}</span>
    </div>`;
  }).join('');

  pop.innerHTML = hdr + rows;
  pop.style.display = 'block';
  acState.active = true;

  pop.querySelectorAll('.ac-item').forEach(el => {
    el.onmousedown = (e) => { e.preventDefault();
      acState.sel = +el.dataset.i;
      // Ctrl / Shift + 左键 = 连选(同 Ctrl/Shift + Enter)
      insertAC({continue: e.ctrlKey || e.shiftKey});
    };
    el.onmouseenter = () => {
      acState.sel = +el.dataset.i;
      pop.querySelectorAll('.ac-item').forEach(e2 =>
        e2.classList.toggle('sel', +e2.dataset.i === acState.sel));
    };
  });
  pop.querySelectorAll('.ac-pgbtn').forEach(b => {
    b.onmousedown = (e) => { e.preventDefault();
      const act = b.dataset.act;
      if (act === 'prev' && acState.page > 0) {
        acState.page--; acState.sel = acState.page * ps;
      } else if (act === 'next' && acState.page < totalPages - 1) {
        acState.page++; acState.sel = acState.page * ps;
      }
      renderAC();
    };
  });
  // 滚动当前选中可见(同页内)
  const sel = pop.querySelector('.ac-item.sel');
  if (sel) sel.scrollIntoView({block: 'nearest'});
}

function positionAC() {
  // 简单粗暴: textarea 左上角偏移 (无法精确算光标像素位置, 但够用)
  const ed = document.getElementById('editor');
  const rect = ed.getBoundingClientRect();
  const pop = document.getElementById('acpopup');
  pop.style.left = (rect.left + 40) + 'px';
  pop.style.top  = (rect.top + 80) + 'px';
}

function insertAC(opts) {
  opts = opts || {};
  if (!acState.active || !acState.items.length) return;
  const it = acState.items[acState.sel];
  const ed = document.getElementById('editor');
  ed.focus();
  const pos = ed.selectionStart;
  // 关键: 每次根据当前 textarea 重新算 anchor — 不信任过期的 acState.anchor
  // (debounce 60ms 内连续输字会让缓存的 anchor 过期, 导致替换错位)
  const beforeStr = ed.value.slice(0, pos);
  const m = beforeStr.match(/@([^\s@()=]*)$/);
  if (!m) { hideAC(); return; }   // @kw 不在光标前, 没法插入
  const anchor = pos - m[0].length;

  const before = ed.value.slice(0, anchor);
  const after = ed.value.slice(pos);
  const inserted = it.desc ? `${it.label}(${it.desc})` : it.label;
  // 连选时保留上次关键字, 光标落在 kw 末尾
  // 用户手动删除/改写后才切换搜索词
  const kw = m[1] || '';
  const tail = opts.continue ? `, @${kw}` : '';
  ed.value = before + inserted + tail + after;
  const np = before.length + inserted.length + tail.length;
  ed.setSelectionRange(np, np);
  if (opts.continue) {
    updateAC();   // updateAC 内部根据 ed.selectionStart 自动重算 anchor
  } else {
    hideAC();
  }
  updateLineNums();
  scheduleHighlight();
}

// ===== 悬停看变量实时值 =====
// 设计:
//   - 数据: 1Hz pollStatus 已经把 last_values/last_read 拉到前端 → 悬停时纯 Map 查
//   - 探测: 高亮层里每个 token (hl-var/hl-tag) 都有 data-token 属性, mousemove
//           时临时关 textarea 的 pointer-events, 用 elementFromPoint 直接拿那个
//           span. 浏览器替我处理换行 / CJK / tab / 滚动 / padding, 永远不会偏.
let _lastStatus = null;
let _hoverTip = null;
let _hoverTimer = null;

function _findTokenAt(ed, e) {
  // 临时屏蔽 textarea, 让 hl-layer 里有 pointer-events:auto 的 [data-token] span 露出来
  const orig = ed.style.pointerEvents;
  ed.style.pointerEvents = 'none';
  let target;
  try {
    target = document.elementFromPoint(e.clientX, e.clientY);
  } finally {
    ed.style.pointerEvents = orig;
  }
  if (target && target.dataset && target.dataset.token) return target.dataset.token;
  return null;
}

// 短码 → OPC 完整节点 (跟 backend short_to_full 对齐)
function _shortToFull(short) {
  if (short.startsWith('$')) return short;
  const parts = short.split('.');
  if (parts.length === 2) return `ns=0;s=${parts[0]}.HW.${parts[1]}.PV`;  // HW 单段
  return `ns=0;s=${short}`;  // SH 多段
}

function _formatVal(v) {
  if (v === null || v === undefined) return '<i style="color:#888">未读到</i>';
  if (typeof v === 'boolean') return v ? '<b style="color:#0a0">TRUE</b>' : '<b style="color:#c33">FALSE</b>';
  if (typeof v === 'number') return `<b style="color:#06a">${v.toFixed(3)}</b>`;
  return String(v);
}

function _lookupValue(token) {
  if (!_lastStatus) return { found: false, html: '<i style="color:#888">尚未运行 / 无数据</i>' };
  const lv = _lastStatus.last_values || {};
  const lr = _lastStatus.last_read   || {};
  if (token.startsWith('$')) {
    // $var 的值实际上是写到 last_values 里 (key 就是 $name), 不在 intermediates
    if (token in lv) return { found: true,
        html: `${_formatVal(lv[token])} <span style="color:#888">(中间变量)</span>` };
    return { found: false,
        html: '<i style="color:#888">未求值 (本周期上游断了 / 还没赋值)</i>' };
  }
  const full = _shortToFull(token);
  const written = lv[full];
  const read    = lr[full];
  const parts = [];
  if (written !== undefined) parts.push(`写: ${_formatVal(written)}`);
  if (read    !== undefined) parts.push(`读: ${_formatVal(read)}`);
  if (parts.length === 0) return { found: false,
      html: '<i style="color:#888">该点未在脚本中, 或本周期未读/写</i>' };
  return { found: true, html: parts.join(' &nbsp; ') };
}

function _showTip(e, html, token) {
  if (!_hoverTip) {
    _hoverTip = document.createElement('div');
    _hoverTip.id = 'varTip';
    _hoverTip.style.cssText = 'position:fixed;z-index:9999;background:#222;color:#fff;' +
      'padding:6px 10px;font-family:"Consolas",monospace;font-size:11px;border-radius:3px;' +
      'box-shadow:0 2px 8px rgba(0,0,0,0.4);pointer-events:none;max-width:480px;' +
      'line-height:1.5;white-space:nowrap';
    document.body.appendChild(_hoverTip);
  }
  _hoverTip.innerHTML = `<span style="color:#fc6">${token}</span> = ${html}`;
  _hoverTip.style.display = 'block';
  // 放鼠标右下 16px, 避免遮住光标
  let x = e.clientX + 16, y = e.clientY + 16;
  // 防止跑出右边/下边
  const rect = _hoverTip.getBoundingClientRect();
  if (x + rect.width  > window.innerWidth)  x = window.innerWidth  - rect.width  - 8;
  if (y + rect.height > window.innerHeight) y = window.innerHeight - rect.height - 8;
  _hoverTip.style.left = x + 'px';
  _hoverTip.style.top  = y + 'px';
}
function _hideTip() {
  if (_hoverTip) _hoverTip.style.display = 'none';
}

function _bindHover() {
  const ed = document.getElementById('editor');
  if (!ed) return;
  // 缓存最后一次的鼠标坐标 + token, 鼠标几乎没动就不重查
  let _lastX = -1, _lastY = -1, _lastToken = null;
  ed.addEventListener('mousemove', (e) => {
    // 鼠标在同一格内反复触发, 不重做
    if (Math.abs(e.clientX - _lastX) < 3 && Math.abs(e.clientY - _lastY) < 3) return;
    _lastX = e.clientX; _lastY = e.clientY;
    if (_hoverTimer) clearTimeout(_hoverTimer);
    _hoverTimer = setTimeout(() => {
      _hoverTimer = null;
      const token = _findTokenAt(ed, e);
      if (!token) {
        _lastToken = null;
        _hideTip();
        return;
      }
      // 同一 token 反复悬停, 已显示就别重渲
      if (token === _lastToken && _hoverTip && _hoverTip.style.display === 'block') {
        _showTip(e, _lookupValue(token).html, token);   // 只更新位置 + 值
        return;
      }
      _lastToken = token;
      const { html } = _lookupValue(token);
      _showTip(e, html, token);
    }, 150);
  });
  ed.addEventListener('mouseleave', () => {
    if (_hoverTimer) { clearTimeout(_hoverTimer); _hoverTimer = null; }
    _lastToken = null;
    _hideTip();
  });
  ed.addEventListener('scroll', () => { _lastToken = null; _hideTip(); }, { passive: true });
  ed.addEventListener('keydown', () => { _lastToken = null; _hideTip(); });
}

(function bindAC() {
  const ed = document.getElementById('editor');
  // 中文输入法 (IME) composition 期间, input 事件值是拼音,不要 fuzzy
  let composing = false;
  ed.addEventListener('compositionstart', () => { composing = true; });
  ed.addEventListener('compositionend',   () => { composing = false; scheduleAC(); scheduleLineNums(); scheduleHighlight(); markValidateStale(); });
  ed.addEventListener('input',  (e) => {
    if (composing) return;
    scheduleAC();          // fuzzy 50ms 后
    scheduleLineNums();    // 行号+光标 80ms 后
    scheduleHighlight();   // 高亮 80ms 后
    markValidateStale();   // 校验徽章变灰 "未校验 - 保存后看", 不发后端
    // 不再 scheduleValidate() — 整脚本逐行 parse + HTTP 在大脚本上明显卡顿,
    // 改为 [保存] / [运行] 时统一校验 (用户主动触发, 类似编译)
  });
  // scroll 事件高频: 行号同步; 大脚本高亮按当前窗口换片, 窗口内滚动只同步 scrollTop
  ed.addEventListener('scroll', () => {
    syncLineNumsScroll();
    runHighlight();
  }, { passive: true });
  ed.addEventListener('click',  () => { setTimeout(updateAC, 0); updateCursorPos(); });
  ed.addEventListener('keyup',  (e) => {
    // 方向键/Home/End/PgUp/PgDn 改变光标 — 只在补全未激活时更新
    if (!acState.active && ['ArrowUp','ArrowDown','ArrowLeft','ArrowRight','Home','End','PageUp','PageDown'].includes(e.key)) {
      updateCursorPos();
    }
  });
  // Ctrl+G 跳行 / Ctrl+/ 注释切换 / Tab 缩进
  ed.addEventListener('keydown', (e) => {
    if (e.ctrlKey && e.key.toLowerCase() === 'g') { e.preventDefault(); gotoLine(); return; }
    if (e.ctrlKey && e.key === '/') { e.preventDefault(); toggleComment(); return; }
    if (e.key === 'Tab' && !e.shiftKey && !acState.active) {
      e.preventDefault();
      const s = ed.selectionStart, en = ed.selectionEnd;
      // 单光标插 2 空格;选区跨行整体缩进
      if (s === en && ed.value.slice(s).indexOf('\n') !== ed.value.length - s) {
        const block = ed.value.slice(s, en);
        if (!block.includes('\n')) {
          ed.value = ed.value.slice(0, s) + '  ' + ed.value.slice(en);
          ed.setSelectionRange(s + 2, s + 2);
          updateLineNums();
          return;
        }
      }
      indentSel(false);
      return;
    }
    if (e.key === 'Tab' && e.shiftKey && !acState.active) {
      e.preventDefault();
      indentSel(true);   // shift+Tab 反缩进
    }
  });
  ed.addEventListener('keydown', (e) => {
    // IME 选字期间所有方向键/Enter 都让输入法处理
    if (e.isComposing || e.keyCode === 229 || composing) return;
    if (!acState.active) return;
    const N = acState.items.length, ps = acState.pageSize;
    if (e.key === 'ArrowDown') { e.preventDefault();
      acState.sel = (acState.sel + 1) % N; renderAC(); }
    else if (e.key === 'ArrowUp') { e.preventDefault();
      acState.sel = (acState.sel - 1 + N) % N; renderAC(); }
    else if (e.key === 'PageDown') { e.preventDefault();
      acState.sel = Math.min(N - 1, acState.sel + ps); renderAC(); }
    else if (e.key === 'PageUp') { e.preventDefault();
      acState.sel = Math.max(0, acState.sel - ps); renderAC(); }
    else if (e.key === 'Home' && e.ctrlKey) { e.preventDefault();
      acState.sel = 0; renderAC(); }
    else if (e.key === 'End' && e.ctrlKey) { e.preventDefault();
      acState.sel = N - 1; renderAC(); }
    else if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault();
      // 连选: Ctrl 或 Shift 修饰键
      // 注意: Ctrl+Tab 会被浏览器拦截(切标签页), 用 Ctrl+Enter / Shift+Enter / Shift+Tab 代替
      insertAC({continue: e.ctrlKey || e.shiftKey});
    }
    else if (e.key === 'Escape') { e.preventDefault(); hideAC(); }
  });
  ed.addEventListener('blur', () => setTimeout(() => {
    // 失焦后 150ms 检查: 如果焦点又回到 textarea (连选场景), 不关 popup
    if (document.activeElement === ed) return;
    hideAC();
  }, 150));
})();

function _gotoLine(lineNo) {
  const ed = document.getElementById('editor');
  const lines = (ed.value || '').split('\n');
  let off = 0;
  for (let i = 0; i < lineNo - 1; i++) off += lines[i].length + 1;
  ed.focus();
  ed.setSelectionRange(off, off + (lines[lineNo - 1] || '').length);
}
function gotoFirstErr() {
  if (!_errLines.size) return;
  _gotoLine(Math.min(...[..._errLines.keys()]));
}
function gotoFirstWarn() {
  if (!_warnLines.size) return;
  _gotoLine(Math.min(...[..._warnLines.keys()]));
}

loadScript().then(() => { updateLineNums(); runHighlight(); validateScript(); });
loadSymbols();
refreshEndpoint();
refreshProbe();
_bindHover();
setInterval(pollStatus, 1000);
pollStatus();
