const SPARK = 120;
const fmtG = (mb) => (mb == null ? '–' : (mb / 1024).toFixed(mb >= 10240 ? 0 : 1));
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"]/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c],
  );
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const isFree = (g) => g.mem_used != null && g.util != null && g.mem_used < 1024 && g.util < 5;
const ago = (t) => {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  return s < 60 ? s + ' 秒前' : Math.round(s / 60) + ' 分钟前';
};
const hhmm = (t) =>
  new Date(t * 1000).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });

let last = null; // 最近一次 /api/gpus 数据
const hostEls = new Map(); // host -> {sec, dot, meta, err, grid}
const cardEls = new Map(); // key -> {el, refs}

/* 数字平滑过渡 */
function tween(el, to, fmt) {
  cancelAnimationFrame(el._raf);
  if (to == null) {
    el.textContent = '–';
    el._v = null;
    return;
  }
  const from = el._v ?? to;
  el._v = to;
  if (from === to || matchMedia('(prefers-reduced-motion: reduce)').matches) {
    el.textContent = fmt(to);
    return;
  }
  const t0 = performance.now(),
    dur = 700;
  const step = (now) => {
    const k = Math.min(1, (now - t0) / dur),
      e = 1 - Math.pow(1 - k, 3);
    el.textContent = fmt(from + (to - from) * e);
    if (k < 1) el._raf = requestAnimationFrame(step);
  };
  el._raf = requestAnimationFrame(step);
}

function spark(cv, hist) {
  const dpr = devicePixelRatio || 1,
    w = cv.clientWidth,
    h = cv.clientHeight;
  if (!w) return;
  cv.width = w * dpr;
  cv.height = h * dpr;
  const c = cv.getContext('2d');
  c.scale(dpr, dpr);
  const step = w / (SPARK - 1),
    off = SPARK - hist.length;
  const ucol = css('--util');
  // 利用率面积
  c.beginPath();
  hist.forEach((p, i) => {
    const x = (off + i) * step,
      y = h - 1 - ((p[1] ?? 0) / 100) * (h - 2);
    i ? c.lineTo(x, y) : c.moveTo(x, y);
  });
  if (hist.length) {
    c.lineTo((off + hist.length - 1) * step, h);
    c.lineTo(off * step, h);
    c.closePath();
    c.fillStyle = ucol + '22';
    c.fill();
  }
  [
    [2, css('--mem')],
    [1, ucol],
  ].forEach(([k, col]) => {
    c.beginPath();
    c.strokeStyle = col;
    c.lineWidth = 1.4;
    hist.forEach((p, i) => {
      const x = (off + i) * step,
        y = h - 1 - ((p[k] ?? 0) / 100) * (h - 2);
      i ? c.lineTo(x, y) : c.moveTo(x, y);
    });
    c.stroke();
  });
}

function makeCard(host, idx) {
  const el = document.createElement('div');
  el.className = 'gpu';
  el.tabIndex = 0;
  el.setAttribute('role', 'button');
  el.dataset.host = host;
  el.dataset.idx = idx;
  el.innerHTML = `
    <div class="grow"><span class="gidx">GPU ${idx}</span><span class="tag" data-r="tag"></span>
      <span class="sub"><span data-r="temp"></span><span data-r="pow"></span><span data-r="np"></span></span></div>
    <div class="mrow"><span class="k">利用率</span><div class="bar"><i class="u" data-r="ubar"></i></div><b data-r="util">–</b></div>
    <div class="mrow"><span class="k">显存</span><div class="bar"><i class="m" data-r="mbar"></i></div><b data-r="mem">–</b></div>
    <canvas data-r="spark"></canvas>`;
  const refs = {};
  el.querySelectorAll('[data-r]').forEach((n) => (refs[n.dataset.r] = n));
  return { el, refs };
}

function updateCard(c, g) {
  const r = c.refs,
    mp = g.mem_total ? (100 * g.mem_used) / g.mem_total : 0;
  const free = isFree(g),
    users = [...new Set(g.procs.map((p) => p.user))].join(', ');
  r.tag.className = 'tag ' + (free ? 'free' : 'busy');
  r.tag.textContent = free ? '空闲' : users || '占用';
  r.tag.title = users;
  tween(r.util, g.util, (v) => Math.round(v) + '%');
  r.mem.textContent = `${fmtG(g.mem_used)}/${fmtG(g.mem_total)}G`;
  r.ubar.style.width = (g.util || 0) + '%';
  r.mbar.style.width = mp + '%';
  r.temp.textContent = (g.temp ?? '–') + '°C';
  r.temp.className = g.temp >= 80 ? 'hot' : '';
  r.pow.textContent = `${g.power != null ? Math.round(g.power) : '–'}W`;
  r.np.textContent = g.procs.length + ' 进程';
  spark(r.spark, g.history || []);
}

function makeHost(name) {
  const sec = document.createElement('section');
  sec.className = 'host';
  sec.innerHTML = `<div class="hhead"><span class="dot"></span><span class="hname"></span>
    <span class="htime"></span><div class="hmeta"></div></div>
    <div class="err"></div><div class="gpus"></div><div class="empty" hidden>暂无空闲显卡</div>`;
  const find = (cls) => sec.querySelector('.' + cls);
  find('hname').textContent = name;
  find('hname').title = name;
  $('main').appendChild(sec);
  return {
    sec,
    dot: find('dot'),
    time: find('htime'),
    meta: find('hmeta'),
    err: find('err'),
    grid: find('gpus'),
    empty: find('empty'),
  };
}

function render(d) {
  if (!d.hosts.length) return location.replace('/setup');
  const changed =
    d.hosts.some((h, i) => last?.hosts[i]?.host !== h.host) || last?.hosts.length !== d.hosts.length;
  if (changed) {
    $('main').replaceChildren();
    hostEls.clear();
    cardEls.clear();
  }
  last = d;
  const onlyFree = $('onlyFree').checked;
  let total = 0,
    free = 0,
    memUsed = 0,
    memTotal = 0,
    util = 0,
    measured = 0;
  const online = d.hosts.filter((h) => h.ok).length;
  const keys = new Set();
  for (const h of d.hosts) {
    if (!hostEls.has(h.host)) hostEls.set(h.host, makeHost(h.host));
    const H = hostEls.get(h.host),
      gpus = h.gpus || [],
      s = h.sys || {};
    const available = gpus.filter(isFree).length;
    if (h.ok) {
      total += gpus.length;
      free += available;
      for (const g of gpus) {
        memUsed += g.mem_used || 0;
        memTotal += g.mem_total || 0;
        if (g.util != null) {
          util += g.util;
          measured++;
        }
      }
    }
    H.dot.className = 'dot ' + (h.ok === true ? 'ok' : h.ok === false ? 'bad' : '');
    H.time.textContent = h.ok ? ago(h.updated) + '更新' : h.ok === false ? '离线' : '连接中…';
    const name = gpus[0]?.name?.replace('NVIDIA ', '') || '';
    H.meta.innerHTML = [
      name && `${gpus.length} × ${esc(name)}`,
      h.ok && `空闲 ${available}/${gpus.length}`,
      s.load1 != null && `负载 ${s.load1.toFixed(1)} / ${s.ncpu} 核`,
      s.ram_total && `内存 ${fmtG(s.ram_used)} / ${fmtG(s.ram_total)} GB`,
    ]
      .filter(Boolean)
      .map((x) => `<span>${x}</span>`)
      .join('');
    H.err.textContent =
      h.ok === false
        ? `连接失败：${h.error}${gpus.length && !onlyFree ? '（下方为旧数据）' : ''}`
        : h.warning || '';
    H.empty.hidden = !onlyFree || !h.ok || available > 0;
    H.grid.classList.toggle('stale', h.ok === false);
    for (const g of gpus) {
      const key = h.host + ':' + g.index;
      keys.add(key);
      if (!cardEls.has(key)) {
        const card = makeCard(h.host, g.index);
        cardEls.set(key, card);
        H.grid.appendChild(card.el);
      }
      const card = cardEls.get(key);
      card.el.hidden = onlyFree && !(h.ok && isFree(g));
      if (!card.el.hidden) updateCard(card, g);
    }
  }
  for (const [key, card] of cardEls) {
    if (!keys.has(key)) {
      card.el.remove();
      cardEls.delete(key);
    }
  }
  const metrics = [
    ['在线服务器', online, '/ ' + d.hosts.length, online < d.hosts.length ? 'warn' : ''],
    ['显卡总数', total],
    ['空闲显卡', free, '', 'success'],
    ['平均利用率', measured ? Math.round(util / measured) + '%' : '–', '', 'util'],
    ['显存占用', memTotal ? fmtG(memUsed) : '–', memTotal ? '/ ' + fmtG(memTotal) + ' GB' : '', 'mem'],
  ];
  $('kpis').innerHTML = metrics
    .map(
      ([label, value, unit = '', cls = '']) =>
        `<div><span>${label}</span><strong class="${cls}">${value}</strong> <small>${unit}</small></div>`,
    )
    .join('');
  $('sampling').textContent = `每 ${d.interval} 秒采样`;
  $('lastupd').textContent = hhmm(d.now) + ' 更新';
  const beat = $('beat');
  beat.classList.remove('pulse');
  void beat.offsetWidth;
  beat.classList.add('pulse');
  if ($('dlg').open) {
    if (curGpu().g) refreshDialog();
    else $('dlg').close();
  }
}

let timer;
async function tick(manual = false) {
  clearTimeout(timer);
  const button = $('refresh');
  button.disabled = true;
  if (manual) button.innerHTML = icon('refresh') + '刷新中…';
  try {
    const data = manual ? await request('refresh', {}) : await request('gpus');
    render(data);
    $('lastupd').className = '';
  } catch (error) {
    $('lastupd').textContent = '后端未响应';
    $('lastupd').className = 'hot';
    console.error(error);
  } finally {
    button.disabled = false;
    button.innerHTML = icon('refresh') + '刷新';
    timer = setTimeout(tick, Math.min(10000, (last?.interval || 3) * 1000));
  }
}

/* ---------- 历史弹窗 ---------- */
let cur = null,
  range = 900,
  pts = [],
  hover = null;
try {
  const saved = +localStorage.getItem('gpumon.range');
  if ([900, 3600, 21600].includes(saved)) range = saved;
} catch (e) {}

function curGpu() {
  const h = last?.hosts.find((x) => x.host === cur.host);
  return { h, g: h?.gpus?.find((x) => x.index === cur.idx) };
}

async function refreshDialog() {
  if (!cur) return;
  const target = cur,
    requested = range;
  const since = Date.now() / 1000 - range;
  let points;
  try {
    points = (
      await request(`history?host=${encodeURIComponent(cur.host)}&idx=${cur.idx}&since=${since}`)
    ).points;
  } catch (e) {
    points = [];
  }
  if (target !== cur || range !== requested) return;
  pts = points;
  const { h, g } = curGpu();
  if (g) {
    $('dsub').textContent =
      `${g.name} · ${fmtG(g.mem_total)} GB · ${h.ok ? '当前' : '上次采样'} ${g.util ?? '–'}% · ${g.temp ?? '–'}°C · ${g.power == null ? '–' : Math.round(g.power)} W`;
    $('dprocs').innerHTML = g.procs.length
      ? `<table><tr><th>用户</th><th>PID</th><th>运行时长</th><th>命令</th><th class="num">显存</th></tr>${g.procs
          .slice()
          .sort((a, b) => b.mem - a.mem)
          .map(
            (p) =>
              `<tr><td>${esc(p.user)}</td><td>${esc(p.pid)}</td><td>${esc(p.etime)}</td><td class="cmd" title="${esc(p.cmd)}">${esc(p.cmd)}</td><td class="num">${fmtG(p.mem)} GB</td></tr>`,
          )
          .join('')}</table>`
      : '<div class="empty" style="padding:14px 0">当前没有进程</div>';
  }
  const us = pts.map((p) => p[1]).filter((v) => v != null),
    ms = pts.map((p) => p[3]).filter((v) => v != null),
    ps = pts.map((p) => p[4]).filter((v) => v != null);
  const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);
  const busy = us.length ? (100 * us.filter((v) => v >= 5).length) / us.length : null;
  const st = [
    ['平均利用率', avg(us), (v) => Math.round(v) + '%'],
    ['峰值利用率', us.length ? Math.max(...us) : null, (v) => Math.round(v) + '%'],
    ['忙碌时间占比', busy, (v) => Math.round(v) + '%'],
    ['平均显存', avg(ms), (v) => fmtG(v) + ' GB'],
    ['峰值显存', ms.length ? Math.max(...ms) : null, (v) => fmtG(v) + ' GB'],
    ['平均功耗', avg(ps), (v) => Math.round(v) + ' W'],
  ];
  $('dstats').innerHTML = st
    .map(([k, v, f]) => `<div class="stat"><span>${k}</span><b>${v == null ? '–' : f(v)}</b></div>`)
    .join('');
  drawChart();
}

function drawChart() {
  const cv = $('hchart'),
    dpr = devicePixelRatio || 1,
    W = cv.clientWidth,
    H = cv.clientHeight;
  cv.width = W * dpr;
  cv.height = H * dpr;
  const c = cv.getContext('2d');
  c.scale(dpr, dpr);
  const L = 34,
    R = 8,
    T = 8,
    B = 22,
    w = W - L - R,
    h = H - T - B;
  const t1 = Date.now() / 1000,
    t0 = t1 - range;
  const X = (t) => L + ((t - t0) / range) * w,
    Y = (v) => T + h - (v / 100) * h;
  c.font = '11px -apple-system,sans-serif';
  c.fillStyle = css('--muted');
  c.strokeStyle = css('--line');
  c.lineWidth = 1;
  [0, 25, 50, 75, 100].forEach((v) => {
    c.beginPath();
    c.moveTo(L, Y(v) + 0.5);
    c.lineTo(L + w, Y(v) + 0.5);
    c.stroke();
    c.textAlign = 'right';
    c.fillText(v + '%', L - 5, Y(v) + 4);
  });
  const nt = W < 500 ? 3 : 6;
  c.textAlign = 'center';
  for (let i = 0; i <= nt; i++) {
    const t = t0 + (range * i) / nt;
    c.fillText(
      new Date(t * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
      Math.min(Math.max(X(t), L + 16), L + w - 16),
      H - 6,
    );
  }
  if (!pts.length) {
    c.textAlign = 'center';
    c.fillText('还没有数据（服务刚启动时历史为空）', L + w / 2, T + h / 2);
    return;
  }
  const gap = Math.max(20, last.interval * 2.5); // 超过 20 秒没数据就断开
  const line = (k, col, fill) => {
    c.beginPath();
    let started = false,
      segStart = null,
      prev = null;
    const close = () => {
      if (fill && segStart != null) {
        c.lineTo(X(prev[0]), Y(0));
        c.lineTo(X(segStart), Y(0));
      }
    };
    pts.forEach((p) => {
      const v = p[k];
      if (v == null) return;
      if (!started || p[0] - prev[0] > gap) {
        if (started) close();
        c.moveTo(X(p[0]), Y(v));
        segStart = p[0];
        started = true;
      } else c.lineTo(X(p[0]), Y(v));
      prev = p;
    });
    if (fill) {
      close();
      c.fillStyle = col + '26';
      c.fill();
    } else {
      c.strokeStyle = col;
      c.lineWidth = 1.6;
      c.lineJoin = 'round';
      c.stroke();
    }
  };
  line(1, css('--util'), true);
  line(2, css('--mem'), false);
  line(1, css('--util'), false);
  if (hover) {
    const x = X(hover[0]);
    c.strokeStyle = css('--muted');
    c.setLineDash([3, 3]);
    c.beginPath();
    c.moveTo(x + 0.5, T);
    c.lineTo(x + 0.5, T + h);
    c.stroke();
    c.setLineDash([]);
    [
      [1, '--util'],
      [2, '--mem'],
    ].forEach(([k, v]) => {
      c.fillStyle = css(v);
      c.beginPath();
      c.arc(x, Y(hover[k] ?? 0), 3.5, 0, 7);
      c.fill();
    });
  }
}

$('hchart').addEventListener('mousemove', (e) => {
  if (!pts.length) return;
  const cv = e.currentTarget,
    rect = cv.getBoundingClientRect(),
    L = 34,
    R = 8,
    w = rect.width - L - R;
  const t = Date.now() / 1000 - range + ((e.clientX - rect.left - L) / w) * range;
  let best = pts[0];
  for (const p of pts) if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
  hover = best;
  drawChart();
  const tip = $('tip');
  tip.innerHTML = `${hhmm(best[0])}<br><span style="color:var(--util)">利用率 ${best[1]}%</span><br><span style="color:var(--mem)">显存 ${fmtG(best[3])} GB (${best[2]}%)</span>${best[4] != null ? `<br>功耗 ${Math.round(best[4])} W` : ''}`;
  tip.style.display = 'block';
  const x = e.clientX - rect.left;
  tip.style.left = (x > rect.width - 150 ? x - tip.offsetWidth - 10 : x + 12) + 'px';
  tip.style.top = '8px';
});
$('hchart').addEventListener('mouseleave', () => {
  hover = null;
  $('tip').style.display = 'none';
  drawChart();
});

function setRange(r) {
  range = r;
  try {
    localStorage.setItem('gpumon.range', r);
  } catch (e) {}
  document
    .querySelectorAll('#ranges button')
    .forEach((b) => b.classList.toggle('on', +b.dataset.r === r));
}
$('ranges').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (b) {
    setRange(+b.dataset.r);
    hover = null;
    $('tip').style.display = 'none';
    refreshDialog();
  }
});
$('main').addEventListener('click', (e) => {
  const el = e.target.closest('.gpu');
  if (!el) return;
  cur = { host: el.dataset.host, idx: +el.dataset.idx };
  $('dtitle').textContent = `${cur.host} · GPU ${cur.idx}`;
  setRange(range);
  pts = [];
  hover = null;
  $('dsub').textContent = '';
  $('dprocs').replaceChildren();
  $('dstats').replaceChildren();
  $('dlg').showModal();
  drawChart();
  refreshDialog();
});
$('dclose').addEventListener('click', () => $('dlg').close());
$('dlg').addEventListener('click', (e) => {
  if (e.target === $('dlg')) $('dlg').close();
});
$('dlg').addEventListener('close', () => {
  cur = null;
  $('tip').style.display = 'none';
});
window.addEventListener('resize', () => {
  if (last)
    last.hosts.forEach((h) =>
      (h.gpus || []).forEach((g) => {
        const c = cardEls.get(h.host + ':' + g.index);
        c && spark(c.refs.spark, g.history || []);
      }),
    );
  if ($('dlg').open) drawChart();
});

$('main').addEventListener('keydown', (event) => {
  if (event.target.matches('.gpu') && ['Enter', ' '].includes(event.key)) {
    event.preventDefault();
    event.target.click();
  }
});
$('onlyFree').onchange = () => {
  if (last) render(last);
};
$('refresh').onclick = () => tick(true);
tick();
