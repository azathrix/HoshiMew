'use strict';

function batchScope() {
  return imageBatch?.active ? { within: imageBatch.ids } : filters();
}
function scopeLabels(scope) {
  const parts = [];
  if (scope.ids) parts.push('已勾选 ' + scope.ids.length.toLocaleString() + ' 条');
  if (scope.entry) parts.push('任务条目 #' + scope.entry);
  if (scope.within) parts.push('当前图片校对组');
  if (scope.group) parts.push(scope.group);
  if (scope.reader) parts.push(readers[scope.reader] || scope.reader);
  if (scope.asset)
    parts.push(
      state.assets.find((a) => a.id === scope.asset)?.path ||
        state.current?.path ||
        '资源 ' + scope.asset,
    );
  if (!parts.length) parts.push('整个工程');
  if (scope.status) parts.push(labels[scope.status]);
  if (scope.query) parts.push('搜索「' + scope.query + '」');
  return parts;
}
let hintKey = '',
  hintTimer;
function updateQueueHint() {
  if (!state.project) return;
  const scope = batchScope(),
    parts = scopeLabels(scope);
  const key = JSON.stringify([
    state.token,
    scope,
    state.dataProgress,
    state.project.counts,
    state.jobAvailability,
  ]);
  if (key === hintKey) return;
  hintKey = key;
  clearTimeout(hintTimer);
  $('queue-label').textContent = '补译…';
  $('queue').title = parts.join(' · ');
  hintTimer = setTimeout(
    run(async () => {
      const counts = await send('queue-preview', scope);
      if (key !== hintKey) return;
      const total = counts.text + counts.image;
      $('queue-label').textContent = total ? '补译 ' + total.toLocaleString() + ' 项' : '暂无待补';
      $('queue').title =
        parts.join(' · ') +
        '｜可提交 ' +
        counts.text.toLocaleString() +
        ' 条文本、' +
        counts.image.toLocaleString() +
        ' 张图片';
    }),
    200,
  );
}
function modelNotice() {
  const options = JSON.parse(state.project.config.aiPolicy || '{}');
  const messages = [];
  if (options.roles?.proof) messages.push('已启用 AI 译文校对，会增加调用');
  if (options.budget)
    messages.push('每个任务的预估费用上限为 ¥' + options.budget + '，文本和图片分开计算');
  return messages.length ? '<p class="batch-rule">' + esc(messages.join('。')) + '。</p>' : '';
}
async function batchDialog(scope) {
  const parts = scopeLabels(scope);
  popup(
    scope.ids ? '重译选中条目' : '批量补译',
    '<div class="batch-scope"><span>本次范围</span><strong>' +
      esc(parts.join(' › ')) +
      '</strong></div>' +
      '<div class="batch-counts"><div><span>文本条目</span><b id="batch-text">…</b></div><div><span>图片条目</span><b id="batch-image">…</b></div></div>' +
      '<p class="batch-rule">' +
      (scope.ids ? '选中条目将重新翻译，成功后进入待校对。' : '只提交缺译或原文已变的条目。') +
      ' 已在排队的相同修订会自动跳过。</p>' +
      '<p id="smart-cost" class="batch-rule" hidden>自动识图会调用视觉模型识别和回读。无文字图片跳过生成，成图不合格最多自动重绘一次。重译图片会重新请求模型。</p>' +
      modelNotice() +
      '<div class="formend"><button id="batch-ocr" hidden>仅识图</button><button id="batch-cancel">取消</button><button class="primary" id="batch-submit" disabled>正在统计…</button></div>',
  );
  const submit = $('batch-submit'),
    token = state.token;
  const current = () => $('modal').open && $('batch-submit') === submit && state.token === token;
  click('batch-cancel', () => $('modal').close());
  let counts;
  async function recount() {
    submit.disabled = true;
    counts = await send('queue-preview', scope);
    if (!current()) return;
    $('batch-text').textContent = counts.text.toLocaleString();
    $('batch-image').textContent = counts.image.toLocaleString();
    $('batch-ocr').hidden = !counts.image;
    const image = JSON.parse(state.project.config.image || '{}');
    $('smart-cost').hidden = !(
      counts.image &&
      (image.smart ?? (!!state.project.config.text && !image.atlas))
    );
    const total = counts.text + counts.image;
    submit.textContent = total ? '提交 ' + total.toLocaleString() + ' 项翻译' : '没有可提交的条目';
    submit.disabled = !total;
  }
  click('batch-ocr', () => submitOcr(scope));
  click('batch-submit', async () => {
    if (submit.disabled) return;
    submit.disabled = true;
    let result;
    try {
      result = await send('queue', { ...scope, expected: counts });
    } catch (error) {
      if (current()) {
        await recount();
        notice(error.message, true);
      }
      return;
    }
    if (token !== state.token) return;
    if (current()) $('modal').close();
    state.selected.clear();
    buttons();
    hintKey = '';
    updateQueueHint();
    notice('已提交 ' + result.count.toLocaleString() + ' 项翻译');
    await poll();
  });
  await recount();
}

async function startAuto() {
  const { id } = await send('prepare', {});
  $('job-filter').value = '';
  desk.show('jobs');
  popup(
    '更新并补译',
    '<div class="batch-scope"><span>准备整个工程</span><strong id="auto-progress">等待任务执行…</strong></div><p>先扫描变更、复用旧成果，再确认要交给 AI 的文本和图片。</p><div class="formend"><button id="background-auto">后台继续</button></div>',
  );
  $('auto-progress').dataset.id = id;
  click('background-auto', () => $('modal').close());
  await poll();
}
async function updateAutoDialog(jobs) {
  const el = $('auto-progress');
  if (!el || !$('modal').open) return;
  const id = Number(el.dataset.id),
    job = jobs.find((j) => j.id === id) || (await api('job-status', { id }));
  if (el !== $('auto-progress') || !$('modal').open) return;
  if (job?.state === 'done') {
    await autoConfirm(job);
    return;
  }
  if (!job) {
    el.textContent = '任务记录已清除';
    return;
  }
  el.textContent =
    job.error ||
    [
      jobLabels[job.state],
      job.progress?.current,
      job.total ? job.counts.done.toLocaleString() + ' / ' + job.total.toLocaleString() : '',
    ]
      .filter(Boolean)
      .join(' · ');
}
async function autoConfirm(job) {
  const cfg = state.project.config,
    stats = job.progress || {};
  popup(
    '确认自动补译',
    '<div class="batch-scope"><span>整个工程 · 本次复用</span><strong>旧成果 ' +
      Number(stats.texts || 0).toLocaleString() +
      ' 条文本、' +
      Number(stats.pictures || 0).toLocaleString() +
      ' 张图片 · 工程内 ' +
      Number(stats.memoryCount || 0).toLocaleString() +
      ' 条</strong></div>' +
      '<div id="auto-kinds" class="auto-kinds"></div><p class="batch-rule">' +
      (cfg.review === 'required'
        ? '当前工程只打包通过校对的条目。'
        : 'AI 译文可直接构建，需要时可再编辑或校对。') +
      ' 开启自动识图时会调用视觉模型回读，异常译图最多重绘一次。' +
      '</p>' +
      modelNotice() +
      '<div class="formend"><button id="auto-settings">翻译设置…</button><button class="primary" id="auto-submit" disabled>正在统计缺译…</button></div>',
  );
  const holder = $('auto-kinds'),
    submit = $('auto-submit'),
    token = state.token;
  const isCurrent = () => holder === $('auto-kinds') && $('modal').open && token === state.token;
  let counts;
  const kinds = () => Array.from(holder.querySelectorAll('input:checked')).map((el) => el.value);
  function total() {
    const n = kinds().reduce((a, k) => a + counts[k], 0);
    submit.disabled = !n;
    submit.textContent = n
      ? '开始自动翻译 · ' + n.toLocaleString() + ' 项'
      : counts.text + counts.image
        ? '请选择已配置的翻译类型'
        : '没有剩余缺译';
  }
  async function recount() {
    submit.disabled = true;
    counts = await send('queue-preview', {});
    if (!isCurrent()) return;
    holder.replaceChildren();
    for (const [k, label, unit] of [
      ['text', '文本', '条'],
      ['image', '图片', '张'],
    ]) {
      const model = JSON.parse(state.project.config[k] || '{}').model,
        panel = document.createElement('label');
      panel.innerHTML =
        '<input type="checkbox" value="' +
        k +
        '"><span>' +
        label +
        '<small>' +
        esc(model || '请先配置模型') +
        '</small></span><b>' +
        counts[k].toLocaleString() +
        ' ' +
        unit +
        '</b>';
      const input = panel.firstElementChild;
      input.disabled = !counts[k] || !model;
      input.checked = !input.disabled;
      input.onchange = total;
      holder.append(panel);
    }
    total();
  }
  click('auto-settings', () =>
    settings(
      () => autoConfirm(job),
      counts?.image && !state.project.config.image && state.project.config.text ? 'image' : 'text',
    ),
  );
  click('auto-submit', async () => {
    const selected = kinds();
    if (submit.disabled || !selected.length) return;
    submit.disabled = true;
    try {
      const result = await send('queue', {
        kinds: selected,
        expected: {
          text: selected.includes('text') ? counts.text : 0,
          image: selected.includes('image') ? counts.image : 0,
        },
      });
      if (!isCurrent()) return;
      $('modal').close();
      desk.show('jobs');
      notice('已提交 ' + result.count.toLocaleString() + ' 项自动翻译');
      await poll();
    } catch (e) {
      if (isCurrent()) {
        await recount();
        notice(e.message, true);
      }
    }
  });
  await recount();
}

async function submitOcr(scope) {
  const payload = { ...scope, kinds: ['image'], ocrOnly: true };
  const expected = await send('queue-preview', payload);
  if (!expected.image) return notice('范围内没有可识别的未译整图');
  if (!confirm('识别 ' + expected.image.toLocaleString() + ' 张未译图片？将调用视觉模型，无字图会自动跳过，不调用绘图模型。')) return;
  const result = await send('queue', { ...payload, expected });
  $('modal').close();
  state.selected.clear();
  buttons();
  notice('已提交 ' + result.count + ' 张图片识字');
  await poll();
}
