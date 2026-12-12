'use strict';
const $ = (id) => document.getElementById(id);
const iconMap = {
  review: 0xe73e,
  undo: 0xe7a7,
  layout: 0xe8a1,
  focus: 0xe740,
  add: 0xe710,
  folder: 0xe8b7,
  sync: 0xe72c,
  build: 0xe7b8,
  play: 0xe768,
  table: 0xe80a,
  tree: 0xe8fd,
  inspect: 0xe90f,
  search: 0xe721,
  queue: 0xe8fd,
  text: 0xe8a5,
  image: 0xeb9f,
  empty: 0xe8a5,
  group: 0xe838,
};
const icons = () =>
  document.querySelectorAll('i[data-icon]').forEach((i) => {
    i.textContent = String.fromCodePoint(iconMap[i.dataset.icon] || 0xe8b7);
  });
const esc = (v) =>
  String(v ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const ic = (k) => '<i aria-hidden="true" data-icon="' + k + '"></i>';
const labels = {
  missing: '缺译',
  changed: '原文已变',
  draft: '待校对',
  approved: '已校对',
  existing: '自带译文',
  ignored: '已忽略',
  no_text: '无文字',
};
const readers = {
  lang: '模组语言',
  ftb: 'FTB 任务',
  'ftb-lang': 'FTB 任务语言',
  ldt: 'LDT 文本',
  png: '界面图片',
  'image-text': '图片文字',
};
const jobLabels = {
  queued: '排队中',
  running: '运行中',
  paused: '已暂停',
  partial: '部分失败',
  failed: '失败',
  done: '已完成',
  cancelled: '已取消',
};
const gameLabel = (g) => state.profiles?.[g]?.title || g;
const state = {
  token: '',
  project: null,
  recent: [],
  scope: {},
  rows: [],
  total: 0,
  offset: 0,
  selected: new Set(),
  current: null,
  progress: '',
  op: '',
  pending: false,
  dirty: false,
  queryId: 0,
  output: '',
  expanded: new Set(),
  assets: [],
  moreAssets: false,
};
let timer, searchTimer, flashTimer;
function notice(text, bad = false) {
  if ($('modal').open && bad) {
    let e = $('modal-body').querySelector('.dialogerror');
    if (!e) {
      e = document.createElement('p');
      e.className = 'dialogerror';
      $('modal-body').prepend(e);
    }
    e.textContent = text;
    return;
  }
  $('toast').textContent = text;
  $('toast').className = bad ? 'error' : '';
  $('toast').hidden = false;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => ($('toast').hidden = true), bad ? 9000 : 4000);
}
const run = (fn) => async (event) => {
  try {
    await fn(event);
  } catch (e) {
    notice(e.message, true);
  }
};
function click(id, fn) {
  $(id).onclick = run(fn);
}
async function api(action, data = {}, post = false) {
  const url = '/api/editor/' + action;
  const payload = { ...data, token: state.token };
  const res = await fetch(
    post ? url : url + '?' + new URLSearchParams(payload),
    post
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }
      : {},
  );
  const result = await res.json();
  if (!res.ok) throw Error(result.error || '工作台请求失败');
  return result;
}
const send = (a, d) => api(a, d, true);
function popup(title, body) {
  $('modal-title').textContent = title;
  $('modal-body').innerHTML = body;
  if (!$('modal').open) $('modal').showModal();
  icons();
}
function field(label, id, value = '', type = 'text') {
  return (
    '<label class="form-field">' +
    esc(label) +
    '<input id="' +
    id +
    '" type="' +
    type +
    '" value="' +
    esc(value) +
    '"></label>'
  );
}
function dirField(label, id, value = '') {
  return (
    '<label class="form-field">' +
    label +
    '<span class="pathrow"><input id="' +
    id +
    '" value="' +
    esc(value) +
    '" placeholder="选择或输入完整路径"><button type="button" id="' +
    id +
    '-browse">浏览…</button></span></label>'
  );
}
function bindBrowse(id, kind) {
  click(id + '-browse', async () => {
    if (!window.desktop) {
      $(id).focus();
      return;
    }
    const path = await window.desktop.choose(typeof kind === 'function' ? kind() : kind);
    if (path) {
      $(id).value = path;
      $(id).dispatchEvent(new Event('input'));
    }
  });
}
function createDialog(preferred) {
  const games = Object.entries(state.profiles || {});
  if (!games.length) return pluginStore({ creating: true });
  popup(
    '新建翻译工程',
    field('工程名称', 'new-name') +
      '<label class="form-field">游戏来源<select id="new-game">' +
      games.map(([id, p]) => '<option value="' + esc(id) + '">' + esc(p.title) + '</option>' +
        (id === 'minecraft' ? '<option value="mod">Minecraft 单个模组</option>' : ''))
        .join('') +
      '</select></label>' +
      dirField('游戏目录 / 单个模组', 'new-source') +
      dirField('工程保存位置（空目录）', 'new-root') +
      '<div class="formend"><button id="more-plugins">安装其他游戏插件…</button><button id="create" class="primary">创建并扫描</button></div>',
  );
  if (typeof preferred === 'string' && state.profiles[preferred]) $('new-game').value = preferred;
  click('more-plugins', () => {
    const draft = ['new-name', 'new-source', 'new-root'].map((id) => [id, $(id).value]);
    return pluginStore({ creating: true, draft, preferred: $('new-game').value });
  });
  bindBrowse('new-root', 'directory');
  bindBrowse('new-source', () => ($('new-game').value === 'mod' ? 'mod' : 'directory'));
  click('create', async () => {
    if (!['new-name', 'new-root', 'new-source'].every((id) => $(id).value.trim()))
      throw Error('请填写名称并选择两个位置');
    await send('create', {
      name: $('new-name').value,
      root: $('new-root').value,
      source: $('new-source').value,
      game: $('new-game').value === 'mod' ? 'minecraft' : $('new-game').value,
    });
    $('modal').close();
    await home();
    await operation('scan');
  });
  $('new-name').focus();
}
async function openProject(root) {
  try {
    await send('open', { root });
  } catch (error) {
    const prefix = '请先安装此工程使用的游戏读写器：';
    if (!error.message.startsWith(prefix)) throw error;
    return pluginStore({ required: error.message.slice(prefix.length), root });
  }
  $('modal').close();
  await home();
}
async function openDialog() {
  if (window.desktop) {
    const p = await window.desktop.choose('directory');
    if (p) await openProject(p);
    return;
  }
  popup(
    '打开工程',
    dirField('工程目录', 'open-root') + '<div class="formend"><button id="open-ok">打开</button></div>',
  );
  bindBrowse('open-root', 'directory');
  click('open-ok', () => openProject($('open-root').value));
}
function showHub() {
  $('document').hidden = true;
  $('hub').hidden = false;
  const missing = !Object.keys(state.profiles).length;
  $('hub-plugins').textContent = missing ? '从 ZIP 安装或管理插件' : '管理游戏插件';
  $('new').innerHTML = ic('add') + (missing ? '安装游戏插件' : '新建工程');
  $('recent').innerHTML =
    state.recent
      .map(
        (r, i) =>
          '<button class="recentrow" data-index="' +
          i +
          '">' +
          ic('folder') +
          '<strong>' +
          esc(r.name) +
          '</strong><span>' +
          esc(gameLabel(r.game)) + (state.profiles[r.game] ? '' : ' · 需安装插件') +
          '</span><small>' +
          esc(r.root) +
          '</small></button>',
      )
      .join('') || '<div class="no-recent"><b>第一次使用？</b><p>选择游戏目录，新建一个独立的工程目录。扫描后配置文本模型，点击「一键汉化」即可开始。</p><small>译文和缓存保存在工程内。应用前不会修改游戏文件。</small></div>';
  if (missing && !state.recent.length) {
    $('recent').innerHTML = '<div class="no-recent"><b>先选择要汉化的游戏</b>' +
      '<p>从插件仓库安装彩虹岛韩服或 MC 整合包插件，即可新建工程。已有工程可以直接打开，按提示补装对应插件。</p>' +
      '<small>插件独立更新，译文和缓存仍保存在工程目录。</small></div>';
  }
  $('recent')
    .querySelectorAll('button')
    .forEach((b) => (b.onclick = run(() => openProject(state.recent[Number(b.dataset.index)].root))));
  icons();
}
async function home() {
  const v = await api('home');
  state.profiles = v.profiles;
  state.pluginDirectory = v.pluginDirectory;
  state.pluginErrors = v.pluginErrors;
  state.recent = v.recent;
  clearTimeout(searchTimer);
  $('rows').inert = $('detail').inert = false;
  resetImageBatch();
  state.token = v.token;
  state.project = v.project;
  $('studio').hidden = !v.project;
  $('hub').hidden = !!v.project;
  document.body.classList.toggle('at-home', !v.project);
  $('run-summary').hidden = true;
  $('task-attention').hidden = true;
  $('plan-options').disabled = !v.project;
  $('location').textContent = '';
  $('foot').textContent = v.project ? '就绪' : '选择工程以开始';
  $('title').textContent = '未打开工程';
  $('game').textContent = '';
  state.scope = {};
  state.selected.clear();
  state.current = null;
  state.dirty = false;
  state.offset = 0;
  hintKey = '';
  state.progress = '';
  state.jobLimit = 40;
  $('job-filter').value = '';
  resetJobQueue();
  state.dataProgress = '';
  state.op = '';
  state.output = '';
  state.expanded.clear();
  state.assets = [];
  $('filter').value = '';
  $('search').value = '';
  $('ai-center').disabled = $('terms').disabled = !v.project;
  desk.load(v.project?.config.dockLayout ? JSON.parse(v.project.config.dockLayout) : null);
  for (const id of [
    'scan',
    'queue',
    'build',
    'apply',
    'recover-game',
    'auto-translate',
    'workflow',
    'review-tool',
    'select-page',
    'prev',
    'next',
    'filter',
    'search',
  ])
    $(id).disabled = !v.project;
  if (!v.project) {
    $('tree').innerHTML = '<div class="job-empty">未打开工程</div>';
    $('properties').innerHTML = '<div class="job-empty">选中条目后可查看属性。</div>';
    $('empty').textContent = '打开工程后在此浏览条目。';
    showHub();
    if (v.error) notice(v.error, true);
    return;
  }
  $('hub').hidden = true;
  $('document').hidden = false;

  paintOverview();
  await rows();
  await poll();
}
function paintOverview() {
  const p = state.project;
  renderCoverage(p.counts);
  $('title').textContent = p.name;
  $('game').textContent = gameLabel(p.config.game);
  $('location').textContent = p.root;
  const all = Object.values(p.counts).reduce((a, b) => a + b, 0),
    groups = new Map();
  for (const row of p.groups) {
    if (!groups.has(row.grp)) groups.set(row.grp, []);
    groups.get(row.grp).push(row);
  }
  const nav = (label, count, cls, scope, icon) =>
    '<button class="treeitem ' +
    cls +
    '" data-scope="' +
    esc(JSON.stringify(scope)) +
    '">' +
    ic(icon) +
    '<span>' +
    esc(label) +
    '</span><b>' +
    count.toLocaleString() +
    '</b></button>';
  let html =
    nav('全部资源', all, !state.scope.group ? 'on' : '', {}, 'tree') +
    '<div class="group-label">资源来源</div>';
  for (const [grp, items] of groups) {
    html += nav(
      grp,
      items.reduce((n, v) => n + v.n, 0),
      state.scope.group === grp && !state.scope.reader ? 'on' : '',
      { group: grp },
      'folder',
    );
    if (state.expanded.has(grp))
      for (const item of items) {
        const active = state.scope.reader === item.reader && state.scope.group === grp;
        html += nav(
          readers[item.reader] || item.reader,
          item.n,
          'sub ' + (active && !state.scope.asset ? 'on' : ''),
          { group: grp, reader: item.reader },
          item.reader === 'png' ? 'image' : 'text',
        );
        if (active) {
          for (const file of state.assets)
            html += nav(
              file.path.split('/').pop(),
              '',
              'leaf ' + (state.scope.asset === file.id ? 'on' : ''),
              { group: grp, reader: item.reader, asset: file.id },
              'text',
            );
          if (state.moreAssets)
            html += '<button id="more-assets" class="treeitem leaf">显示更多文件…</button>';
        }
      }
  }
  const treeScroll = $('tree').scrollTop;
  $('tree').innerHTML = html;
  $('tree').scrollTop = treeScroll;
  $('tree')
    .querySelectorAll('[data-scope]')
    .forEach(
      (b) =>
        (b.onclick = run(async () => {
          const scope = JSON.parse(b.dataset.scope);
          if (scope.group && !scope.reader) {
            if (state.expanded.has(scope.group)) state.expanded.delete(scope.group);
            else state.expanded.add(scope.group);
          }
          state.scope = scope;
          if (scope.reader && !scope.asset) await loadAssets(false);
          paintOverview();
          await changeFilter();
        })),
    );
  if ($('more-assets'))
    click('more-assets', async () => {
      await loadAssets(true);
      paintOverview();
    });
  $('sheet-title').textContent = imageBatch?.active
    ? '图片校对'
    : state.scope.entry
      ? '任务条目 · 点击工程目录返回'
      : state.scope.reader
        ? readers[state.scope.reader]
        : state.scope.group || '工程条目';
  const output = state.output || p.config.lastBuild;
  $('output').hidden = !output;
  icons();
}
async function loadAssets(append) {
  const items = await api('assets', { ...state.scope, offset: append ? state.assets.length : 0 });
  state.moreAssets = items.length > 80;
  state.assets = (append ? state.assets : []).concat(items.slice(0, 80));
}
const filters = () => ({ ...state.scope, status: $('filter').value, query: $('search').value.trim() });
async function changeFilter(debounce = false) {
  renderCoverage(state.project.counts);
  clearTimeout(searchTimer);
  ++state.queryId;
  resetImageBatch();
  state.offset = 0;
  state.selected.clear();
  const table = $('rows'),
    detailPanel = $('detail'),
    request = state.queryId;
  table.inert = detailPanel.inert = true;
  async function load() {
    try {
      await rows();
    } finally {
      if (request === filterRequest) table.inert = detailPanel.inert = false;
    }
  }
  filterRequest = request;
  if (debounce === true) searchTimer = setTimeout(run(load), 180);
  else await load();
}
let filterRequest = 0;
async function rows() {
  const seq = ++state.queryId;
  if (imageBatch?.active) return reviewPage(imageBatch, seq);
  const result = await api('rows', { ...filters(), offset: state.offset });
  if (seq !== state.queryId) return;
  state.rows = result.rows;
  state.total = result.total;
  if (!state.rows.length && state.offset) {
    state.offset = 0;
    return rows();
  }
  if (!state.dirty)
    state.current = state.rows.find((r) => r.id === state.current?.id) || state.rows[0] || null;
  renderRows();
  if (!state.dirty) detail();
}
function badge(r) {
  return '<span class="badge b-' + esc(r.status) + '">' + esc(labels[r.status]) + '</span>';
}
function imageAnalysis(meta) {
  if (!meta) return '';
  const type =
    {
      none: '无文字',
      buttons: '多状态按钮',
      atlas: '混合图集',
      ui: '界面文字',
      title: '艺术字',
      illustration: '插画',
    }[meta.kind] || '图片';
  const reuse = meta.cached
    ? ' · 复用整图缓存'
    : meta.reused
      ? ' · 沿用 ' + meta.reused + ' 条译文'
      : '';
  return (
    '<div class="image-analysis"><b>' +
    type +
    reuse +
    '</b><span>' +
    esc(meta.quality || '处理中') +
    (meta.names?.length ? '<br>' + esc(meta.names.slice(0, 6).join(' · ')) + (meta.names.length > 6 ? '…' : '') : '') +
    '</span></div>'
  );
}
async function openImageLink(r) {
  if (state.dirty && !window.confirm('放弃尚未保存的译文？')) return;
  state.dirty = false;
  state.expanded.add(r.grp);
  state.scope = { group: r.grp, reader: r.parent ? 'png' : 'image-text', asset: r.linkedAsset };
  $('search').value = '';
  $('filter').value = '';
  state.current = null;
  await loadAssets(false);
  paintOverview();
  desk.show('entries');
  await changeFilter();
}
function displaySource(r) {
  return r.kind === 'image'
    ? r.path.split('/').pop() + (r.slot !== 'image' ? ' · ' + r.slot.slice(7) : '')
    : r.source;
}
function displayTarget(r) {
  if (r.status === 'no_text') return '已跳过图片生成';
  return r.kind === 'image' ? (r.target ? '已生成译图' : '—') : r.target || r.existing || '—';
}
function renderRows() {
  updateQueueHint();
  $('rows').innerHTML = state.rows
    .map(
      (r) =>
        '<tr tabindex="0" data-id="' +
        r.id +
        '" class="' +
        (r.id === state.current?.id ? 'active' : '') +
        '"><td class="checkbox"><input aria-label="选择条目 ' +
        r.id +
        '" type="checkbox" ' +
        (state.selected.has(r.id) ? 'checked' : '') +
        '></td><td title="' +
        esc(displaySource(r)) +
        '">' +
        esc(displaySource(r)) +
        '</td><td title="' +
        esc(displayTarget(r)) +
        '">' +
        esc(displayTarget(r)) +
        '</td><td>' +
        badge(r) +
        '</td></tr>',
    )
    .join('');
  $('rows')
    .querySelectorAll('tr')
    .forEach((tr, i) => {
      const r = state.rows[i],
        cb = tr.querySelector('input');
      cb.onchange = () => {
        if (cb.checked) state.selected.add(r.id);
        else state.selected.delete(r.id);
        buttons();
      };
      const select = () => {
        if (state.dirty && state.current?.id !== r.id && !window.confirm('放弃尚未保存的译文？')) return;
        state.dirty = false;
        state.current = r;
        if (imageBatch?.active) imageBatch.currentId = r.id;
        renderRows();
        detail();
      };
      tr.onclick = (e) => {
        if (e.target !== cb) select();
      };
      tr.onkeydown = (e) => {
        if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey) select();
      };
    });
  $('empty').hidden = Boolean(state.rows.length);
  $('empty').innerHTML =
    ic('empty') +
    (state.project.config.scanned ? '当前范围没有匹配条目' : '扫描游戏目录后，文本和图片将显示在这里');
  $('leave-review').hidden = !imageBatch?.active;
  if (imageBatch?.active) $('sheet-title').textContent = '图片校对';
  $('count').textContent = state.total.toLocaleString() + (imageBatch?.active ? ' 张' : ' 条');
  $('page-info').textContent =
    (state.rows.length ? state.offset + 1 + '–' + (state.offset + state.rows.length) : '0') +
    ' / ' +
    state.total.toLocaleString();
  $('prev').disabled = !state.offset;
  $('next').disabled = state.offset + 100 >= state.total;
  buttons();
  icons();
}
function buttons() {
  $('selected').disabled = !state.selected.size;
  $('selected').textContent = '重译选中' + (state.selected.size ? ' (' + state.selected.size + ')' : '');
  $('select-page').checked = state.rows.length > 0 && state.rows.every((r) => state.selected.has(r.id));
  $('select-page').indeterminate =
    state.rows.some((r) => state.selected.has(r.id)) && !$('select-page').checked;
}
let activeView,
  activePicture = '',
  detailKey = '';
function imageUrl(r, side) {
  return '/api/editor/image?' + new URLSearchParams({ token: state.token, id: r.id, side, rev: r.rev });
}
function detail() {
  const r = state.current;
  const key = r ? [state.token, r.id, r.rev].join('/') : '';
  if (r && key === detailKey && r.kind === 'image') {
    run(() => prepareImageNav(r))();
    return;
  }
  const pictureKey = r ? [state.token, r.id, r.source].join('/') : '';
  const previous = activePicture.startsWith(state.token + '/') ? activeView?.camera : null;
  const camera = previous ? { ...previous, keepFit: activePicture === pictureKey } : null;
  if (r?.kind !== 'image') resetImageBatch();
  activeView?.destroy();
  activeView = null;
  activePicture = pictureKey;
  detailKey = key;
  $('detail').classList.toggle('image-detail', r?.kind === 'image');
  if (!r) {
    $('doc-name').textContent = '条目对照';
    $('doc-mode').textContent = '';
    $('detail').innerHTML =
      '<div class="detail-empty">' + ic('text') + '从条目浏览器选择文本或图片</div>';
    $('properties').innerHTML = '<div class="job-empty">当前没有选中条目</div>';
    icons();
    return;
  }
  const pic = r.kind === 'image';
  const lang = state.project.config.sourceLanguage;
  const srcLang = [lang.toUpperCase(), new Intl.DisplayNames(['zh-CN'], { type: 'language' }).of(lang)];
  const title = pic || r.parent ? r.path.split('/').pop() + (r.parent ? ' · 图片文字' : '') : r.slot;
  $('doc-name').textContent = r.path;
  $('doc-mode').textContent = pic ? '图像对照' : '文本对照';
  let compare = '';
  if (!pic)
    for (const [side, code, label] of [
      ['source', srcLang[0], srcLang[1] + '原文'],
      ['target', 'ZH', '简体中文'],
    ]) {
      const content =
        side === 'source'
          ? '<div class="source-content">' + esc(r.source) + '</div>'
          : '<textarea id="translation" aria-label="简体中文译文" placeholder="等待 AI 翻译，也可手动输入">' +
            esc(r.target || r.existing) +
            '</textarea>';
      compare +=
        '<div class="language-pane ' +
        (side === 'target' ? 'targetpane' : '') +
        '"><div class="lang-head"><b class="lang-code">' +
        code +
        '</b>' +
        label +
        '</div>' +
        content +
        '</div>';
    }
  $('detail').innerHTML =
    '<div class="comp-head"><strong>' +
    esc(title) +
    '</strong>' +
    badge(r) +
    (pic
      ? '<div class="image-nav"><button id="image-prev" aria-label="上一张" title="上一张（←）">←</button><span id="image-position" aria-live="polite"></span><button id="image-next" aria-label="下一张" title="下一张（→）">→</button></div>'
      : '') +
    '</div>' +
    (pic ? '<div id="image-stage"></div>' : '<div class="compare">' + compare + '</div>') +
    '<div class="detail-actions"><button id="one" class="unchosen">' +
    ic('play') +
    (!r.target && !r.existing ? (pic ? '翻译图片' : '翻译此条') : '重新翻译') +
    '</button>' +
    (!pic ? '<button id="save-edit">保存译文</button>' : '') +
    '<button id="approve" class="primary" ' +
    (pic && !r.target ? 'disabled' : '') +
    '>' +
    ic('review') +
    '通过校对</button></div>';
  if (pic)
    activeView = imageView(
      $('image-stage'),
      { source: imageUrl(r, 'source'), ...(r.target ? { target: imageUrl(r, 'target') } : {}) },
      null,
      camera,
    );
  if (pic) {
    $('image-stage').addEventListener('load', imageNav, true);
    if (r.linkedAsset && r.status !== 'ignored') {
      const edit = document.createElement('button');
      edit.id = 'edit-labels';
      edit.textContent = '编辑图中文字';
      edit.onclick = run(() => editLabels(r));
      $('approve').before(edit);
    }
  }
  if (pic && !r.target) {
    $('one').classList.add('primary');
    $('approve').classList.remove('primary');
  }
  const prop = (label, value) =>
    '<div class="prop-line"><span>' + label + '</span><strong>' + esc(value) + '</strong></div>';
  $('properties').innerHTML =
    '<div class="prop-name">' +
    ic(pic ? 'image' : 'text') +
    esc(pic ? '图片条目' : r.parent ? '图片文字' : '文本条目') +
    '</div>' +
    imageAnalysis(r.analysis) +
    (r.linkedAsset
      ? '<div class="image-link"><button id="image-link">' +
        ic(r.parent ? 'image' : 'text') +
        (r.parent ? '查看所属图片' : '查看图片文字 · ' + r.analysis.count + ' 条') +
        '</button>' +
        (r.parent ? '<span>' + r.positions.length + ' 处位置 · 修改后自动重新排版</span>' : '') +
        '</div>'
      : '') +
    '<div class="prop-title">资源定位</div>' +
    prop('来源', r.grp) +
    prop('读写器', readers[r.reader] || r.reader) +
    prop('资源路径', r.path) +
    (r.positions
      ? prop('原图位置', r.positions.map(([x, y]) => '(' + x + ', ' + y + ')').join(' '))
      : prop('条目键', r.slot)) +
    '<div class="prop-title">校对记录</div>' +
    prop('条目状态', labels[r.status]) +
    prop('修订', String(r.rev)) +
    (r.existing ? prop('自带译文', r.existing) : '') +
    (r.previous && !pic ? prop('上版译文', r.previous) : '') +
    (r.previous && pic
      ? '<img class="picture" alt="上版译图" src="/api/editor/image?' +
        new URLSearchParams({ token: state.token, id: r.id, side: 'previous', rev: r.rev }) +
        '">'
      : '') +
    '<div class="prop-action"><button id="ignore">' +
    (r.status === 'ignored' ? '恢复条目' : '忽略条目') +
    '</button></div>';
  icons();
  if ($('image-link')) click('image-link', () => openImageLink(r));
  if (r.status === 'no_text') {
    $('one').textContent = '仍然翻译此图';
    $('approve').disabled = true;
  }
  if (r.parent) $('save-edit').textContent = '保存并排版';
  async function act(action, data = {}) {
    await send(action, { id: r.id, rev: r.rev, ...data });
    state.dirty = false;
    await refresh();
  }
  if ($('translation')) {
    const syncActions = () => {
      const empty = !$('translation').value.trim();
      $('approve').disabled = empty;
      $('save-edit').disabled = empty || !state.dirty;
      $('one').classList.toggle('primary', empty);
      $('approve').classList.toggle('primary', !empty);
    };
    $('translation').oninput = () => {
      state.dirty = true;
      syncActions();
    };
    syncActions();
    click('save-edit', () => act('edit', { target: $('translation').value }));
  }
  if (pic) {
    click('image-prev', () => stepImage(-1));
    click('image-next', () => stepImage(1));
    $('approve').title = '通过当前图片并继续（Ctrl + Enter）';
    $('approve').setAttribute('aria-keyshortcuts', 'Control+Enter');
    click('approve', () => stepImage(1, true));
    run(() => prepareImageNav(r))();
  } else
    click('approve', async () => {
      if (state.dirty) {
        await send('edit', { id: r.id, rev: r.rev, target: $('translation').value });
        r.rev++;
        state.dirty = false;
      }
      await act('approve');
    });
  if (r.reader === 'png' && r.slot === 'image') {
    const b = document.createElement('button');
    if (!r.target && ['missing', 'changed', 'no_text'].includes(r.status)) {
      const ocr = document.createElement('button');
      ocr.textContent = '仅识图';
      ocr.onclick = run(() => submitOcr({ ids: [r.id] }));
      $('approve').before(ocr);
    }
    b.textContent = '划分翻译区域';
    b.onclick = run(() => regionEditor(r));
    $('approve').before(b);
  }
  click('one', () => queue([r.id], pic ? displaySource(r) : ''));
  click('ignore', () => act(r.status === 'ignored' ? 'restore' : 'ignore'));
}
async function regionEditor(r) {
  popup(
    '划分图片翻译区域',
    '<div id="region-stage"></div><div class="formend"><span id="region-size">拖出要翻译的文字区域</span><button id="region-save" class="primary" disabled>添加区域</button></div>',
  );
  let rect = null;
  const viewer = imageView($('region-stage'), { source: imageUrl(r, 'source') }, (selection) => {
    rect = selection;
    $('region-size').textContent = rect
      ? '位置 ' + rect[0] + ', ' + rect[1] + ' · ' + rect[2] + ' × ' + rect[3] + ' px'
      : '拖出要翻译的文字区域';
    $('region-save').disabled = !rect;
  });
  $('modal').addEventListener('close', viewer.destroy, { once: true });
  click('region-save', async () => {
    await send('region', { id: r.id, rev: r.rev, rect });
    $('modal').close();
    await refresh();
    notice('区域已加入工程条目');
  });
}
async function refresh() {
  const token = state.token;
  const p = await api('overview');
  if (token !== state.token) return;
  state.project = p;
  paintOverview();
  await rows();
}
async function queue(ids, filename = '') {
  const reply = await send('queue', { ids });
  notice(reply.count ? '已加入队列 · ' + (filename || reply.count + ' 条') : '当前范围没有需要提交的条目');
  if (filename && reply.count) {
    $('job-filter').value = '';
    desk.show('jobs');
  }
  state.selected.clear();
  buttons();
  await poll();
}
async function operation(action, data = {}) {
  const job = await send(action, data);
  $('job-filter').value = '';
  desk.show('jobs');
  notice('已加入任务 #' + job.id);
  await poll();
}
async function poll() {
  if (!state.project || $('studio').hidden || state.pending) return;
  state.pending = true;
  const token = state.token;
  try {
    const filter = $('job-filter').value,
      limit = state.jobLimit;
    const v = await api('progress', { state: filter, limit });
    if (filter !== $('job-filter').value || limit !== state.jobLimit) return;
    const liveTest = $('test-stage');
    if (liveTest && v.diagnostics?.[liveTest.dataset.kind])
      liveTest.textContent = v.diagnostics[liveTest.dataset.kind];
    if (token !== state.token) return;
    const finished = state.op && !v.operation;
    state.op = v.operation;
    state.output = v.output;
    $('op-status').textContent =
      v.error || (v.operation === '构建' || v.message.startsWith('构建') ? v.message : '');
    $('op-status').title = v.error || v.message;
    $('op-status').className = v.error ? 'error' : '';
    updateRunSummary(v.jobs);
    const active = v.jobs.filter((j) => ['queued', 'running'].includes(j.state));
    $('scan').disabled = active.some((j) => j.kind === 'scan') || v.operation === '构建';
    $('build').disabled = active.some((j) => j.kind === 'build');
    $('apply').disabled =
      !['latale', 'minecraft'].includes(state.project.config.game) ||
      active.some((j) => j.kind === 'apply');
    $('recover-game').disabled =
      !['latale', 'minecraft'].includes(state.project.config.game) ||
      active.some((j) => ['apply', 'recover'].includes(j.kind));
    $('auto-translate').disabled = active.some((j) => j.kind === 'prepare');
    $('foot').textContent = v.operation || active.find((j) => j.state === 'running')?.name || '就绪';
    state.jobAvailability = v.jobs.filter((j) => !j.kind).map((j) => [j.id, j.state]);
    const visibleJobs = v.filtered || v.jobs;
    const sig = JSON.stringify([filter, limit, visibleJobs]);
    if (state.progress !== sig) {
      state.progress = sig;
      drawJobs(visibleJobs);
    }
    // A path or counter changing during a scan must not re-query the entire project.
    const dataSig = JSON.stringify(
      v.jobs
        .filter((j) =>
          !['running', 'queued'].includes(j.state),
        )
        .map((j) => [j.id, j.state, j.counts.done || 0]),
    );
    const changed = state.dataProgress !== dataSig && (state.dataProgress || dataSig !== '[]');
    state.dataProgress = dataSig;
    if (finished && v.error) notice(v.error, true);
    // Refresh the full project at transitions, not once per batch on large tables.
    const running = active.find((j) => j.state === 'running' && (!j.kind || j.kind === 'workflow'));
    const checkpoint = running && Date.now() - (state.lastOverview || 0) >= 15000;
    if (changed || finished || checkpoint) {
      state.lastOverview = Date.now();
      if (!imageBatch?.active && !imageBatch?.busy) resetImageBatch();
      await refresh();
    }
    updateQueueHint();
    await updateAutoDialog(v.jobs);
    await updateFlow(v.jobs);
  } finally {
    state.pending = false;
  }
}
function jobMetrics(j) {
  const p = j.progress || {},
    n = (v) => Number(v || 0).toLocaleString();
  if (j.kind === 'scan')
    return '新增 ' + n(p.added) + ' 条 · 更新 ' + n(p.updated) + ' 条 · 缓存 ' + n(p.reused) + ' 个来源';
  if (j.kind === 'workflow') return [flowTitles[p.step], p.current].filter(Boolean).join(' · ');
  if (j.kind === 'terms') return p.current || '读取工程语料';
  if (j.kind === 'prepare') return p.current || '等待扫描并匹配旧译';
  if (j.kind === 'import') return '复用 ' + n(p.texts) + ' 条译文 · ' + n(p.pictures) + ' 张译图';
  if (['build', 'apply', 'recover', 'export'].includes(j.kind)) return p.current || '等待执行';
  return '';
}
function atlasDetail(labels) {
  if (!labels?.length) return '';
  const total = labels.reduce((n, item) => n + item.boxes.length, 0);
  return (
    '<details class="atlas-detail"><summary>图片文字 · ' +
    labels.length +
    ' 组 / ' +
    total +
    ' 处位置</summary>' +
    labels
      .map((item) => {
        const positions = item.boxes.map(([x, y]) => '(' + x + ', ' + y + ')').join(' ');
        const note = item.raw !== item.source ? ' · 旧标注校正' : '';
        const hint = (note ? '初次识别为「' + item.raw + '」 · ' : '') + '左上角坐标 ' + positions;
        return (
          '<div title="' +
          esc(hint) +
          '"><span>' +
          esc(item.source) +
          '</span><strong>' +
          esc(item.target) +
          '</strong><span>' +
          item.boxes.length +
          ' 处位置' +
          note +
          (item.fixed ? ' · 字形修正' : '') +
          '</span></div>'
        );
      })
      .join('') +
    '</details>'
  );
}
async function showJobDetail(j) {
  if (j.kind === 'workflow') return flowReport(j.id);
  if (j.kind) {
    const p = j.progress || {};
    popup(
      j.name,
      '<p>' +
        esc(jobLabels[j.state]) +
        ' · ' +
        esc(jobMetrics(j)) +
        '</p>' +
        (p.target ? '<p class="path-display">游戏目录 · ' + esc(p.target) + '</p>' : '') +
        (p.output ? '<p class="path-display">产物目录 · ' + esc(p.output) + '</p>' : '') +
        (p.current && ['scan', 'import'].includes(j.kind) ? '<p>' + esc(p.current) + '</p>' : '') +
        Object.entries(p.skipped || {})
          .map(
            ([reason, n]) =>
              '<div class="taskdetail">' + esc(reason) + ' · ' + Number(n).toLocaleString() + '</div>',
          )
          .join('') +
        (j.error ? '<p class="error">' + esc(j.error) + '</p>' : ''),
    );
    return;
  }
  const items = await api('job-detail', { id: j.id });
  const names = { done: '已完成', pending: '等待处理', failed: '失败', stale: '已跳过' };
  popup(
    '任务明细',
    items
      .map(
        (r) =>
          '<div class="taskdetail"><b>' +
          names[r.state] +
          '</b> ' +
          esc(r.slot) +
          '<small>' +
          esc(r.path) +
          '</small>' +
          imageAnalysis(r.analysis) +
          atlasDetail(r.labels) +
          (r.error ? '<p class="error">' + esc(r.error) + '</p>' : '') +
          '</div>',
      )
      .join('') + (items.length === 100 ? '<p>显示前 100 条，失败项优先。</p>' : ''),
  );
}
function exportDialog() {
  popup(
    '导出翻译成果',
    '<p>将当前工程的译文、译图和术语写入一份可重新导入的成果库。每次导出都会创建独立目录。</p>' +
      dirField('导出位置', 'export-path', state.project.root + '/exports') +
      '<div class="formend"><button id="export-start" class="primary">导出成果库</button></div>',
  );
  bindBrowse('export-path', 'directory');
  click('export-start', async () => {
    await operation('export', { path: $('export-path').value.trim() });
    $('modal').close();
  });
}
function importDialog() {
  popup(
    '导入旧翻译成果',
    '<p>先扫描游戏，再选择旧工作台的版本目录。导入会补齐匹配的译文和验收清单里的成品 PNG，供后续校对。</p>' +
      '<label class="form-field">来源类型<select id="legacy-kind"><option value="directory">旧版本目录或图片交付目录</option><option value="database">成果库或单个 SQLite 翻译库</option></select></label>' +
      dirField('旧成果位置', 'legacy-path') +
      '<div id="legacy-preview" class="result-box" hidden></div><div class="formend"><button id="legacy-start" class="primary">核对成果来源</button></div>',
  );
  bindBrowse('legacy-path', () => $('legacy-kind').value);
  let checked;
  $('legacy-path').oninput = $('legacy-kind').onchange = () => {
    checked = null;
    $('legacy-preview').hidden = true;
    $('legacy-start').textContent = '核对成果来源';
  };
  click('legacy-start', async () => {
    const path = $('legacy-path').value.trim();
    if (!path) throw Error('请选择旧翻译成果的位置');
    if (!checked) {
      const source = await send('import-preview', { path });
      if (!$('legacy-path') || $('legacy-path').value.trim() !== path) return;
      checked = source;
      const el = $('legacy-preview');
      el.hidden = false;
      el.innerHTML =
        '<b>本次导入来源</b>' +
        (source.bundle
          ? [['译文、译图与术语成果库', source.database]]
          : [
              ['译文数据库', source.database],
              ['图片清单', source.manifest],
              ['成品图片', source.patches],
            ]
        )
          .map(
            ([name, file]) => '<div>' + esc(name) + '<small>' + esc(file || '未选择') + '</small></div>',
          )
          .join('');
      $('legacy-start').textContent = '加入导入任务';
      return;
    }
    await send('import', { path, confirmed: checked });
    $('modal').close();
    desk.show('jobs');
    await poll();
  });
}
async function glossary() {
  popup(
    '工程术语库',
    field('搜索术语', 'term-search') +
      '<div id="wordlist" class="wordlist"></div>' +
      field('原词', 'term-source') +
      field('译名', 'term-target') +
      '<label><input type="checkbox" id="term-images" checked> 同步匹配的图片草稿并自动排版（可能调用 AI）</label><br>' +
      '<label><input type="checkbox" id="term-shared"> 共享给相同语言对的其他游戏</label><div class="formend"><button id="term-save" class="primary">保存术语</button></div>',
  );
  let seq = 0;
  async function lookup() {
    const n = ++seq,
      words = await api('terms', { query: $('term-search').value });
    if (n !== seq || !$('wordlist')) return;
    $('wordlist').innerHTML = words
      .map(
        (r, i) =>
          '<div class="wordrow"><span>' +
          esc(r.source) +
          '</span><span>' +
          esc(r.target) +
          '</span><button data-i="' +
          i +
          '">' +
          (r.shared ? '已共享' : '编辑') +
          '</button></div>',
      )
      .join('');
    $('wordlist')
      .querySelectorAll('button')
      .forEach(
        (b) =>
          (b.onclick = () => {
            const w = words[Number(b.dataset.i)];
            $('term-source').value = w.source;
            $('term-target').value = w.target;
            $('term-shared').checked = w.shared;
          }),
      );
  }
  $('term-search').oninput = run(lookup);
  click('term-save', async () => {
    await send('term', {
      source: $('term-source').value,
      target: $('term-target').value,
      shared: $('term-shared').checked,
      syncImages: $('term-images').checked,
    });
    await lookup();
    await refresh();
    notice('术语已保存');
  });
  await lookup();
}
click('dismiss', () => $('modal').close());
click('new', createDialog);
click('open', openDialog);
let menuTimer;
function hideMenu() {
  clearTimeout(menuTimer);
  $('menu-pop').hidden = true;
  document.querySelectorAll('.menulinks [aria-expanded="true"]').forEach(b => b.setAttribute('aria-expanded', 'false'));
}
function menu(anchor, items) {
  hideMenu();
  if (anchor.closest('.menulinks')) anchor.setAttribute('aria-expanded', 'true');
  const m = $('menu-pop');
  m.replaceChildren();
  for (const item of items) {
    if (!item) {
      m.append(document.createElement('hr'));
      continue;
    }
    const btn = document.createElement('button');
    btn.textContent = item[0];
    btn.onclick = run(async () => {
      hideMenu();
      await item[1]();
    });
    m.append(btn);
  }
  m.hidden = false;
  const r = anchor.getBoundingClientRect();
  m.style.left = Math.max(4, Math.min(r.left, innerWidth - m.offsetWidth - 4)) + 'px';
  m.style.top = r.bottom + 2 + 'px';
}
const desk = createDocking((value) => {
  if (state.project) run(() => send('layout', { layout: value }))();
});
function windowMenu(anchor) {
  menu(anchor, [...desk.choices(), null, ['专注翻译视图', desk.focus], ['恢复默认布局', desk.reset]]);
}
click('plugin-menu', () => pluginStore());
click('hub-plugins', () => pluginStore());
function fileMenu() {
  menu($('file-menu'), [
    ['新建翻译工程…', createDialog],
    ['打开工程…', openDialog],
    ...(state.project
      ? [
          ['重新确认一键汉化方案…', () => beginFlow(true)],
          ['导入旧翻译成果…', importDialog],
          ['导出翻译成果…', exportDialog],
          ['导出汉化包', () => operation('build')],
          ...(state.project.config.lastBuild
            ? [
                [
                  '打开最近构建目录',
                  () =>
                    openOutput(
                      state.output || state.project.root + '/builds/' + state.project.config.lastBuild,
                    ),
                ],
              ]
            : []),
          ...(['minecraft', 'latale'].includes(state.project.config.game)
            ? [['还原游戏原件…', () => applyDialog(true)]]
            : []),
        ]
      : []),
    ['插件仓库…', () => pluginStore()],
    ['网络与代理…', () => networkDialog()],
    ...state.recent.map((r) => [r.name, () => openProject(r.root)]),
  ]);
}
click('file-menu', fileMenu);
click('layout-menu', () => windowMenu($('layout-menu')));
click('layout-short', () => windowMenu($('layout-short')));
click('focus', desk.focus);
click('leave-review', leaveImageReview);
click('review-tool', async () => {
  if ((state.current?.kind === 'image' || state.selected.size) && !state.dirty) {
    if (await startImageReview()) return;
  }
  desk.show('entries');
  $('filter').value = 'draft';
  await changeFilter();
});
click('tree-reset', async () => {
  if (!state.project) return;
  state.scope = {};
  paintOverview();
  await changeFilter();
});
const menuItems = {
  terms: [['工程术语库…', glossary], ['AI 术语候选…', () => modelCenter('terms')]],
  'ai-center': [['角色与提示词…', () => modelCenter()], ['模型预设…', () => modelCenter('models')],
    ['任务限制…', () => modelCenter('limits')], ['用量统计…', () => modelCenter('usage')]],
  'plugin-menu': [['管理游戏插件…', () => pluginStore()], ['网络与代理…', () => networkDialog()]],
};
for (const button of document.querySelectorAll('.menulinks button')) {
  const show = () => {
    if (button.disabled || $('modal').open) return;
    if (button.id === 'file-menu') return fileMenu();
    if (button.id === 'layout-menu') return windowMenu(button);
    if (button.id === 'settings') {
      const choices = state.project ? [['文本 AI…', () => settings()], ['图片 AI 与识图…', () => settings(null, 'image')],
        ['翻译方案…', () => settings(null, 'policy')], ['工程与构建…', () => settings(null, 'project')]] : [];
      return menu(button, [...choices, ['网络与代理…', () => networkDialog()]]);
    }
    if (menuItems[button.id]) menu(button, menuItems[button.id]);
  };
  button.setAttribute('aria-expanded', 'false');
  button.addEventListener('pointerenter', e => {
    if (e.pointerType === 'touch') return;
    clearTimeout(menuTimer);
    menuTimer = setTimeout(show, $('menu-pop').hidden ? 180 : 50);
  });
  button.addEventListener('pointerleave', () => {
    clearTimeout(menuTimer);
    menuTimer = setTimeout(hideMenu, 280);
  });
  button.addEventListener('keydown', e => {
    if (e.key !== 'ArrowDown') return;
    e.preventDefault();
    show();
    $('menu-pop').querySelector('button')?.focus();
  });
}
$('menu-pop').onpointerenter = () => clearTimeout(menuTimer);
$('menu-pop').onpointerleave = () => { menuTimer = setTimeout(hideMenu, 280); };
document.addEventListener('pointerdown', e => {
  if (!e.target.closest('#menu-pop')) hideMenu();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') hideMenu();
});
window.addEventListener('blur', hideMenu);

click('settings', () => state.project ? settings() : networkDialog());
click('terms', glossary);
click('ai-center', () => modelCenter());
click('scan', () => operation('scan'));
click('workflow', () => beginFlow());
initWorkbench();
click('auto-translate', startAuto);
click('build', () => operation('build'));
click('apply', () => applyDialog());
click('recover-game', () => applyDialog(true));
initJobQueue();
$('job-filter').onchange = run(async () => {
  drawJobs([]);
  state.progress = '';
  state.jobLimit = 40;
  await poll();
});
click('clear-jobs', () => {
  const filter = $('job-filter').value;
  const which = filter ? jobLabels[filter] : '已完成和已取消';
  popup(
    '清除任务历史',
    '<p>从队列移除' +
      esc(which) +
      '的记录。工程译文、构建产物和可重试任务会保留。</p><div class="formend"><button id="archive-confirm" class="primary">清除记录</button></div>',
  );
  click('archive-confirm', async () => {
    const r = await send('archive-jobs', { state: filter });
    $('modal').close();
    notice('已清除 ' + r.count + ' 条历史');
    await poll();
  });
});
function openOutput(path) {
  if (window.desktop) return window.desktop.showDirectory(path);
  popup('构建输出目录', '<p class="path-display">' + esc(path) + '</p>');
}
function applyDialog(restore = false) {
  const cfg = state.project.config,
    mc = cfg.game === 'minecraft';
  const path = cfg.lastApplyTarget || (mc && /\.(jar|zip)$/i.test(cfg.source) ? '' : cfg.source);
  popup(
    restore ? '还原游戏原件' : '构建并应用',
    '<p>' +
      (restore
        ? '从所选游戏目录的备份还原原件，移除由本工具新增的文件。'
        : mc
          ? '构建资源包和任务文本，校验后写入实例目录，并备份将被替换的文件。首次使用请在游戏内启用 localization-zh_cn 资源包。'
          : '构建并校验 CVOICE.SPF，备份当前原件后应用至游戏目录。请先关闭游戏。') +
      '</p>' +
      dirField(mc ? 'Minecraft 实例目录' : '彩虹岛游戏目录', 'deploy-target', path) +
      (restore ? '<p id="recovery-info" role="status"></p>' : '') +
      '<div class="formend"><button class="primary" id="deploy-confirm">' +
      (restore ? '还原原件' : '构建并应用到此目录') +
      '</button></div>',
  );
  bindBrowse('deploy-target', 'directory');
  if (restore) {
    const input = $('deploy-target'),
      summary = $('recovery-info'),
      submit = $('deploy-confirm');
    let seq = 0;
    async function verify() {
      const n = ++seq,
        target = input.value.trim();
      submit.disabled = true;
      summary.textContent = target ? '正在查找应用记录…' : '请选择曾经应用过汉化的游戏目录';
      if (!target) return;
      try {
        const info = await send('recovery-info', { target });
        if (n === seq) {
          summary.textContent = info.summary;
          submit.disabled = !info.available;
        }
      } catch (e) {
        if (n === seq) summary.textContent = e.message;
      }
    }
    input.addEventListener('input', verify);
    verify();
  }
  click('deploy-confirm', async () => {
    await operation(restore ? 'recover' : 'apply', { target: $('deploy-target').value.trim() });
    $('modal').close();
  });
}
click('queue', () => batchDialog(batchScope()));
click('selected', () => batchDialog({ ...state.scope, ids: [...state.selected] }));
click('prev', async () => {
  state.offset -= 100;
  await rows();
});
click('next', async () => {
  state.offset += 100;
  await rows();
});
$('search').oninput = run(() => changeFilter(true));
$('filter').onchange = run(changeFilter);
$('select-page').onchange = () => {
  for (const r of state.rows)
    if ($('select-page').checked) state.selected.add(r.id);
    else state.selected.delete(r.id);
  renderRows();
};
click('output', async () => {
  const p = state.output || state.project.root + '/builds/' + state.project.config.lastBuild;
  if (window.desktop) await window.desktop.showDirectory(p);
  else notice(p);
});
document.addEventListener('keydown', (e) => {
  if (e.ctrlKey && !$('modal').open) {
    const k = e.key.toLowerCase();
    if (k === 'f' && state.project) {
      e.preventDefault();
      desk.show('entries');
      $('search').focus();
    }
    if (k === 's' && $('save-edit')) {
      e.preventDefault();
      $('save-edit').click();
    }
    if (k === 'n') {
      e.preventDefault();
      createDialog();
    }
    if (k === 'o') {
      e.preventDefault();
      run(openDialog)();
    }
  }
});
icons();
run(home)();
timer = setInterval(run(poll), 1500);
