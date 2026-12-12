'use strict';
function createDocking(onSave) {
  const area = document.getElementById('workarea'),
    parking = document.getElementById('parking'),
    layer = document.getElementById('floating');
  const panels = {
    tree: ['工程资源', 'folder', 'left'],
    edit: ['翻译视图', 'text', 'middle'],
    inspect: ['检查器', 'inspect', 'right'],
    entries: ['条目浏览器', 'table', 'lower'],
    jobs: ['任务队列', 'queue', 'bottom'],
  };
  const names = { left: '左栏', middle: '中央', right: '右栏', lower: '左下', bottom: '右下' };
  const zones = Object.fromEntries(
    [...area.querySelectorAll('[data-zone]')].map((n) => [n.dataset.zone, n]),
  );
  const bodies = Object.fromEntries(
    Object.keys(panels).map((id) => [id, document.getElementById('panel-' + id)]),
  );
  const clamp = (n, a, b) =>
    Math.round(Math.max(a, Math.min(Number.isFinite(n) ? n : a, Math.max(a, b))));
  function defaults() {
    return {
      places: Object.fromEntries(Object.entries(panels).map(([id, p]) => [id, p[2]])),
      active: {},
      rects: {},
      last: {},
      order: Object.keys(panels),
      sizes: {},
    };
  }
  let layout = defaults(),
    max = '',
    gesture = null,
    raised = 3;
  const panelAt = (id) => layout.places[id];
  function button(text, title, fn, cls = '') {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = text;
    b.title = title;
    b.setAttribute('aria-label', title);
    b.className = cls;
    b.onclick = fn;
    return b;
  }
  function rect(id, initial = {}) {
    const w = clamp(initial.w || 380, Math.min(235, area.clientWidth), area.clientWidth - 6);
    const h = clamp(initial.h || 290, Math.min(120, area.clientHeight), area.clientHeight - 6);
    return {
      x: clamp(initial.x ?? 60, 0, area.clientWidth - w),
      y: clamp(initial.y ?? 38, 0, area.clientHeight - h),
      w,
      h,
    };
  }
  function applyRect(node, r) {
    Object.assign(node.style, {
      left: r.x + 'px',
      top: r.y + 'px',
      width: r.w + 'px',
      height: r.h + 'px',
    });
  }
  function save() {
    onSave(structuredClone(layout));
  }
  function move(id, zone, before) {
    max = '';
    layout.places[id] = zone;
    layout.last[id] = zone;
    layout.active[zone] = id;
    layout.order = layout.order.filter((v) => v !== id);
    const idx = layout.order.indexOf(before);
    layout.order.splice(idx < 0 ? layout.order.length : idx, 0, id);
    render();
    save();
  }
  function float(id, x, y) {
    const home = panelAt(id);
    if (zones[home]) layout.last[id] = home;
    layout.places[id] = 'float';
    max = '';
    layout.rects[id] = rect(id, { ...layout.rects[id], x, y });
    render();
    save();
  }
  function hide(id) {
    if (zones[panelAt(id)]) layout.last[id] = panelAt(id);
    layout.places[id] = 'hidden';
    max = '';
    render();
    save();
  }
  function show(id) {
    if (panelAt(id) === 'hidden') {
      move(id, layout.last[id] || panels[id][2]);
      return;
    }
    if (zones[panelAt(id)]) layout.active[panelAt(id)] = id;
    max = '';
    render();
    save();
  }
  function maximize(id) {
    max = max === id ? '' : id;
    if (zones[panelAt(id)]) layout.active[panelAt(id)] = id;
    render();
  }
  function header(host, ids, active, floating = false) {
    const bar = document.createElement('div');
    bar.className = 'docktabs';
    host.append(bar);
    for (const id of ids) {
      const tab = button(
        '',
        panels[id][0] + ' · 拖动标签以停靠',
        () => show(id),
        'paneltab' + (id === active ? ' chosen' : ''),
      );
      tab.dataset.panel = id;
      const icon = document.createElement('i');
      icon.dataset.icon = panels[id][1];
      tab.append(icon, document.createTextNode(panels[id][0]));
      tab.onpointerdown = (e) => beginDrag(e, id);
      tab.ondblclick = () => maximize(id);
      const group = document.createElement('div');
      group.className = 'dock-tab' + (id === active ? ' chosen' : '');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', panels[id][0]);
      group.dataset.tab = id;
      group.append(
        tab,
        button(
          floating ? '↙' : '↗',
          floating ? '停靠面板' : '浮动面板',
          () =>
            floating
              ? move(id, layout.last[id] || panels[id][2])
              : float(id, Math.round(area.clientWidth * 0.35), 45),
          'dock-control',
        ),
        button(max === id ? '❐' : '□', '最大化或还原面板', () => maximize(id), 'dock-control'),
        button('×', '关闭面板', () => hide(id), 'dock-control close-tab'),
      );
      bar.append(group);
    }
    const gap = document.createElement('span');
    gap.className = 'tab-space';
    bar.append(gap);
    gap.onpointerdown = (e) => beginDrag(e, active);
    bar.addEventListener(
      'wheel',
      (e) => {
        if (!e.deltaY || bar.scrollWidth <= bar.clientWidth) return;
        e.preventDefault();
        bar.scrollLeft += e.deltaY;
      },
      { passive: false },
    );
    requestAnimationFrame(() => {
      const group = bar.querySelector('.dock-tab.chosen');
      if (group && bar.scrollWidth > bar.clientWidth)
        bar.scrollLeft = Math.max(
          0,
          group.offsetLeft + Math.min(group.offsetWidth, bar.clientWidth) - bar.clientWidth,
        );
    });
  }
  function render() {
    Object.values(bodies).forEach((n) => parking.append(n));
    layer.replaceChildren();
    for (const [zone, host] of Object.entries(zones)) {
      host.replaceChildren();
      const ids = layout.order.filter((id) => panelAt(id) === zone);
      if (!ids.includes(layout.active[zone])) layout.active[zone] = ids[0] || '';
      const active = layout.active[zone];
      host.classList.toggle('vacant', !active);
      host.classList.toggle('maxpanel', !!max && active === max);
      if (!active) continue;
      header(host, ids, active);
      host.append(bodies[active]);
    }
    for (const id of layout.order.filter((i) => panelAt(i) === 'float')) {
      const host = document.createElement('div');
      host.className = 'floatbox';
      host.dataset.float = id;
      layer.append(host);
      applyRect(host, rect(id, layout.rects[id]));
      host.onpointerdown = () => {
        host.style.zIndex = String(++raised);
      };
      host.classList.toggle('maxpanel', max === id);
      header(host, [id], id, true);
      host.append(bodies[id]);
      const grip = document.createElement('div');
      grip.className = 'float-resize';
      grip.title = '拖动调整浮窗';
      host.append(grip);
      grip.onpointerdown = (e) => {
        const base = rect(id, layout.rects[id]);
        pointer(
          e,
          (x, y) => {
            layout.rects[id] = rect(id, {
              ...base,
              w: clamp(base.w + x, 180, area.clientWidth - base.x),
              h: clamp(base.h + y, 100, area.clientHeight - base.y),
            });
            applyRect(host, layout.rects[id]);
          },
          save,
        );
      };
    }
    area.classList.toggle('has-max', !!max);
    sizes();
    if (typeof icons === 'function') icons();
  }
  function sizes() {
    const w = area.clientWidth,
      h = area.clientHeight,
      s = layout.sizes;
    const has = (z) => !!layout.active[z];
    const l = has('left') ? clamp(s.left ?? w * 0.188, 135, w * 0.36) : 0;
    const r = has('right') ? clamp(s.right ?? w * 0.217, 155, w * 0.36) : 0;
    const bh = has('bottom') || has('lower') ? clamp(s.height ?? h * 0.36, 85, h * 0.75) : 0;
    const bl = !has('lower') ? 0 : !has('bottom') ? w : clamp(s.lower ?? w * 0.57, 155, w - 155);
    const middle = has('middle');
    Object.entries({ left: l, right: r, lower: bl, height: bh }).forEach(([k, v]) =>
      area.style.setProperty('--z-' + k, v + 'px'),
    );
    area.classList.toggle('no-middle', !middle);
    for (const g of area.querySelectorAll('[data-split]')) {
      const key = g.dataset.split;
      g.hidden = key === 'height' ? !bh : key === 'lower' ? !has('bottom') || !has('lower') : !has(key);
    }
    const lower = area.querySelector('.lowerband');
    lower.hidden = !bh;
  }
  // Track gestures on the document so changing a panel's parent never loses the pointer.
  function pointer(e, update, end, cancel = end) {
    if (e.button !== 0) return;
    e.preventDefault();
    const x = e.clientX,
      y = e.clientY,
      id = e.pointerId;
    const onMove = (ev) => {
      if (ev.pointerId === id) update(ev.clientX - x, ev.clientY - y, ev);
    };
    const clean = () => {
      document.removeEventListener('pointermove', onMove);
      document.removeEventListener('pointerup', up);
      document.removeEventListener('pointercancel', abort);
      window.removeEventListener('blur', abort);
      document.removeEventListener('keydown', key);
      document.body.classList.remove('moving');
    };
    const up = (ev) => {
      if (ev.pointerId !== id) return;
      clean();
      end(ev);
    };
    const abort = () => {
      clean();
      cancel();
    };
    const key = (ev) => {
      if (ev.key === 'Escape') abort();
    };
    document.addEventListener('pointermove', onMove);
    document.addEventListener('pointerup', up);
    document.addEventListener('pointercancel', abort);
    window.addEventListener('blur', abort);
    document.addEventListener('keydown', key);
  }
  const map = document.getElementById('dropmap'),
    tag = document.getElementById('drag-tag');
  function dragTargets() {
    map.replaceChildren();
    map.hidden = false;
    const a = area.getBoundingClientRect();
    for (const [key, zone] of Object.entries(zones)) {
      const b = zone.getBoundingClientRect(),
        g = document.createElement('div');
      g.dataset.drop = key;
      g.className = 'target';
      let x = b.left - a.left + b.width / 2,
        y = b.top - a.top + Math.min(50, b.height / 2);
      if (zone.classList.contains('vacant') || b.width < 30 || b.height < 30) {
        const coords = {
          left: [0.1, 0.25],
          middle: [0.5, 0.23],
          right: [0.9, 0.25],
          lower: [0.23, 0.84],
          bottom: [0.76, 0.84],
        }[key];
        x = a.width * coords[0];
        y = a.height * coords[1];
      }
      g.style.left = clamp(x, 60, a.width - 60) + 'px';
      g.style.top = clamp(y, 20, a.height - 20) + 'px';
      g.textContent = '停靠到' + names[key];
      map.append(g);
    }
  }
  function targetAt(x, y, id) {
    const found = document.elementFromPoint(x, y);
    const guide = found?.closest('[data-drop]');
    if (guide) return { zone: guide.dataset.drop };
    const tab = found?.closest('.dock-tab'),
      zone = found?.closest('[data-zone]');
    if (!zone || found.closest('.floatbox')) return null;
    if (tab) return { zone: zone.dataset.zone, before: tab.dataset.tab };
    if (zone.dataset.zone === panelAt(id) || zone.dataset.zone === 'middle') return null;
    return { zone: zone.dataset.zone };
  }
  function clear() {
    gesture = null;
    map.hidden = true;
    tag.hidden = true;
    area.classList.remove('dragging');
    area.querySelectorAll('.drop-on').forEach((n) => n.classList.remove('drop-on'));
  }
  function beginDrag(e, id) {
    if (e.button !== 0 || !id) return;
    const start = panelAt(id) === 'float' ? layout.rects[id] : null;
    let moved = false,
      last = null;
    const a = area.getBoundingClientRect();
    pointer(
      e,
      (dx, dy, ev) => {
        if (!moved && Math.hypot(dx, dy) < 5) return;
        if (!moved) {
          moved = true;
          gesture = id;
          dragTargets();
          area.classList.add('dragging');
          document.body.classList.add('moving');
          tag.hidden = false;
        }
        last = ev.shiftKey ? null : targetAt(ev.clientX, ev.clientY, id);
        area.querySelectorAll('.drop-on').forEach((n) => n.classList.remove('drop-on'));
        if (last) zones[last.zone].classList.add('drop-on');
        tag.textContent = panels[id][0] + '  ·  ' + (last ? '停靠到' + names[last.zone] : '浮动');
        tag.style.left = clamp(ev.clientX - a.left + 12, 0, a.width - 140) + 'px';
        tag.style.top = clamp(ev.clientY - a.top + 14, 0, a.height - 30) + 'px';
      },
      (ev) => {
        if (!moved) {
          if (zones[panelAt(id)] && layout.active[panelAt(id)] !== id) show(id);
          return;
        }
        clear();
        if (last) move(id, last.zone, last.before);
        else
          float(
            id,
            start ? start.x + ev.clientX - e.clientX : ev.clientX - a.left - 70,
            start ? start.y + ev.clientY - e.clientY : ev.clientY - a.top - 12,
          );
      },
      clear,
    );
  }
  for (const grip of area.querySelectorAll('[data-split]')) {
    grip.onpointerdown = (e) => {
      const k = grip.dataset.split,
        style = getComputedStyle(area),
        start = parseFloat(style.getPropertyValue('--z-' + k)),
        previous = layout.sizes[k];
      pointer(
        e,
        (dx, dy) => {
          document.body.classList.add('moving');
          layout.sizes[k] = Math.round(start + (k === 'height' ? -dy : k === 'right' ? -dx : dx));
          sizes();
        },
        save,
        () => {
          if (previous === undefined) delete layout.sizes[k];
          else layout.sizes[k] = previous;
          sizes();
        },
      );
    };
  }
  function load(value) {
    max = '';
    layout = defaults();
    if (value && typeof value === 'object') {
      for (const id of Object.keys(panels)) {
        const zone = value.places?.[id];
        if (Object.hasOwn(zones, zone) || ['float', 'hidden'].includes(zone)) layout.places[id] = zone;
        if (Object.hasOwn(zones, value.last?.[id])) layout.last[id] = value.last[id];
        if (value.rects?.[id]) layout.rects[id] = rect(id, value.rects[id]);
      }
      for (const key of Object.keys(zones))
        if (panels[value.active?.[key]]) layout.active[key] = value.active[key];
      if (Array.isArray(value.order))
        layout.order = [
          ...new Set([...value.order.filter((k) => Object.hasOwn(panels, k)), ...layout.order]),
        ];
      for (const k of ['left', 'right', 'lower', 'height'])
        if (Number.isFinite(value.sizes?.[k])) layout.sizes[k] = value.sizes[k];
    }
    render();
  }
  new ResizeObserver(() => {
    if (!gesture) {
      sizes();
      for (const host of layer.children)
        applyRect(host, rect(host.dataset.float, layout.rects[host.dataset.float]));
    }
  }).observe(area);
  return {
    load,
    show,
    focus: () => {
      if (panelAt('edit') === 'hidden') show('edit');
      maximize('edit');
    },
    reset: () => {
      load(null);
      save();
    },
    choices: () =>
      Object.entries(panels).map(([id, p]) => [
        (panelAt(id) === 'hidden' ? '＋ ' : '✓ ') + p[0],
        () => (panelAt(id) === 'hidden' ? show(id) : hide(id)),
      ]),
  };
}
