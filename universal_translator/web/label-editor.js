'use strict';

async function editLabels(parent) {
  const token = state.token;
  const rows = await api('image-labels', { id: parent.id, rev: parent.rev });
  if (token !== state.token || state.current?.id !== parent.id) return;
  if (!rows.length) throw Error('本图没有可编辑的文字');
  popup(
    '编辑图中文字 · ' + parent.path.split('/').pop(),
    '<div id="label-editor"><section id="label-canvas"></section>' +
      '<aside><div class="label-head"><strong>图中文字</strong><span id="label-count"></span></div>' +
      '<input id="label-find" type="search" placeholder="查找原文或译文" aria-label="搜索图中文字">' +
      '<div id="label-rows"></div><div class="label-edit"><div class="label-head"><strong id="label-word"></strong>' +
      '<button id="label-focus">定位</button></div><textarea id="label-target" rows="2" aria-label="修改图片译文"></textarea>' +
      '<small id="label-tip"></small></div></aside></div>' +
      '<div class="label-footer"><span id="label-summary">点击画布中的文字框，或从右侧列表选择。</span>' +
      '<button id="label-reset">撤销本词修改</button><button id="label-save" class="primary" disabled>保存并排版</button></div>',
  );
  const viewer = imageView($('label-canvas'), {
    source: imageUrl(parent, 'source'),
    ...(parent.target ? { target: imageUrl(parent, 'target') } : {}),
  });
  const modal = $('modal'),
    field = $('label-target'),
    list = $('label-rows'),
    save = $('label-save'),
    changes = new Map();
  let current,
    index = 0,
    saving = false;
  const labelValue = (row) => changes.get(row.id) ?? row.target;
  const buttons = new Map();
  function renderRow(row) {
    const button = buttons.get(row.id);
    button.innerHTML =
      '<span>' +
      esc(row.source) +
      '</span><strong>' +
      esc(labelValue(row)) +
      '</strong><small>' +
      row.boxes.length +
      ' 处</small>';
    button.classList.toggle('modified', changes.has(row.id));
  }
  function selectRow(row, locate = false) {
    current = row;
    index = 0;
    if (buttons.get(row.id).hidden) {
      $('label-find').value = '';
      filter();
    }
    for (const [id, btn] of buttons) btn.setAttribute('aria-pressed', String(id === row.id));
    buttons.get(row.id).scrollIntoView({ block: 'nearest' });
    for (const el of $('label-canvas').querySelectorAll('[data-label]'))
      el.classList.toggle('on', Number(el.dataset.label) === row.id);
    $('label-word').textContent = row.source;
    field.value = labelValue(row);
    field.disabled = row.status === 'ignored';
    $('label-tip').textContent = field.disabled
      ? '已忽略，需先在条目浏览器恢复。'
      : row.boxes.length + ' 处共用此译文。Enter 下一条，Ctrl + Enter 一起保存。';
    $('label-focus').textContent = '定位 · ' + row.boxes.length;
    $('label-reset').disabled = !changes.has(row.id);
    if (locate) focusNext();
  }
  function focusNext() {
    viewer.focusBox(current.boxes[index]);
    $('label-focus').textContent = index + 1 + ' / ' + current.boxes.length + ' ›';
    index = (index + 1) % current.boxes.length;
  }
  function filter() {
    const search = $('label-find').value.trim().toLowerCase();
    let visible = 0;
    for (const row of rows) {
      const b = buttons.get(row.id);
      b.hidden = !(row.source + '\n' + labelValue(row)).toLowerCase().includes(search);
      if (!b.hidden) visible++;
    }
    $('label-count').textContent = visible + ' / ' + rows.length + ' 组';
  }
  function changed() {
    if (field.value === current.target) changes.delete(current.id);
    else changes.set(current.id, field.value);
    renderRow(current);
    save.disabled = !changes.size || saving;
    $('label-reset').disabled = !changes.has(current.id);
    $('label-summary').textContent = changes.size
      ? '已改 ' + changes.size + ' 组 · 保存后统一排版，可能调用图片和质检模型。'
      : '点击文字框选中整组，滚轮缩放，中键平移。';
  }
  for (const row of rows) {
    const btn = document.createElement('button');
    btn.onclick = () => selectRow(row, true);
    buttons.set(row.id, btn);
    list.append(btn);
    renderRow(row);
  }
  viewer.annotate(rows, (row) => {
    selectRow(row);
    field.focus();
    field.select();
  });
  filter();
  selectRow(rows[0]);
  $('label-find').oninput = filter;
  field.oninput = changed;
  click('label-focus', focusNext);
  click('label-reset', () => {
    field.value = current.target;
    changed();
  });
  field.onkeydown = (e) => {
    if (e.isComposing || e.key !== 'Enter' || e.shiftKey) return;
    e.preventDefault();
    if (e.ctrlKey) {
      save.click();
      return;
    }
    const visible = rows.filter((r) => !buttons.get(r.id).hidden && r.status !== 'ignored');
    if (!visible.length) return;
    selectRow(visible[(visible.indexOf(current) + 1) % visible.length], true);
    field.select();
  };
  const guard = (e) => {
    if (saving || (changes.size && !confirm('放弃尚未保存的图片文字修改？'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  };
  const dismiss = $('dismiss');
  dismiss.addEventListener('click', guard, true);
  modal.addEventListener('cancel', guard);
  modal.addEventListener(
    'close',
    () => {
      dismiss.removeEventListener('click', guard, true);
      modal.removeEventListener('cancel', guard);
      viewer.destroy();
    },
    { once: true },
  );
  click('label-save', async () => {
    if (saving || !changes.size) return;
    const edits = rows
      .filter((row) => changes.has(row.id))
      .map((row) => ({ id: row.id, rev: row.rev, target: labelValue(row) }));
    if (edits.some((item) => !item.target.trim())) throw Error('图片译文不能为空');
    saving = true;
    save.disabled = true;
    $('label-editor').inert = true;
    try {
      const reply = await send('image-labels', { id: parent.id, rev: parent.rev, changes: edits });
      changes.clear();
      modal.close();
      desk.show('jobs');
      notice('保存 ' + reply.count + ' 组文字，已提交统一排版');
      await refresh();
      await poll();
    } finally {
      saving = false;
      save.disabled = false;
      if ($('label-editor')) $('label-editor').inert = false;
    }
  });
}
