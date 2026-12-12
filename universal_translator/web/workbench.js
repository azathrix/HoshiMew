'use strict';

function renderCoverage(counts) {
  const ready = (counts.existing || 0) + (counts.approved || 0) + (counts.draft || 0);
  const total = ready + (counts.missing || 0) + (counts.changed || 0);
  const percent = total ? Math.floor((1000 * ready) / total) / 10 : 0;
  $('coverage-percent').textContent = total ? percent + '%' : '—';
  $('coverage-fill').style.width = percent + '%';
  $('overview-strip').title = '自带译文、草稿和已校对占比。忽略及无文字条目不计入。';
  const stats = $('coverage-stats');
  for (const key of ['missing', 'changed', 'draft', 'approved', 'existing']) {
    let btn = stats.querySelector('[data-status="' + key + '"]');
    if (!btn) {
      btn = document.createElement('button');
      btn.dataset.status = key;
      btn.innerHTML = '<span>' + labels[key] + '</span><b></b>';
      btn.onclick = run(async () => {
        if (state.dirty && !confirm('放弃尚未保存的译文？')) return;
        state.dirty = false;
        state.scope = {};
        $('search').value = '';
        $('filter').value = $('filter').value === key ? '' : key;
        desk.show('entries');
        await changeFilter();
        paintOverview();
      });
      stats.append(btn);
    }
    btn.hidden = !counts[key] && !['draft', 'missing'].includes(key);
    btn.lastChild.textContent = numberFmt(counts[key] || 0);
    btn.title = '查看整个工程的' + labels[key] + '条目';
    btn.setAttribute('aria-pressed', String($('filter').value === key && !Object.keys(state.scope).length));
  }
}

function updateRunSummary(jobs) {
  const active = jobs.find((j) => j.state === 'running') || jobs.find((j) => j.state === 'queued');
  const waiting = jobs.find((j) => j.state === 'paused' && j.progress?.step === 'confirm');
  const paused = waiting || jobs.find((j) => j.state === 'paused');
  const latest = jobs[0];
  const problem = !paused && !active && latest?.actions?.includes('retry') ? latest : null;
  const focus = active || paused || problem || latest;
  const line = $('run-summary');
  line.hidden = !focus;
  if (focus) {
    const u = focus.usage;
    line.textContent = [
      focus.name, jobLabels[focus.state],
      focus.total ? numberFmt(focus.counts.done || 0) + '/' + numberFmt(focus.total) : '',
      u ? numberFmt(u.calls) + ' 次请求' : '',
      u?.cached ? '复用 ' + numberFmt(u.cached) : '',
      u?.tokens ? numberFmt(u.tokens) + ' Token' : '',
    ].filter(Boolean).join('  ·  ');
    line.title = '查看任务 #' + focus.id;
    line.onclick = run(() => showJobDetail(focus));
  }
  const panel = $('task-attention');
  const issue = problem || paused;
  panel.hidden = !issue || Boolean($('job-filter').value) || jobQueue.editing;
  if (panel.hidden) return;
  const confirmation = issue.progress?.step === 'confirm';
  const msg = confirmation ? '等待确认翻译范围' : issue.error || (problem ? '有未完成的条目' : '任务已暂停');
  const key = JSON.stringify([issue.id, issue.state, msg]);
  if (panel.dataset.key === key) return;
  panel.dataset.key = key;
  panel.className = problem ? 'trouble' : '';
  panel.innerHTML = '<button class="issue-description"></button><button class="issue-action"></button>';
  const description = panel.firstChild;
  description.textContent = '#' + issue.id + ' · ' + msg;
  description.title = issue.name + ' · ' + msg;
  description.onclick = run(() => showJobDetail(issue));
  const action = panel.lastChild;
  action.textContent = confirmation ? '确认范围' : problem ? '重试未完成项' : '继续';
  action.onclick = run(async () => {
    if (confirmation) return showJobDetail(issue);
    action.disabled = true;
    try {
      await applyJobAction(problem ? 'retry' : 'resume', [issue.id], 0);
    } finally {
      action.disabled = false;
    }
  });
}

function initWorkbench() {
  click('plan-options', () => beginFlow(true));
  $('search').title = '查找条目 · Ctrl+F';
}
