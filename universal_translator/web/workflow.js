'use strict';

const flowTitles = {
  prepare: '扫描与复用',
  confirm: '确认范围',
  terms: '提取术语',
  translate: '翻译与校对',
  check: '核对结果',
  build: '构建汉化包',
  complete: '完成',
};
function flowSteps(p) {
  const stages = [
    ['prepare', '扫描复用'],
    ['confirm', '确认范围'],
    ['terms', '术语'],
    ['translate', '翻译校对'],
    ['build', '构建'],
    ['complete', '报告'],
  ];
  const current = stages.findIndex(([k]) => k === (p.step === 'check' ? 'translate' : p.step || 'prepare'));
  return (
    '<div class="flow-steps">' +
    stages
      .map(([k, title], i) => {
        const skip = p.plan && ((k === 'terms' && !p.plan.terms) || (k === 'build' && !p.plan.build));
        return (
          '<span class="' +
          (skip ? 'off' : i === current ? 'now' : i < current ? 'passed' : '') +
          '"><b>' +
          (skip ? '–' : i < current ? '✓' : i + 1) +
          '</b>' +
          title +
          '</span>'
        );
      })
      .join('') +
    '</div>'
  );
}
async function beginFlow(configure = false) {
  const { id } = await send('workflow', { configure });
  $('job-filter').value = '';
  desk.show('jobs');
  trackFlow(id);
  await poll();
}
function trackFlow(id) {
  popup(
    '一键汉化 · ' + state.project.name,
    '<section class="flow" id="flow-live" data-id="' +
      id +
      '"><div id="flow-stages"></div><div class="flow-progress"><strong id="flow-label">正在读取进度…</strong><span id="flow-counter"></span><progress id="flow-progress"></progress><p id="flow-resource"></p></div><div class="formend"><button id="flow-pause" disabled>暂停任务</button><button id="flow-hide" class="primary">后台继续</button></div></section>',
  );
  click('flow-hide', () => $('modal').close());
  click('flow-pause', async () => {
    await send('job', { id, action: 'pause' });
    $('flow-pause').disabled = true;
  });
}
async function updateFlow(jobs) {
  const el = $('flow-live');
  if (!el || !$('modal').open) return;
  const id = Number(el.dataset.id),
    job = jobs.find((j) => j.id === id) || (await api('job-status', { id }));
  if (el !== $('flow-live') || !$('modal').open) return;
  if (!job) {
    $('modal').close();
    return;
  }
  const p = job.progress || {};
  if (job.state === 'paused' && p.step === 'confirm') return flowConfirm(job);
  if (!['running', 'queued'].includes(job.state)) return flowReport(id);
  const stages = flowSteps(p);
  if ($('flow-stages').dataset.current !== stages) {
    $('flow-stages').innerHTML = stages;
    $('flow-stages').dataset.current = stages;
  }
  $('flow-label').textContent =
    job.state === 'queued' ? '正在等待前序任务' : p.current || flowTitles[p.step] || '准备中';
  $('flow-counter').textContent = job.total ? numberFmt(job.counts.done) + ' / ' + numberFmt(job.total) : '';
  const meter = $('flow-progress');
  if (job.total) {
    meter.max = job.total;
    meter.value = job.counts.done;
  } else meter.removeAttribute('value');
  $('flow-pause').disabled = !job.actions.includes('pause');
  $('flow-resource').textContent = [
    p.step === 'translate' ? p.resource : '',
    job.usage ? usageLine(job.usage) : '',
    job.usage?.tokens ? numberFmt(job.usage.tokens) + ' Token' : '',
  ]
    .filter(Boolean)
    .join(' · ');
}
function flowEstimate(policy, info, estimate, text, images, extra) {
  const proof = $('flow-proof').checked;
  const batches = (text ? estimate.textCalls : 0) + Math.ceil(extra / estimate.batchSize) * estimate.parallel;
  const terms = $('flow-terms').checked && (text || extra) ? Math.min(3, Math.ceil((text + extra) / 32)) : 0;
  const smart = info('image').smart ?? Boolean(info('text').model && !info('image').atlas);
  const words = batches * (proof ? 2 : 1) + terms;
  const vision = smart ? images * (proof ? 4 : 3) : 0;
  const total = words + vision + images;
  const paid = (role) => (policy.roles?.[role] || info('text')).engine !== 'ollama-cli';
  const translated = batches + (smart ? images : 0);
  const billed =
    (smart ? 2 * images : 0) +
    (paid('text') ? translated : 0) +
    (proof && paid('proof') ? translated : 0) +
    (paid('terms') ? terms : 0);
  const unknown = (billed && !String(policy.textPrice ?? '')) || (images && !String(policy.imagePrice ?? ''));
  const cost = billed * Number(policy.textPrice || 0) + images * Number(policy.imagePrice || 0);
  const minutes = Math.ceil(
    Math.max((5 * (words + vision) + 45 * images) / 60, policy.rpm ? total / policy.rpm : 0),
  );
  const duration = minutes >= 60 ? (minutes / 60).toFixed(1) + ' 小时' : minutes + ' 分钟';
  const covered = estimate.covered;
  const rate =
    covered + text + images ? Math.round((100 * (covered - extra)) / (covered + text + images)) : 0;
  $('flow-estimate').innerHTML = [
    ['预计请求', '约 ' + numberFmt(total) + ' 次'],
    ['预计用时', duration],
    ['估算费用', unknown ? '未设单价' : '¥' + Number(cost.toFixed(6))],
    ['已有覆盖', rate + '%'],
  ]
    .map(([name, value]) => '<span>' + name + '<b>' + value + '</b></span>')
    .join('');
  const note = $('flow-limit');
  note.classList.toggle('warn', Boolean(policy.budget && (unknown || cost > policy.budget)));
  note.textContent =
    (policy.budget
      ? '预算 ¥' +
        policy.budget +
        (unknown ? ' · 请先补齐单价' : cost > policy.budget ? ' · 预计超出预算，达到上限会停止' : '')
      : '未设费用上限') + '。按文本每次 5 秒、绘图每次 45 秒估算，缓存、分批、无字图与补救会影响结果。';
}

async function flowConfirm(job) {
  const id = job.id,
    p = job.progress;
  const token = state.token,
    watch = $('modal').open && $('flow-live');
  const {
    counts,
    signature,
    config: cfg,
    estimate,
    affected,
    selection,
  } = await api('workflow-preview', { id });
  if (state.token !== token || (watch && (!$('modal').open || watch !== $('flow-live')))) return;
  const policy = JSON.parse(cfg.aiPolicy || '{}'),
    old = JSON.parse(cfg.workflowPlan || 'null');
  const roles = policy.roles || {},
    info = (k) => JSON.parse(cfg[k] || '{}');
  const policyText = JSON.parse(cfg.textPolicy || '{}');
  const batching = '每批最多 ' + (policyText.batchSize || 16) + ' 条' +
    (policyText.compact === false ? ' · 兼容格式' : ' · 精简请求');
  const lines = [
    ['text', '文本', '条'],
    ['image', '图片', '张'],
  ]
    .map(([k, name, unit]) => {
      const model = info(k).model;
      return (
        '<label><input id="flow-' +
        k +
        '" type="checkbox" ' +
        (!model ? 'disabled' : (old ? old.kinds.includes(k) : k === 'text' || !counts.text) ? 'checked' : '') +
        '><span>' +
        name +
        '<small>' +
        esc(model || '尚未配置模型') +
        (k === 'text' && model ? ' · ' + batching : '') +
        '</small></span><b>' +
        numberFmt(counts[k]) +
        ' ' +
        unit +
        '</b></label>'
      );
    })
    .join('');
  popup(
    '一键汉化 · 核对本次范围',
    '<section class="flow" id="flow-confirm">' +
      flowSteps(p) +
      (p.duplicateMods?.length
        ? '<div class="flow-alert">同一模组有多个版本，仅读取新版。' +
          esc(p.duplicateMods.join(' · ')) +
          '</div>'
        : '') +
      (p.expandedScope ? '<div class="flow-alert">缺译数量超出上次确认范围，模型尚未调用。</div>' : '') +
      '<div class="flow-summary"><b>整个工程</b><span>沿用 ' +
      numberFmt(p.reused) +
      ' 个来源 · 导入 ' +
      numberFmt(p.texts) +
      ' 条旧译、' +
      numberFmt(p.pictures) +
      ' 张译图 · 工程复用 ' +
      numberFmt(p.memoryCount) +
      ' 条</span></div>' +
      '<div class="scope-actions"><strong>翻译范围</strong><button id="text-only" type="button">只译文本</button><button id="all-kinds" type="button">全部已配置类型</button></div>' +
      '<div class="auto-kinds">' +
      lines +
      '</div>' +
      '<div class="flow-options"><label><input type="checkbox" id="flow-terms" ' +
      (old?.terms ? 'checked' : '') +
      '> 提取术语</label><small>最多 96 个候选，优先使用工程术语。</small>' +
      '<label><input type="checkbox" id="flow-proof" ' +
      (roles.proof ? 'checked disabled' : old?.proof ? 'checked' : '') +
      '> AI 自动校对</label><small>' +
      esc(roles.proof?.model || '沿用文本模型') +
      ' · 复核含义、术语与格式，增加调用，保留草稿状态。</small>' +
      (affected
        ? '<label><input type="checkbox" id="flow-refresh"> 更新旧稿</label><small>另有 ' +
          numberFmt(affected) +
          ' 条模型、提示词或术语变化影响的 AI 文本草稿。仅本次重译。</small>'
        : '') +
      '<label><input type="checkbox" id="flow-reconnect" ' +
      (!old || old.reconnect ? 'checked' : '') +
      '> 断网续跑</label><small>文本请求临时失败后再等 15 秒、60 秒各重连一次，遵循服务限流。</small>' +
      '<label><input type="checkbox" id="flow-build" ' +
      (old?.build === false ? '' : 'checked') +
      '> 完成后构建</label><small>打包全工程' +
      (cfg.review === 'required' ? '已校对的译文' : '有效译文，含草稿') +
      '，保留游戏原件。</small>' +
      '<label><input type="checkbox" id="flow-remember" ' +
      (old ? 'checked' : '') +
      '> 记住方案</label><small>下次直接运行，缺译量增加或配置变更后重新确认。</small></div>' +
      '<div class="flow-cost"><div id="flow-estimate"></div><div id="flow-limit"></div></div>' +
      '<div class="formend"><button id="flow-settings">模型设置…</button><button id="flow-cancel">取消任务</button><button class="primary" id="flow-submit"></button></div></section>',
  );
  const submit = $('flow-submit'),
    kinds = () => ['text', 'image'].filter((k) => $('flow-' + k).checked);
  function tally() {
    const text = $('flow-text').checked ? counts.text : 0;
    const images = $('flow-image').checked ? counts.image : 0;
    if ($('flow-refresh')) $('flow-refresh').disabled = !$('flow-text').checked;
    const extra = $('flow-text').checked && $('flow-refresh')?.checked ? affected : 0;
    const sum = text + images + extra;
    $('flow-terms').disabled = !text && !extra;
    flowEstimate(policy, info, estimate, text, images, extra);
    submit.disabled = !sum && !$('flow-build').checked;
    submit.textContent = sum
      ? '开始汉化 · ' + numberFmt(sum) + ' 项'
      : $('flow-build').checked
        ? '仅构建已有成果'
        : '无待处理项';
  }
  click('text-only', () => {
    $('flow-text').checked = true;
    $('flow-image').checked = false;
    tally();
  });
  $('text-only').disabled = $('flow-text').disabled;
  click('all-kinds', () => {
    for (const id of ['flow-text', 'flow-image']) $(id).checked = !$(id).disabled;
    tally();
  });
  for (const input of document.querySelectorAll('#flow-confirm input')) input.onchange = tally;
  tally();
  click('flow-settings', () =>
    settings(() => flowConfirm(job), !cfg.text ? 'text' : !cfg.image && counts.image ? 'image' : 'text'),
  );
  click('flow-cancel', async () => {
    await send('job', { id, action: 'cancel' });
    $('modal').close();
    await poll();
  });
  click('flow-submit', async () => {
    submit.disabled = true;
    try {
      await send('workflow-confirm', {
        id,
        kinds: kinds(),
        counts,
        signature,
        terms: $('flow-terms').checked,
        proof: $('flow-proof').checked,
        reconnect: $('flow-reconnect').checked,
        refresh: Boolean($('flow-refresh')?.checked),
        affected,
        selection,
        build: $('flow-build').checked,
        remember: $('flow-remember').checked,
      });
      if (submit !== $('flow-submit') || !$('modal').open) return;
      trackFlow(id);
      await poll();
    } catch (err) {
      if (submit === $('flow-submit') && $('modal').open) await flowConfirm(job);
      throw err;
    }
  });
}
async function flowReport(id) {
  const token = state.token,
    watch = $('modal').open && $('flow-live');
  const j = await api('workflow-report', { id });
  if (token !== state.token || (watch && (!$('modal').open || watch !== $('flow-live')))) return;
  if (j.state === 'paused' && j.progress.step === 'confirm') return flowConfirm(j);
  if (['queued', 'running'].includes(j.state)) {
    trackFlow(id);
    return;
  }
  const p = j.progress,
    r = j.results,
    u = j.usage,
    ok = j.state === 'done';
  const omitted =
    p.scope && p.available
      ? Math.max(0, p.available.text + p.available.image - p.scope.text - p.scope.image)
      : 0;
  const stats = [
    ['成功处理', r.done],
    ['跳过无文字', j.skippedImages],
    ['术语候选', p.found],
    ['失败', r.failed],
    ['待处理', r.pending],
    ['版本已变', r.stale],
  ];
  const issues = j.issues
    .map(
      (i) =>
        '<button class="flow-issue" data-entry="' +
        i.entry +
        '"><strong>' +
        esc(i.path.split('/').pop()) +
        ' · ' +
        esc(i.slot) +
        '</strong><span>' +
        esc(i.error) +
        '</span></button>',
    )
    .join('');
  popup(
    '汉化报告 · #' + id,
    '<section class="flow" id="flow-report">' +
      flowSteps(p) +
      '<div class="flow-summary"><b>' +
      esc(jobLabels[j.state]) +
      '</b><span>' +
      esc(p.buildNote || p.current || '') +
      '</span></div>' +
      (j.error ? '<p class="flow-alert">' + esc(j.error) + '</p>' : '') +
      '<div class="flow-stats">' +
      stats
        .map(([name, n]) => '<div><small>' + name + '</small><strong>' + numberFmt(n) + '</strong></div>')
        .join('') +
      '</div>' +
      '<p class="center-note">原有成果复用 ' +
      numberFmt(p.texts) +
      ' 条文本、' +
      numberFmt(p.pictures) +
      ' 张图片 · 扫描时匹配旧译 ' +
      numberFmt(p.memoryCount) +
      ' 条</p>' +
      (j.proof
        ? '<div class="flow-cost">AI 已复核 ' +
          numberFmt(j.proof.reviewed) +
          ' 条 · 调整 ' +
          numberFmt(j.proof.changed) +
          ' 条 · 拦截格式异常 ' +
          numberFmt(j.proof.rejected) +
          ' 条</div>'
        : '') +
      (u ? '<p class="center-note">' + esc(usageLine(u)) +
        (u.tokens ? ' · ' + numberFmt(u.tokens) + ' Token' : u.calls ? ' · 接口未报告用量' : '') +
        '</p>' : '') +
      (omitted ? '<p class="center-note">本次范围外还有 ' + numberFmt(omitted) + ' 项未提交。</p>' : '') +
      (p.excluded ? '<p class="flow-alert">严格校对已排除 ' + numberFmt(p.excluded) + ' 项草稿。</p>' : '') +
      (p.output
        ? '<div class="flow-path">已打包 ' + numberFmt(p.eligible) + ' 条 · ' + esc(p.output) + '</div>'
        : '') +
      (issues
        ? '<p class="center-note">点击定位到原条目。下方最多显示 100 项。</p><div class="flow-issues">' +
          issues +
          '</div>'
        : '') +
      '<div class="formend"><button id="flow-close">关闭</button>' +
      (p.found ? '<button id="flow-candidates">术语候选</button>' : '') +
      (j.actions.includes('retry')
        ? '<button id="flow-stop">结束本次任务</button><button id="flow-ai">AI 中心</button><button class="primary" id="flow-retry">重试未完成项</button>'
        : '') +
      (j.actions.includes('resume') ? '<button class="primary" id="flow-resume">继续任务</button>' : '') +
      (ok && p.output ? '<button class="primary" id="flow-open">打开汉化包</button>' : '') +
      '</div></section>',
  );
  click('flow-close', () => $('modal').close());
  if ($('flow-open')) click('flow-open', () => openOutput(p.output));
  if ($('flow-candidates')) click('flow-candidates', () => modelCenter('terms'));
  if ($('flow-stop'))
    click('flow-stop', async () => {
      if (!confirm('保留已完成条目并结束任务？未完成项可重新补译。')) return;
      await send('job', { id, action: 'cancel' });
      $('modal').close();
      await poll();
    });
  if ($('flow-ai')) click('flow-ai', () => modelCenter());
  for (const action of ['retry', 'resume'])
    if ($('flow-' + action))
      click('flow-' + action, async () => {
        await send('job', { id, action });
        trackFlow(id);
        await poll();
      });
  document.querySelectorAll('.flow-issue').forEach(
    (b) =>
      (b.onclick = run(async () => {
        if (state.dirty && !confirm('放弃尚未保存的译文？')) return;
        $('modal').close();
        state.dirty = false;
        state.scope = { entry: Number(b.dataset.entry) };
        state.current = null;
        $('filter').value = '';
        $('search').value = '';
        paintOverview();
        desk.show('entries');
        await changeFilter();
      })),
  );
}
