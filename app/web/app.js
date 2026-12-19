'use strict';
/* ShadowINT client — queue, results, graph, lab. Real numbers only. */

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];

const S = {
  tab: 'run', mode: 'auto',
  jobs: new Map(), status: null,
  resJid: null, resJob: null,
  graphBuilt: false, nodeSel: null,
  lab: [], labSel: new Set(), selecting: false, labCur: null,
  labKind: 'orig',
};
let cy = null, ws = null, wsRetry = 800, renderPending = false;

const KIND_TAG = {domain: 'DOM', user: 'USR', email: 'EML', ip: 'IP', image: 'IMG'};
const DEEPER_TYPES = new Set(['Domain', 'Subdomain', 'Handle', 'Email', 'IPv4', 'IPv6']);

function toast(msg, cls) {
  const t = $('#toast');
  t.textContent = msg; t.className = cls || ''; t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => { t.hidden = true; }, 3000);
}
async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let d = '';
    try { d = (await r.json()).detail || ''; } catch (e) { /* noop */ }
    throw new Error(d || `HTTP ${r.status}`);
  }
  return r.json();
}
const post = (p, b) => api(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})});

function fmtDur(sec) {
  sec = Math.max(0, Math.floor(sec));
  if (sec < 60) return sec + 's';
  if (sec < 3600) return Math.floor(sec / 60) + 'm' + String(sec % 60).padStart(2, '0') + 's';
  return Math.floor(sec / 3600) + 'h' + String(Math.floor(sec % 3600 / 60)).padStart(2, '0') + 'm';
}
function jobElapsed(j) {
  if (j.t0 == null) return '';
  const end = j.t1 || (Date.now() / 1000);
  return fmtDur(end - j.t0);
}
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}
function download(url, name) {
  fetch(url).then(r => r.blob()).then(b => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(b); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }).catch(() => toast('export failed', 'error'));
}

/* ---------------- websocket ---------------- */
function wsConnect() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => { wsRetry = 800; };
  ws.onmessage = ev => { try { onMsg(JSON.parse(ev.data)); } catch (e) { /* noop */ } };
  ws.onclose = () => { setTimeout(wsConnect, wsRetry); wsRetry = Math.min(wsRetry * 1.6, 8000); };
  ws.onerror = () => { try { ws.close(); } catch (e) { /* noop */ } };
}

function onMsg(m) {
  switch (m.op) {
    case 'job':
      S.jobs.set(m.job.id, m.job);
      scheduleRender();
      if (S.resJid === m.job.id) renderResHeader();
      break;
    case 'job_deleted':
      S.jobs.delete(m.job_id);
      if (S.resJid === m.job_id) closeResults();
      scheduleRender();
      break;
    case 'finding':
      if (S.resJid === m.job_id) appendFinding(m.finding);
      break;
    case 'entity':
      if (cy && S.tab === 'graph') upsertNode(m.entity);
      break;
    case 'edge':
      if (cy && S.tab === 'graph') upsertEdge(m.edge);
      break;
    case 'queue':
      paintStrip();
      break;
    case 'status_refresh':
      loadStatus(); if (S.tab === 'lab') loadLab();
      break;
    default: break;
  }
}

function scheduleRender() {
  if (renderPending) return;
  renderPending = true;
  requestAnimationFrame(() => { renderPending = false; renderJobs(); });
}

/* ---------------- status strip ---------------- */
async function loadStatus() {
  try {
    S.status = await api('/api/status');
    paintStrip();
    $('#btn-fp').textContent = 'FP:' + (S.status.prnu?.registered ? 'ON' : 'OFF');
    $('#btn-fp').classList.toggle('on', !!S.status.prnu?.registered);
  } catch (e) { /* noop */ }
}
function paintStrip() {
  const st = S.status;
  if (!st) return;
  const sq = $('#sq');
  sq.textContent = `R${st.running}·Q${st.queued}`;
  sq.classList.toggle('busy', st.running > 0);
  $('#store').textContent = (st.storage_free / 1e9).toFixed(1) + 'GB';
  $('#q-conc').textContent = `${st.concurrency} slots`;
}

/* ---------------- tabs ---------------- */
function setTab(tab) {
  S.tab = tab;
  $$('.tab').forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
  $$('.view').forEach(v => { v.hidden = v.id !== 'view-' + tab; });
  if (tab === 'graph') initGraph();
  if (tab === 'lab') loadLab();
  if (tab === 'queue') renderJobs();
}

/* ---------------- job rows ---------------- */
function jobRow(j) {
  const el = document.createElement('div');
  el.className = 'jobrow ' + j.state;
  el.dataset.jid = j.id;
  const pct = j.mods_total ? Math.round(100 * j.mods_done / j.mods_total) : 0;
  const note = j.state === 'error' ? (j.error || 'failed') : (j.last_note || '');
  el.innerHTML = `
    <div class="jr1">
      <span class="kind">${KIND_TAG[j.kind] || j.kind}</span>
      <span class="target">${esc(j.target)}</span>
      <span class="state ${j.state}">${j.state.toUpperCase()}</span>
    </div>
    <div class="jr2">
      <span class="elapsed">${jobElapsed(j) || '—'}</span>
      <span class="mono">${j.mods_done}/${j.mods_total}</span>
      <span class="note">${esc(note)}</span>
    </div>
    <div class="prog ${j.state === 'error' ? 'err' : ''}"><i style="width:${pct}%"></i></div>`;
  if (j.state !== 'running') {
    const x = document.createElement('button');
    x.className = 'jx'; x.textContent = '✕'; x.title = 'remove';
    x.onclick = ev => { ev.stopPropagation(); removeJob(j.id); };
    el.appendChild(x);
  }
  el.onclick = () => openResults(j.id);
  return el;
}

function renderJobs() {
  const jobs = [...S.jobs.values()].sort((a, b) => b.id - a.id);
  const active = jobs.filter(j => j.state === 'running' || j.state === 'queued');
  const recent = jobs.filter(j => j.state === 'done' || j.state === 'error').slice(0, 30);
  fill('#active-list', active, 'nothing running');
  fill('#recent-list', recent, 'no jobs yet');
  fill('#queue-list', jobs, 'empty');
  paintStrip();
}
function fill(sel, list, emptyMsg) {
  const box = $(sel);
  const scrollTop = box === $('#queue-list') ? box.scrollTop : 0;
  box.innerHTML = '';
  if (!list.length) {
    box.innerHTML = `<div class="empty">${emptyMsg}</div>`;
    return;
  }
  list.slice(0, 80).forEach(j => box.appendChild(jobRow(j)));
  if (box === $('#queue-list') && scrollTop) box.scrollTop = scrollTop;
}

async function removeJob(id) {
  try { await api(`/api/jobs/${id}`, {method: 'DELETE'}); }
  catch (e) { toast(e.message, 'error'); }
}

/* ---------------- ticker ---------------- */
setInterval(() => {
  $$('.jobrow').forEach(el => {
    const j = S.jobs.get(Number(el.dataset.jid));
    if (j && j.state === 'running') {
      const span = el.querySelector('.elapsed');
      if (span) span.textContent = jobElapsed(j);
    }
  });
}, 1000);
setInterval(loadStatus, 15000);

/* ---------------- results overlay ---------------- */
async function openResults(jid) {
  const j = S.jobs.get(jid);
  if (!j) return;
  S.resJid = jid;
  const ov = $('#ov-results');
  ov.hidden = false;
  requestAnimationFrame(() => ov.classList.add('open'));
  try {
    const d = await api(`/api/jobs/${jid}`);
    S.resJob = d.job;
    S.jobs.set(d.job.id, d.job);
    renderResHeader();
    $('#res-body').innerHTML = '';
    const groups = {IDENTITIES: [], INFRA: [], HISTORY: [], FILES: [], CLUES: []};
    d.findings.forEach(f => (groups[f.cat] || (groups[f.cat] = [])).push(f));
    Object.entries(groups).forEach(([cat, items]) => {
      if (!items.length) return;
      const sec = document.createElement('div');
      sec.className = 'sec'; sec.textContent = cat;
      $('#res-body').appendChild(sec);
      items.forEach(f => $('#res-body').appendChild(fRow(f)));
    });
    if (!d.findings.length) {
      $('#res-body').innerHTML = '<div class="empty">no findings yet</div>';
    }
  } catch (e) {
    toast(e.message, 'error');
    closeResults();
  }
}
function renderResHeader() {
  const j = S.jobs.get(S.resJid) || S.resJob;
  if (!j) return;
  $('#res-title').textContent = j.target;
  $('#res-state').textContent = `${j.state.toUpperCase()} · ${jobElapsed(j) || '—'} · ${j.mods_done}/${j.mods_total}`;
  const pct = j.mods_total ? Math.round(100 * j.mods_done / j.mods_total) : 0;
  $('#res-prog i').style.width = pct + '%';
  $('#res-prog').classList.toggle('err', j.state === 'error');
}
function closeResults() {
  const ov = $('#ov-results');
  ov.classList.remove('open');
  setTimeout(() => { ov.hidden = true; }, 200);
  S.resJid = null; S.resJob = null;
}
function appendFinding(f) {
  const body = $('#res-body');
  if (body.querySelector('.empty')) body.innerHTML = '';
  // insert under matching section (append to end of that section's rows)
  const secs = [...body.querySelectorAll('.sec')];
  let target = null;
  for (const s of secs) if (s.textContent === f.cat) target = s;
  const row = fRow(f);
  if (target) {
    let n = target.nextSibling;
    while (n && n.classList && n.classList.contains('frow')) n = n.nextSibling;
    body.insertBefore(row, n);
  } else {
    const sec = document.createElement('div');
    sec.className = 'sec'; sec.textContent = f.cat;
    body.appendChild(sec); body.appendChild(row);
  }
}
function fSub(attrs) {
  const keys = ['location', 'isp', 'asn', 'url', 'profile', 'latest', 'records', 'sites', 'distance'];
  for (const k of keys) if (attrs && attrs[k] != null && attrs[k] !== '') {
    const v = attrs[k];
    return `${k}: ${typeof v === 'object' ? JSON.stringify(v).slice(0, 90) : String(v).slice(0, 90)}`;
  }
  return '';
}
function fRow(f) {
  const el = document.createElement('div');
  el.className = 'frow';
  const sub = fSub(f.attrs);
  const warn = (f.type === 'Grid' && /possible splice/.test(f.value)) ||
               (f.type === 'Note' && /elevated/.test(f.value)) ||
               (f.type === 'Stego' && /found/.test(f.value) && !/no /.test(f.value));
  el.innerHTML = `
    <span class="ftype">${esc(f.type)}</span>
    <span class="fval">${esc(f.value)}${sub ? `<span class="sub">${esc(sub)}</span>` : ''}</span>
    <span class="facts">
      <button class="fact" data-copy>CPY</button>
      ${DEEPER_TYPES.has(f.type) ? '<button class="fact" data-deeper>DEEP</button>' : ''}
    </span>`;
  el.querySelector('[data-copy]').onclick = () => {
    navigator.clipboard?.writeText(f.value).then(() => toast('copied'), () => toast('copy blocked', 'warn'));
  };
  const dp = el.querySelector('[data-deeper]');
  if (dp) dp.onclick = async () => {
    dp.textContent = '…';
    try {
      const r = await post('/api/deeper', {type: f.type, value: f.value});
      toast(`job ${r.job.id} queued: ${r.job.target}`);
      dp.textContent = 'DEEP';
    } catch (e) { toast(e.message, 'error'); dp.textContent = 'DEEP'; }
  };
  return el;
}

/* ---------------- graph ---------------- */
const SHAPE = {
  Domain: 'ellipse', Subdomain: 'ellipse', IPv4: 'hexagon', IPv6: 'hexagon',
  Email: 'round-rectangle', Handle: 'diamond', Org: 'rectangle', Location: 'triangle',
  Image: 'star', Device: 'rectangle', Text: 'round-rectangle',
};
const COLOR = {
  Domain: '#58A6FF', Subdomain: '#79C0FF', IPv4: '#7EE787', IPv6: '#7EE787',
  Email: '#FFA657', Handle: '#F778BA', Org: '#BC8CFF', Location: '#A371F7',
  Image: '#D29922', Device: '#76E3EA', Text: '#C9D1D9',
};
const MONO = 'ui-monospace, "JetBrains Mono", Menlo, Consolas, monospace';

function cyStyles() {
  const typeStyles = Object.keys(SHAPE).map(t => ({
    selector: `node[etype="${t}"]`,
    style: {
      shape: SHAPE[t], 'border-color': COLOR[t],
      width: t === 'Subdomain' ? 21 : 27, height: t === 'Subdomain' ? 21 : 27,
      'border-style': t === 'Subdomain' ? 'dashed' : 'solid',
    },
  }));
  return [
    {selector: 'node', style: {
      label: 'data(label)', 'text-valign': 'bottom', 'text-margin-y': 5,
      'font-family': MONO, 'font-size': 10, color: '#C9D1D9',
      'text-background-color': '#0D1117', 'text-background-opacity': 0.78,
      'text-background-padding': 1.5, 'text-wrap': 'ellipsis', 'text-max-width': 100,
      'background-color': '#161B22', 'border-width': 2, 'border-color': '#58A6FF',
      'overlay-padding': 6,
    }},
    ...typeStyles,
    {selector: 'node:selected', style: {'border-width': 3.5, 'border-color': '#58A6FF'}},
    {selector: 'edge', style: {
      width: 1.4, 'line-color': '#484F58', 'target-arrow-color': '#484F58',
      'target-arrow-shape': 'triangle', 'arrow-scale': 0.8, 'curve-style': 'bezier',
      opacity: 0.88, label: '', 'font-family': MONO, 'font-size': 8, color: '#8B949E',
    }},
    {selector: 'edge[flag="correlation"]', style: {
      'line-color': '#D29922', 'target-arrow-color': '#D29922',
      'line-style': 'dashed', width: 1.7, opacity: 0.95,
    }},
    {selector: 'edge[flag="threat"]', style: {
      'line-color': '#F85149', 'target-arrow-color': '#F85149', width: 2.5,
    }},
    {selector: 'edge:selected', style: {
      label: 'data(rel)', 'text-rotation': 'autorotate',
      'text-background-color': '#0D1117', 'text-background-opacity': 0.9,
      'line-color': '#58A6FF', 'target-arrow-color': '#58A6FF', width: 2,
    }},
  ];
}

function nodeData(e) {
  return {id: String(e.id), etype: e.type, label: e.label || e.value, value: e.value, attrs: e.attrs || {}};
}

async function initGraph() {
  if (S.graphBuilt && cy) { $('#graph-hint').style.display = cy.nodes().length ? 'none' : 'block'; return; }
  try {
    const g = await api('/api/graph');
    if (cy) { cy.destroy(); cy = null; }
    cy = cytoscape({
      container: $('#cy'),
      elements: [
        ...g.nodes.map(n => ({group: 'nodes', data: nodeData(n)})),
        ...g.edges.map(e => ({
          group: 'edges',
          data: {id: 'e' + e.id, source: String(e.src), target: String(e.dst),
                 rel: e.rel, flag: e.flag || ''},
        })),
      ],
      style: cyStyles(),
      layout: {name: 'preset'},
      selectionType: 'single', wheelSensitivity: 0.25,
      minZoom: 0.15, maxZoom: 3.5, hideEdgesOnViewport: true, pixelRatio: 1,
    });
    cy.on('tap', 'node', ev => openNodeSheet(ev.target));
    cy.on('tap', ev => { if (ev.target === cy) cy.$(':selected').unselect(); });
    const n = cy.nodes().length;
    $('#graph-meta').textContent = `${n} nodes / ${g.total > n ? g.total + ' total' : 'capped ' + g.cap}`;
    $('#graph-hint').style.display = n ? 'none' : 'block';
    if (n) layoutGraph();
    S.graphBuilt = true;
  } catch (e) { toast(e.message, 'error'); }
}

function layoutGraph() {
  const n = cy.nodes().length;
  const opts = n > 400
    ? {name: 'grid', animate: false, fit: true, padding: 24, avoidOverlap: true}
    : {name: 'cose', animate: false, fit: true, padding: 26, randomize: true,
       idealEdgeLength: 85, nodeRepulsion: 450000, edgeElasticity: 90,
       nestingFactor: 1.4, gravity: 0.35, numIter: n > 150 ? 500 : 900};
  cy.layout(opts).run();
  if (cy.zoom() < 0.75) {
    const hub = cy.nodes().reduce((a, x) => (x.degree() > (a ? a.degree() : 0) ? x : a), null);
    if (hub) cy.animate({center: {eles: hub}, zoom: 0.75}, {duration: 350});
  }
}

function centroid() {
  const ns = cy.nodes();
  if (!ns.length) return {x: 0, y: 0};
  let x = 0, y = 0;
  ns.forEach(n => { x += n.position('x'); y += n.position('y'); });
  return {x: x / ns.length, y: y / ns.length};
}
function upsertNode(e) {
  if (!cy || !e || !e.id) return;
  const el = cy.getElementById(String(e.id));
  if (el.nonempty()) { el.data(nodeData(e)); return; }
  let pos;
  if (!cy.nodes().length) pos = {x: 200, y: 300};
  else { const c = centroid(); pos = {x: c.x + (Math.random() * 160 - 80), y: c.y + (Math.random() * 160 - 80)}; }
  cy.add({group: 'nodes', data: nodeData(e), position: pos});
  $('#graph-hint').style.display = 'none';
  $('#graph-meta').textContent = `${cy.nodes().length} nodes`;
}
function upsertEdge(ed) {
  if (!cy || !ed) return;
  const id = 'e' + ed.id;
  const data = {id, source: String(ed.src), target: String(ed.dst), rel: ed.rel, flag: ed.flag || ''};
  const el = cy.getElementById(id);
  if (el.nonempty()) { el.data(data); return; }
  if (cy.getElementById(data.source).empty() || cy.getElementById(data.target).empty()) return;
  cy.add({group: 'edges', data});
}

function openNodeSheet(node) {
  S.nodeSel = node.id();
  const d = node.data();
  $('#node-head').textContent = (d.etype || 'ENTITY').toUpperCase();
  const rows = Object.entries(d.attrs || {}).slice(0, 8)
    .map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(typeof v === 'object' ? JSON.stringify(v).slice(0, 160) : v)}</td></tr>`)
    .join('');
  $('#node-body').innerHTML = `
    <div class="mono" style="font-size:13.5px;word-break:break-all;margin-bottom:10px">${esc(d.value)}</div>
    ${rows ? `<table class="kv">${rows}</table>` : '<div class="dim mono" style="font-size:11px">no attributes</div>'}
    <div class="chips-row">
      <button class="chip" id="n-copy">COPY</button>
      ${DEEPER_TYPES.has(d.etype) ? '<button class="chip on" id="n-deeper">DEEPER</button>' : ''}
    </div>`;
  $('#n-copy').onclick = () => {
    navigator.clipboard?.writeText(d.value).then(() => toast('copied'), () => toast('copy blocked', 'warn'));
  };
  const dp = $('#n-deeper');
  if (dp) dp.onclick = async () => {
    try {
      const r = await post('/api/deeper', {type: d.etype, value: d.value});
      toast(`job ${r.job.id} queued: ${r.job.target}`);
      closeSheets();
    } catch (e) { toast(e.message, 'error'); }
  };
  openSheet('#sheet-node');
}

/* ---------------- sheets ---------------- */
function openSheet(sel) {
  closeSheets();
  $(sel).classList.add('open');
  $('#scrim').classList.add('show');
}
function closeSheets() {
  $$('.sheet').forEach(s => s.classList.remove('open'));
  $('#scrim').classList.remove('show');
}

/* ---------------- lab ---------------- */
async function loadLab() {
  try {
    S.lab = await api('/api/lab/images');
    $('#lab-count').textContent = S.lab.length;
    const grid = $('#lab-grid');
    grid.innerHTML = '';
    if (!S.lab.length) {
      grid.innerHTML = '<div class="empty">no images</div>';
      return;
    }
    S.lab.forEach(a => {
      const cell = document.createElement('div');
      cell.className = 'lab-cell' + (S.labSel.has(a.id) ? ' sel' : '');
      cell.dataset.aid = a.id;
      cell.innerHTML = `
        <img src="/api/lab/${a.id}/file" loading="lazy" alt="">
        <span class="mark">✓</span>
        <div class="cap">${esc((a.meta || {}).name || a.id)}</div>`;
      cell.onclick = () => onLabCell(a.id);
      grid.appendChild(cell);
    });
    grid.classList.toggle('selecting', S.selecting);
  } catch (e) { toast(e.message, 'error'); }
}
function onLabCell(aid) {
  if (S.selecting) {
    if (S.labSel.has(aid)) S.labSel.delete(aid); else S.labSel.add(aid);
    loadLab();
    $('#btn-register').textContent = S.labSel.size >= 2
      ? `CONFIRM(${S.labSel.size})` : `REGISTER`;
    return;
  }
  openLabDetail(aid);
}

async function openLabDetail(aid) {
  S.labCur = aid; S.labKind = 'orig';
  const ov = $('#ov-lab');
  ov.hidden = false;
  requestAnimationFrame(() => ov.classList.add('open'));
  try {
    const d = await api(`/api/lab/${aid}/readout`);
    const meta = d.readout || {};
    $('#lab-title').textContent = (meta.name || 'image');
    $('#lab-sub').textContent = `#${aid}`;
    $('#lab-img').src = `/api/lab/${aid}/file?kind=orig`;
    const hasEla = !!(meta.ela && meta.ela.ela_path);
    $$('#lab-seg button').forEach(b => {
      b.classList.toggle('on', b.dataset.kind === 'orig');
      if (b.dataset.kind === 'ela') b.disabled = !hasEla;
    });
    $('#lab-imgnote').hidden = hasEla;
    renderReadout(meta);
    renderLabFindings(d.artifact);
  } catch (e) { toast(e.message, 'error'); closeLabDetail(); }
}
function kvRow(k, v, warn) {
  if (v == null || v === '' || v === undefined) return '';
  return `<tr><td>${esc(k)}</td><td${warn ? ' style="color:#D29922"' : ''}>${esc(v)}</td></tr>`;
}
function renderReadout(m) {
  const ex = m.exif || {};
  const exTags = ex.exif || {};
  const gps = ex.gps;
  const rows = [
    kvRow('size', ex.size ? ex.size.join(' × ') : ''),
    kvRow('format', ex.format),
    kvRow('camera', [exTags.Make, exTags.Model].filter(Boolean).join(' ') || (ex.metadata_free ? 'none — metadata-free' : '')),
    kvRow('time', exTags.DateTimeOriginal || exTags.DateTime || ''),
    kvRow('gps', gps ? `${gps.lat}, ${gps.lon}` : ''),
    m.sun ? kvRow('sun', `${m.sun.sun_altitude}° alt · ${m.sun.sun_compass} · shadow→${m.sun.shadow_compass}`) : '',
    m.sun ? kvRow('shadow check', m.sun.note) : '',
    m.grid ? kvRow('grid', m.grid.verdict, /possible/.test(m.grid.verdict || '')) : '',
    m.ela ? kvRow('ela', `mean ${m.ela.mean} · peak ${m.ela.peak} @q${m.ela.quality}`) : '',
    m.hashes ? kvRow('phash', m.hashes.phash) : '',
    m.hashes ? kvRow('dhash', m.hashes.dhash) : '',
    m.stego ? kvRow('stego', m.stego.verdict, /found/.test(m.stego.verdict || '') && !/no /.test(m.stego.verdict)) : '',
    m.prnu ? kvRow('prnu', `${m.prnu.score} → ${m.prnu.match}`) : '',
    (m.stego && m.stego.appended_bytes) ? kvRow('appended', m.stego.appended_bytes + ' bytes after EOF') : '',
    (m.stego && m.stego.strings) ? kvRow('strings', m.stego.strings.join(' | ').slice(0, 200)) : '',
  ].join('');
  $('#lab-readout').innerHTML = rows || '<tr><td colspan="2">analysis not finished yet</td></tr>';
}
async function renderLabFindings(art) {
  const box = $('#lab-findings');
  box.innerHTML = '<div class="empty">…</div>';
  if (!art || !art.job_id) { box.innerHTML = '<div class="empty">no job linked</div>'; return; }
  try {
    const d = await api(`/api/jobs/${art.job_id}`);
    const fs = d.findings.filter(f => ['CLUES', 'FILES'].includes(f.cat));
    box.innerHTML = '';
    if (!fs.length) { box.innerHTML = '<div class="empty">no findings</div>'; return; }
    fs.forEach(f => box.appendChild(fRow(f)));
  } catch (e) { box.innerHTML = '<div class="empty">load failed</div>'; }
}
function closeLabDetail() {
  const ov = $('#ov-lab');
  ov.classList.remove('open');
  setTimeout(() => { ov.hidden = true; }, 200);
  S.labCur = null;
}

async function uploadFiles(files) {
  for (const f of files) {
    const fd = new FormData();
    fd.append('file', f);
    try {
      const r = await fetch('/api/lab/images', {method: 'POST', body: fd});
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
      toast(`${f.name} → job queued`);
    } catch (e) { toast(e.message, 'error'); }
  }
  loadStatus();
  if (S.tab !== 'queue') setTab('queue');
}

/* ---------------- boot ---------------- */
async function boot() {
  try {
    const jobs = await api('/api/jobs');
    jobs.forEach(j => S.jobs.set(j.id, j));
    renderJobs();
  } catch (e) { /* noop */ }
  loadStatus();
  loadLab();
}

function wire() {
  $$('.tab').forEach(b => { b.onclick = () => setTab(b.dataset.tab); });

  $$('#chips .chip[data-mode]').forEach(c => {
    c.onclick = () => {
      S.mode = c.dataset.mode;
      $$('#chips .chip[data-mode]').forEach(x => x.classList.toggle('on', x === c));
    };
  });
  $('#chip-image').onclick = () => $('#file-input').click();
  $('#file-input').addEventListener('change', ev => {
    if (ev.target.files.length) uploadFiles([...ev.target.files]);
    ev.target.value = '';
  });

  $('#go').onclick = async () => {
    const text = $('#input').value.trim();
    if (!text) { toast('type at least one target', 'warn'); return; }
    $('#go').classList.add('busy'); $('#go').disabled = true;
    try {
      const r = await post('/api/run', {text, mode: S.mode});
      $('#input').value = '';
      const msg = `${r.submitted.length} queued` + (r.skipped.length ? ` · ${r.skipped.length} skipped` : '');
      toast(msg, r.skipped.length ? 'warn' : '');
      setTab('queue');
    } catch (e) { toast(e.message, 'error'); }
    finally { $('#go').classList.remove('busy'); $('#go').disabled = false; }
  };

  $('#res-back').onclick = closeResults;
  $('#lab-back').onclick = closeLabDetail;
  $('#scrim').onclick = closeSheets;
  $$('[data-close]').forEach(b => { b.onclick = closeSheets; });

  $('#btn-reload').onclick = () => { S.graphBuilt = false; initGraph(); };
  $('#btn-export').onclick = () => openSheet('#sheet-export');
  $$('.exp-row').forEach(r => {
    r.onclick = () => {
      const fmt = r.dataset.exp;
      const names = {gephi: 'shadowint-graph.json', nodes: 'shadowint-nodes.csv',
                     edges: 'shadowint-edges.csv', findings: 'shadowint-findings.json'};
      download(`/api/export?fmt=${fmt}`, names[fmt]);
      closeSheets();
      toast('exporting ' + fmt);
    };
  });

  $('#btn-upload').onclick = () => $('#file-input').click();
  $('#btn-fp').onclick = async () => {
    try {
      const st = await api('/api/lab/prnu');
      toast(st.registered
        ? `fingerprint ON — ${st.shape.join('×')} — new images auto-compared`
        : 'no fingerprint — tap REGISTER with ≥2 images from same camera');
    } catch (e) { toast(e.message, 'error'); }
  };
  $('#btn-register').onclick = async () => {
    if (!S.selecting) {
      S.selecting = true;
      S.labSel.clear();
      $('#lab-hint').hidden = false;
      $('#btn-register').textContent = 'REGISTER';
      $('#btn-register').classList.add('on');
      loadLab();
      return;
    }
    if (S.labSel.size < 2) { toast('select ≥2 images first', 'warn'); return; }
    try {
      const r = await post('/api/lab/prnu/register', {ids: [...S.labSel]});
      toast(`fingerprint registered from ${r.images} images`);
    } catch (e) { toast(e.message, 'error'); }
    S.selecting = false; S.labSel.clear();
    $('#lab-hint').hidden = true;
    $('#btn-register').textContent = 'REGISTER';
    $('#btn-register').classList.remove('on');
    loadStatus(); loadLab();
  };

  $$('#lab-seg button').forEach(b => {
    b.onclick = () => {
      if (b.disabled || !S.labCur) return;
      S.labKind = b.dataset.kind;
      $$('#lab-seg button').forEach(x => x.classList.toggle('on', x === b));
      $('#lab-img').src = `/api/lab/${S.labCur}/file?kind=${S.labKind}`;
    };
  });
}

wsConnect();
wire();
boot();
