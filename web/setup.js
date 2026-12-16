let previous = [],
  hosts = [],
  aliases = null;
const selected = new Set();
const results = new Map();
const commands = () => hosts.map((item) => item.command);
const manualLines = () =>
  $('commands')
    .value.split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
const dirty = () => JSON.stringify(commands()) !== JSON.stringify(previous);
const pending = () => [...manualLines(), ...selected];
let busy = false,
  ready = false;

function updateActions(message = '') {
  const count = pending().length;
  $('add').disabled = !count || busy;
  $('save').disabled = busy || !(hosts.length || count || previous.length);
  $('saveText').textContent = previous.length
    ? hosts.length || count
      ? '保存更改'
      : '停止全部监控'
    : '开始监控';
  $('add').innerHTML = icon('plus') + '加入列表' + (count ? ' (' + count + ')' : '');
  $('message').textContent = message;
}

function showAliases() {
  const area = $('aliases');
  area.replaceChildren();
  const query = $('query').value.trim().toLowerCase();
  const existing = new Set(hosts.map((h) => h.host));
  for (const alias of aliases || []) {
    if (!alias.toLowerCase().includes(query)) continue;
    const label = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.disabled = existing.has(alias);
    box.checked = box.disabled || selected.has(alias);
    box.addEventListener('change', () => {
      if (box.checked) selected.add(alias);
      else selected.delete(alias);
      updateActions();
    });
    label.append(box, document.createTextNode(alias));
    area.append(label);
  }
  if (!area.childElementCount) {
    area.textContent = aliases?.length
      ? '没有匹配的别名'
      : '没有可用的别名，请检查 SSH 配置或手动输入。';
  }
}

async function readAliases() {
  $('reload').disabled = true;
  $('aliases').textContent = '正在读取…';
  try {
    aliases = (await request('aliases')).aliases;
    for (const name of selected) if (!aliases.includes(name)) selected.delete(name);
    showAliases();
    updateActions();
  } catch (error) {
    $('aliases').textContent = error.message;
  } finally {
    $('reload').disabled = false;
  }
}

function switchTab(importing) {
  $('manualTab').setAttribute('aria-pressed', String(!importing));
  $('aliasTab').setAttribute('aria-pressed', String(importing));
  $('manual').hidden = importing;
  $('imports').hidden = !importing;
  if (importing && !aliases) readAliases();
  (importing ? $('query') : $('commands')).focus();
}

function paintResult(row, command) {
  const result = results.get(command);
  const info = row.querySelector('small');
  const button = row.querySelector('.test');
  button.disabled = result?.loading || false;
  info.className = result?.status || '';
  info.textContent = result?.text || '';
}

async function testConnection(item) {
  const command = item.command;
  results.set(command, { loading: true, text: '正在连接，最长等待 25 秒…' });
  renderHosts();
  try {
    const data = await request('test', { command });
    results.set(command, { status: 'success', text: '连接成功 · ' + data.count + ' × ' + data.name });
  } catch (error) {
    results.set(command, { status: 'hot', text: error.message });
  }
  renderHosts();
}

function renderHosts() {
  $('rows').replaceChildren();
  $('list').hidden = !hosts.length && !previous.length;
  $('count').textContent = hosts.length;
  for (const item of hosts) {
    const row = $('row').content.firstElementChild.cloneNode(true);
    row
      .querySelectorAll('[data-icon]')
      .forEach((el) => el.insertAdjacentHTML('afterbegin', icon(el.dataset.icon)));
    row.querySelector('strong').textContent = item.host;
    row.querySelector('code').textContent = item.command;
    const test = row.querySelector('.test'),
      remove = row.querySelector('.remove');
    test.setAttribute('aria-label', '测试连接 ' + item.host);
    test.onclick = () => testConnection(item);
    remove.setAttribute('aria-label', '移除 ' + item.host);
    remove.onclick = () => {
      hosts = hosts.filter((other) => other !== item);
      renderHosts();
      showAliases();
      updateActions();
    };
    paintResult(row, item.command);
    $('rows').append(row);
  }
}

async function apply(save) {
  if (busy || !ready) return;
  busy = true;
  let message = '';
  $('editor').inert = true;
  updateActions();
  try {
    const input = pending();
    if (input.length) {
      const parsed = (await request('parse', { hosts: input })).hosts;
      const duplicate = parsed.find((item) => hosts.some((other) => item.host === other.host));
      if (duplicate) throw Error(duplicate.host + ' 已在列表中');
      hosts.push(...parsed);
      selected.clear();
      $('commands').value = '';
      $('query').value = '';
      showAliases();
      renderHosts();
    }
    if (save) {
      if (!hosts.length && !confirm('停止监控全部服务器？本地 SSH 配置不会被修改。')) return;
      await request('config', { hosts: commands(), previous });
      previous = commands();
      location.replace(hosts.length ? '/' : '/setup');
    }
  } catch (error) {
    if (manualLines().length) switchTab(false);
    message = error.message;
  } finally {
    busy = false;
    $('editor').inert = false;
    updateActions(message);
  }
}

$('manualTab').onclick = () => switchTab(false);
$('aliasTab').onclick = () => switchTab(true);
$('reload').onclick = readAliases;
$('commands').oninput = () => updateActions();
$('query').oninput = showAliases;
$('add').onclick = () => apply(false);
$('save').onclick = () => apply(true);
window.addEventListener('beforeunload', (e) => {
  if (ready && (dirty() || pending().length)) {
    e.preventDefault();
    e.returnValue = '';
  }
});

async function init() {
  try {
    hosts = (await request('config')).hosts;
    previous = commands();
    if (hosts.length) {
      $('back').hidden = false;
      $('local').hidden = true;
      $('title').textContent = '管理服务器';
      $('intro').textContent = '添加、测试或移除服务器。保存后，监控列表会立即更新。';
    }
    renderHosts();
    updateActions();
    ready = true;
    $('editor').inert = false;
  } catch (error) {
    $('message').textContent = error.message + '，请刷新后重试';
  }
}
init();
