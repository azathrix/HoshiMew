'use strict';

// A review run keeps its ordered IDs. Approving an image must not move the remaining images when
// the original filter was “待校对”. Fetch current revisions in pages when navigating or polling.
let imageBatch = null;
function resetImageBatch() {
  imageBatch = null;
  $('leave-review').hidden = true;
}
function newImageBatch(scope) {
  const batch = {
    key: JSON.stringify(scope),
    ids: [],
    active: false,
    busy: false,
    returnOffset: state.offset,
    currentId: null,
  };
  imageBatch = batch;
  batch.ready = send('image-sequence', scope)
    .then((ids) => {
      batch.ids = ids;
    })
    .catch((error) => {
      if (imageBatch === batch) {
        resetImageBatch();
        if ($('image-position')) $('image-position').textContent = '图片列表读取失败';
      }
      throw error;
    });
  return batch;
}
function imageNav() {
  const pos = $('image-position');
  if (!pos || !state.current) return;
  const b = imageBatch,
    i = b?.ids.indexOf(state.current.id) ?? -1;
  pos.textContent =
    i < 0
      ? '读取图片列表…'
      : '第 ' + (i + 1).toLocaleString() + ' / ' + b.ids.length.toLocaleString() + ' 张';
  $('image-prev').disabled = !b || b.busy || i <= 0;
  $('image-next').disabled = !b || b.busy || i < 0 || i + 1 >= b.ids.length;
  const target = $('image-stage')?.querySelector('[data-side="target"] img');
  const canApprove =
    Boolean(target?.naturalWidth && target.complete) &&
    !['approved', 'ignored'].includes(state.current.status);
  $('approve').disabled = !b || b.busy || i < 0 || !canApprove;
  const label =
    state.current.status === 'approved'
      ? '已通过校对'
      : i >= 0 && i + 1 === b.ids.length
        ? '通过此张'
        : '通过并下一张';
  $('approve').innerHTML = label + (canApprove ? '<kbd aria-hidden="true">Ctrl ↵</kbd>' : '');
}
async function prepareImageNav(r) {
  const scope = filters();
  if (!scope.status && r.status === 'draft') scope.status = 'draft';
  let batch = imageBatch;
  if (
    !batch?.active &&
    (batch?.key !== JSON.stringify(scope) || (batch.ids.length && !batch.ids.includes(r.id)))
  ) {
    batch = newImageBatch(scope);
  }
  imageNav();
  await batch.ready;
  if (batch === imageBatch) imageNav();
}
async function startImageReview() {
  const scope = { ...filters(), status: 'draft' };
  if (state.selected.size) scope.ids = [...state.selected];
  const project = state.token,
    oldBatch = imageBatch;
  const ids = await send('image-sequence', scope);
  if (state.token !== project || imageBatch !== oldBatch) return true;
  if (!ids.length) {
    if (state.current?.kind !== 'image') return false;
    notice(scope.ids ? '勾选的条目中没有待校对图片' : '当前范围没有待校对图片');
    return true;
  }
  const currentId = ids.includes(state.current?.id) ? state.current.id : ids[0];
  imageBatch = {
    key: JSON.stringify(scope),
    ids,
    active: true,
    busy: false,
    returnOffset: oldBatch?.active ? oldBatch.returnOffset : state.offset,
    currentId,
  };
  state.selected.clear();
  state.offset = Math.floor(ids.indexOf(currentId) / 100) * 100;
  desk.show('edit');
  await rows();
  document.querySelector('#image-stage .image-pane:not([hidden])')?.focus({ preventScroll: true });
  return true;
}
async function reviewPage(b, seq) {
  const ids = b.ids.slice(state.offset, state.offset + 100);
  const found = await send('image-page', { ids });
  if (seq !== state.queryId || b !== imageBatch) return;
  if (found.length !== ids.length) {
    const present = new Set(found.map((r) => r.id)),
      gone = new Set(ids.filter((id) => !present.has(id)));
    const at = b.ids.indexOf(b.currentId);
    b.ids = b.ids.filter((id) => !gone.has(id));
    if (!b.ids.length) {
      await leaveImageReview();
      notice('这组图片已从工程中移除');
      return;
    }
    if (gone.has(b.currentId)) b.currentId = b.ids[Math.min(Math.max(at, 0), b.ids.length - 1)];
    state.offset = Math.min(state.offset, Math.floor((b.ids.length - 1) / 100) * 100);
    return rows();
  }
  state.rows = found;
  state.total = b.ids.length;
  state.current = found.find((r) => r.id === b.currentId) || found[0];
  b.currentId = state.current.id;
  renderRows();
  $('rows').querySelector('.active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  detail();
  imageNav();
}
async function leaveImageReview() {
  const offset = imageBatch?.returnOffset || 0;
  resetImageBatch();
  state.offset = offset;
  paintOverview();
  await rows();
}
async function stepImage(direction, approve = false) {
  const b = imageBatch,
    r = state.current;
  const i = b?.ids.indexOf(r?.id) ?? -1;
  if (i < 0 || b.busy) return;
  const next = i + direction;
  if (!approve && (next < 0 || next >= b.ids.length)) return;
  if (approve && $('approve').disabled) return;
  b.busy = true;
  imageNav();
  try {
    if (approve) {
      try {
        await send('approve', { id: r.id, rev: r.rev });
      } catch (error) {
        if (b === imageBatch && state.current?.id === r.id) {
          b.active = true;
          b.currentId = r.id;
          state.offset = Math.floor(i / 100) * 100;
          await rows();
        }
        throw error;
      }
    }
    if (b !== imageBatch || state.current?.id !== r.id) return;
    if (!b.active) b.returnOffset = state.offset;
    b.active = true;
    b.currentId = b.ids[Math.min(next, b.ids.length - 1)];
    state.offset = Math.floor(Math.min(next, b.ids.length - 1) / 100) * 100;
    await rows();
    if (b !== imageBatch) return;
    document.querySelector('#image-stage .image-pane:not([hidden])')?.focus({ preventScroll: true });
    if (approve && next === b.ids.length) notice('最后一张已通过校对');
  } finally {
    b.busy = false;
    if (b === imageBatch) imageNav();
  }
}
document.addEventListener('keydown', (event) => {
  if (
    !$('image-position') ||
    !$('image-position').getClientRects().length ||
    $('modal').open ||
    !$('menu-pop').hidden ||
    event.defaultPrevented ||
    event.isComposing ||
    event.altKey ||
    event.metaKey ||
    event.shiftKey ||
    event.target.closest?.('input,textarea,select,[contenteditable="true"]')
  )
    return;
  const inWorkspace = event.target === document.body || event.target.closest?.('#detail,#rows');
  if (!inWorkspace) return;
  const approve = event.ctrlKey && event.key === 'Enter';
  if (!approve && (event.ctrlKey || !['ArrowLeft', 'ArrowRight'].includes(event.key))) return;
  event.preventDefault();
  if (!event.repeat) run(() => stepImage(event.key === 'ArrowLeft' ? -1 : 1, approve))();
});
