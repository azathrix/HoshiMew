'use strict';

const jobActionLabels = { pause: '暂停', resume: '继续', retry: '重试', cancel: '取消', delete: '删除' };
const jobQueue = {
  rows: [],
  selected: new Set(),
  expanded: new Set(),
  nodes: new Map(),
  editing: false,
  busy: false,
  filter: '',
};

function resetJobQueue() {
  jobQueue.editing = jobQueue.busy = false;
  jobQueue.selected.clear();
  jobQueue.expanded.clear();
  drawJobs([]);
}

function drawJobTools() {
  const { rows, selected, editing, busy } = jobQueue;
  const picks = rows.filter((j) => selected.has(j.id));
  $('jobs').inert = busy;
  $('edit-jobs').disabled = busy || (!editing && !rows.length);
  $('edit-jobs').textContent = editing ? '完成' : '编辑';
  $('edit-jobs').setAttribute('aria-pressed', String(editing));
  $('clear-jobs').hidden = editing;
  $('job-selection').hidden = !editing;
  $('selected-job-count').textContent = '已选 ' + picks.length + ' 项';
  const all = $('select-jobs');
  all.checked = !!picks.length && picks.length === rows.length;
  all.indeterminate = picks.length > 0 && picks.length < rows.length;
  all.disabled = !rows.length || busy;
  for (const button of $('job-bulk').children) {
    const action = button.dataset.bulk;
    const count = picks.filter((j) => j.actions.includes(action)).length;
    button.disabled = !count || busy;
    button.textContent = jobActionLabels[action] + (count ? ' ' + count : '');
    button.title = picks.length ? '可' + jobActionLabels[action] + ' ' + count + ' 项' : '请先选择任务';
  }
}

function jobSummary(j) {
  const count = j.counts.done || 0;
  return j.total
    ? count.toLocaleString() + ' / ' + j.total.toLocaleString()
    : j.state === 'running'
      ? '准备中'
      : '—';
}

function makeJobRow(j) {
  const node = document.createElement('div');
  node.className = 'job';
  node.dataset.id = j.id;
  node.innerHTML =
    '<div class="job-line"><input class="job-check" type="checkbox" hidden />' +
    '<button class="job-summary"><span class="job-chevron" aria-hidden="true"></span>' +
    '<strong class="job-title"></strong><span class="jobstate"></span>' +
    '<progress aria-hidden="true"></progress><span class="job-units"></span></button></div>' +
    '<div class="job-body" hidden><div class="job-info"></div><div class="job-links"></div></div>';
  node.querySelector('.job-body').id = 'job-body-' + j.id;
  node.querySelector('.job-summary').setAttribute('aria-controls', 'job-body-' + j.id);
  return node;
}

function jobButton(attribute, label, value = '') {
  return '<button ' + attribute + '="' + esc(value) + '">' + esc(label) + '</button>';
}

function updateJobRow(node, j, latestScan) {
  const { editing, selected, expanded } = jobQueue;
  const open = !editing && expanded.has(j.id);
  node.dataset.state = j.state;
  node.classList.toggle('is-selected', editing && selected.has(j.id));
  const check = node.querySelector('.job-check');
  check.hidden = !editing;
  check.checked = selected.has(j.id);
  check.setAttribute('aria-label', '选择 ' + j.name + '（任务 ' + j.id + '）');
  const toggle = node.querySelector('.job-summary');
  if (editing) {
    toggle.removeAttribute('aria-expanded');
    toggle.setAttribute('aria-pressed', String(check.checked));
  } else {
    toggle.removeAttribute('aria-pressed');
    toggle.setAttribute('aria-expanded', String(open));
  }
  node.querySelector('.job-chevron').hidden = editing;
  const flow = j.kind === 'workflow',
    confirming = flow && j.progress.step === 'confirm' && j.state === 'paused';
  node.querySelector('.job-title').textContent =
    (j.image ? j.name.split(' · ')[0] + ' · ' + j.image.path.split('/').pop() : j.name) +
    (flow && j.state === 'running' && j.progress.step ? ' · ' + flowTitles[j.progress.step] : '');
  toggle.title = (j.image?.path || j.name) + ' · #' + j.id;
  node.querySelector('.jobstate').textContent = j.stopping
    ? '正在停止'
    : confirming
      ? '待确认'
      : jobLabels[j.state];
  node.querySelector('.job-units').textContent = jobSummary(j);
  const progress = node.querySelector('progress');
  progress.max = j.total || 1;
  if (j.total || j.state !== 'running') progress.value = j.counts.done || 0;
  else progress.removeAttribute('value');
  const body = node.querySelector('.job-body');
  body.hidden = !open;
  if (!open) return;

  const stage = j.stopping
    ? j.progress.current
    : j.stage
      ? j.stage + ' · ' + j.seconds + ' 秒'
      : j.state === 'queued'
        ? '等待前序任务完成'
        : '';
  const metrics = jobMetrics(j);
  const current =
    ['scan', 'import'].includes(j.kind) && j.state === 'running' && !j.stopping
      ? j.progress.current
      : '';
  const info = body.querySelector('.job-info');
  info.innerHTML =
    [
      j.image ? j.image.path + (j.image.slot === 'image' ? '' : ' · 区域 ' + j.image.slot.slice(7)) : '',
      j.image?.translated ? '已生成工程译图 · 游戏内生效需构建并应用' :
        j.withoutText != null ? '发现文字 ' + ((j.counts.done || 0) - j.withoutText) + ' 张 · 跳过无字图 ' + j.withoutText + ' 张' :
          j.image?.status === 'no_text' ? '未识别到文字，已保留原图' : '',
      stage,
      metrics !== stage ? metrics : '',
      current,
      j.usage ? usageLine(j.usage) : '',
      j.counts.stale ? j.counts.stale + ' 条已更新或移除' : '',
    ]
      .filter(Boolean)
      .map((line) => '<div>' + esc(line) + '</div>')
      .join('') + (j.error ? '<div class="error">' + esc(j.error) + '</div>' : '');
  const buttons = [
    jobButton(
      'data-detail',
      confirming
        ? '确认范围…'
        : flow
          ? ['queued', 'running'].includes(j.state)
            ? '查看进度'
            : '汉化报告'
          : '任务明细',
      j.id,
    ),
  ];
  if (j.image?.active) buttons.unshift(jobButton('data-job-image', j.image.translated ? '查看译图' : '定位图片', j.image.id));
  if (j.progress?.output) buttons.push(jobButton('data-output', '打开本次产物', j.progress.output));
  if (j.kind === 'prepare' && j.state === 'done')
    buttons.push(jobButton('data-auto-result', '查看剩余缺译…', j.id));
  if (j === latestScan && j.state === 'done')
    buttons.push(
      jobButton('data-import-result', '导入旧成果…'),
      jobButton('data-fill-result', '翻译剩余缺项…'),
      jobButton('data-export-result', '导出成果…'),
    );
  for (const action of j.actions.filter((a) => a !== 'delete'))
    buttons.push(jobButton('data-act', jobActionLabels[action], action));
  const links = body.querySelector('.job-links'),
    html = buttons.join('');
  if (links.rendered !== html) {
    links.innerHTML = html;
    links.rendered = html;
  }
}

function drawJobs(rows) {
  const filter = $('job-filter').value;
  if (jobQueue.filter !== filter) jobQueue.selected.clear();
  jobQueue.filter = filter;
  jobQueue.rows = rows;
  const list = $('jobs');
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  const ids = new Set(rows.map((j) => j.id));
  for (const id of jobQueue.selected) if (!ids.has(id)) jobQueue.selected.delete(id);
  for (const [id, node] of jobQueue.nodes)
    if (!ids.has(id)) {
      node.remove();
      jobQueue.nodes.delete(id);
    }
  const latestScan = rows.find((j) => j.kind === 'scan');
  list.querySelector('.job-empty')?.remove();
  rows.forEach((j, index) => {
    let node = jobQueue.nodes.get(j.id);
    if (!node) {
      node = makeJobRow(j);
      jobQueue.nodes.set(j.id, node);
    }
    if (list.children[index] !== node) list.insertBefore(node, list.children[index] || null);
    updateJobRow(node, j, latestScan);
  });
  if (focused?.isConnected && document.activeElement === document.body && !list.inert)
    focused.focus({ preventScroll: true });
  if (!rows.length)
    list.innerHTML =
      '<div class="job-empty">' +
      (filter
        ? '没有「' + esc(jobLabels[filter]) + '」任务'
        : '暂无任务。扫描、导入、翻译和构建的进度会显示在这里。') +
      '</div>';
  $('job-count').textContent = rows.length ? rows.length + ' 项' : '';
  $('more-jobs').hidden = rows.length !== state.jobLimit || state.jobLimit >= 500;
  $('clear-jobs').disabled =
    !rows.some((j) => ['done', 'cancelled'].includes(j.state)) &&
    (filter !== '' || rows.length < state.jobLimit);
  drawJobTools();
}

async function applyJobAction(action, ids, skippedAtSelection) {
  const token = state.token;
  if (jobQueue.busy || !ids.length) return;
  jobQueue.busy = true;
  drawJobTools();
  try {
    const result = await send('jobs-control', { action, ids });
    if (state.token !== token) return;
    const reasons = Object.values(result.skipped);
    const skipped = skippedAtSelection + reasons.length;
    notice(
      jobActionLabels[action] +
        '操作已受理 ' +
        result.changed.length +
        ' 项' +
        (skipped ? '，跳过 ' + skipped + ' 项' : '') +
        (reasons.length ? ' · ' + reasons[0] : ''),
    );
    await poll();
  } finally {
    if (state.token === token) {
      jobQueue.busy = false;
      drawJobTools();
    }
  }
}

function bulkJobAction(action) {
  const picks = jobQueue.rows.filter((j) => jobQueue.selected.has(j.id));
  const eligible = picks.filter((j) => j.actions.includes(action));
  const ids = eligible.map((j) => j.id);
  if (!ids.length) return;
  const skip = picks.length - ids.length;
  if (!['delete', 'cancel'].includes(action)) return applyJobAction(action, ids, skip);
  const label = jobActionLabels[action];
  const unfinished = eligible.filter((j) => !['done', 'cancelled'].includes(j.state)).length;
  popup(
    label + '选中任务',
    '<p>将' +
      label +
      ' ' +
      ids.length +
      ' 项任务。' +
      (skip ? '另有 ' + skip + ' 项因当前状态跳过。' : '') +
      '</p><p>' +
      (unfinished ? unfinished + ' 项未完成任务将停止后续处理。' : '') +
      (action === 'delete' ? '任务记录将从队列移除。' : '取消后可从工程重新提交未完成的条目。') +
      '已写入工程的译文、译图和构建产物会保留。</p><div class="formend"><button id="keep-jobs">返回</button>' +
      '<button id="confirm-job-action" class="primary">确认' +
      label +
      ' ' +
      ids.length +
      ' 项</button></div>',
  );
  $('keep-jobs').onclick = () => $('modal').close();
  $('keep-jobs').focus();
  const token = state.token;
  click('confirm-job-action', async () => {
    $('modal').close();
    if (token === state.token) await applyJobAction(action, ids, skip);
  });
}

function initJobQueue() {
  const render = () => drawJobs(jobQueue.rows);
  $('job-bulk').innerHTML = Object.entries(jobActionLabels)
    .map(([a, label]) => jobButton('data-bulk', label, a))
    .join('');
  $('job-bulk').onclick = run((event) => {
    if (event.target.dataset.bulk) return bulkJobAction(event.target.dataset.bulk);
  });
  click('more-jobs', async () => {
    state.jobLimit = Math.min(500, state.jobLimit + 40);
    await poll();
  });
  click('edit-jobs', () => {
    jobQueue.editing = !jobQueue.editing;
    jobQueue.selected.clear();
    render();
  });
  $('select-jobs').onchange = () => {
    if ($('select-jobs').checked) jobQueue.selected = new Set(jobQueue.rows.map((j) => j.id));
    else jobQueue.selected.clear();
    render();
  };
  $('jobs').onclick = run(async (event) => {
    const button = event.target.closest('button,input'),
      node = button?.closest('.job');
    if (!node) return;
    const j = jobQueue.rows.find((job) => job.id === Number(node.dataset.id));
    if (!j) return;
    if (button.matches('.job-summary,.job-check')) {
      if (jobQueue.editing && jobQueue.busy) return;
      const chosen = jobQueue.editing ? jobQueue.selected : jobQueue.expanded;
      if (chosen.has(j.id)) chosen.delete(j.id);
      else chosen.add(j.id);
      render();
    } else if (button.hasAttribute('data-job-image')) {
      if (state.dirty && !confirm('放弃尚未保存的译文？')) return;
      state.dirty = false;
      state.current = null;
      state.scope = { entry: j.image.id };
      $('filter').value = $('search').value = '';
      await changeFilter();
      paintOverview();
      desk.show('entries');
      desk.show('edit');
    } else if (button.hasAttribute('data-detail')) await showJobDetail(j);
    else if (button.hasAttribute('data-output')) await openOutput(j.progress.output);
    else if (button.hasAttribute('data-auto-result')) await autoConfirm(j);
    else if (button.hasAttribute('data-import-result')) importDialog();
    else if (button.hasAttribute('data-fill-result')) await batchDialog({});
    else if (button.hasAttribute('data-export-result')) exportDialog();
    else if (button.dataset.act) await applyJobAction(button.dataset.act, [j.id], 0);
  });
}
