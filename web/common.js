const $ = (id) => document.getElementById(id);
const icons = {
  refresh: '<path d="M20 11a8 8 0 1 0-2 6M20 4v7h-7"/>',
  settings:
    '<path d="M4 7h7m4 0h5M4 17h3m4 0h9"/><circle cx="13" cy="7" r="2.5"/><circle cx="9" cy="17" r="2.5"/>',
  terminal: '<path d="m4 6 6 6-6 6m9 0h7"/>',
  folder:
    '<path d="M3 18V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18"/>',
  server:
    '<rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" width="18" height="6" rx="1.5"/><path d="M7 7h1m-1 10h1"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 1 1 8 0v3m-4 5v1"/>',
  plus: '<path d="M5 12h14M12 5v14"/>',
  next: '<path d="M4 12h16m-7-7 7 7-7 7"/>',
  back: '<path d="M20 12H4m7 7-7-7 7-7"/>',
  trash: '<path d="M3 6h18M9 6V3h6v3m4 0-1 14a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1L5 6m5 4v7m4-7v7"/>',
  activity: '<path d="M2 12h5l3-9 4 18 3-9h5"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
};
function icon(name) {
  return '<svg aria-hidden="true" viewBox="0 0 24 24" class="icon">' + icons[name] + '</svg>';
}
document.querySelectorAll('[data-icon]').forEach((el) => {
  el.insertAdjacentHTML('afterbegin', icon(el.dataset.icon));
});
async function request(path, data) {
  const init =
    data === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'X-GPU-Monitor': '1', 'Content-Type': 'application/json' },
          body: JSON.stringify(data),
        };
  let response;
  try {
    response = await fetch('/api/' + path, { ...init, cache: 'no-store' });
  } catch {
    throw Error('本地服务未响应，请确认服务正在运行');
  }
  const body = await response.json();
  if (!response.ok) throw Error(body.error || '请求失败，请重试');
  return body;
}
