'use strict';

// The two panes share a camera in original image pixels. Selection uses its inverse.
function imageView(host, urls, onSelection = null, camera = null) {
  const view = {
    x: null,
    y: null,
    scale: 1,
    fit: onSelection ? true : 'content',
    mode: urls.target ? 'both' : 'source',
  };
  let restored = false;
  const selectMode = urls.target
    ? '<select aria-label="图像视图"><option value="both">联动对照</option><option value="source">仅原图</option><option value="target">仅译图</option></select>'
    : '';
  const regionMode = onSelection
    ? '<button data-tool="select" aria-pressed="true">框选</button><button data-tool="pan" aria-pressed="false">平移</button>'
    : '';
  host.className = 'image-view';
  host.innerHTML =
    '<div class="image-tools">' +
    selectMode +
    regionMode +
    '<div class="zoom-controls"><button data-tool="out" aria-label="缩小" title="缩小 (−)">−</button><output>…</output><button data-tool="in" aria-label="放大" title="放大 (+)">+</button></div>' +
    '<button data-tool="content" title="聚焦非透明图案" hidden>聚焦图案</button><button data-tool="fit" title="适应画布 (F)">适应</button><button data-tool="actual" title="原始尺寸 (1)">1:1</button></div>' +
    '<div class="image-panes"></div><div class="image-info"><span class="dimensions"></span><span>' +
    (onSelection ? '拖动框选 · 滚轮缩放 · 中键平移' : '滚轮缩放 · 拖动平移') +
    '</span></div>';
  const panes = [],
    bounds = host.querySelector('.image-panes');
  let contentBounds = null;
  let tool = onSelection ? 'select' : 'pan',
    drag = null,
    rect = null;
  const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
  const dimensions = host.querySelector('.dimensions'),
    percent = host.querySelector('output');
  let select = null;
  function render() {
    const visible = panes.filter((p) => !p.el.hidden);
    const image = panes[0].img,
      w = image.naturalWidth,
      h = image.naturalHeight;
    if (!w || !h || !visible.length || !visible.every((p) => p.el.clientWidth && p.el.clientHeight))
      return;
    if (!restored) {
      restored = true;
      if (camera && camera.width === w && camera.height === h) {
        Object.assign(view, {
          x: camera.x,
          y: camera.y,
          scale: camera.scale,
          fit: camera.keepFit ? camera.fit : false,
          mode: urls.target && camera.hadTarget ? camera.mode : view.mode,
        });
        if (select) select.value = view.mode;
        for (const p of panes) p.el.hidden = view.mode !== 'both' && view.mode !== p.el.dataset.side;
        return render();
      }
    }
    if (view.x === null) {
      view.x = w / 2;
      view.y = h / 2;
    }
    if (view.fit) {
      const [left, top, width, height] =
        view.fit === 'content' && contentBounds ? contentBounds : [0, 0, w, h];
      view.scale = Math.max(
        0.005,
        Math.min(
          ...visible.map((p) =>
            Math.min((p.el.clientWidth - 16) / width, (p.el.clientHeight - 16) / height),
          ),
        ),
      );
      view.x = left + width / 2;
      view.y = top + height / 2;
    }
    for (const p of visible) {
      p.left = p.el.clientWidth / 2 - view.x * view.scale;
      p.top = p.el.clientHeight / 2 - view.y * view.scale;
      p.img.style.transform = 'translate(' + p.left + 'px,' + p.top + 'px) scale(' + view.scale + ')';
      p.img.style.backgroundSize = 12 / view.scale + 'px ' + 12 / view.scale + 'px';
      if (p.annotations) {
        p.annotations.style.transform = p.img.style.transform;
        p.annotations.style.setProperty('--stroke', 1.5 / view.scale + 'px');
      }
      if (p.box) {
        p.box.hidden = !rect;
        if (rect)
          Object.assign(p.box.style, {
            left: p.left + rect[0] * view.scale + 'px',
            top: p.top + rect[1] * view.scale + 'px',
            width: rect[2] * view.scale + 'px',
            height: rect[3] * view.scale + 'px',
          });
      }
    }
    percent.textContent =
      (view.scale < 0.1 ? (view.scale * 100).toFixed(1) : Math.round(view.scale * 100)) + '%';
    dimensions.textContent = w + ' × ' + h + ' px';
    host
      .querySelector('[data-tool="fit"]')
      .setAttribute(
        'aria-pressed',
        String(view.fit === true || (view.fit === 'content' && !contentBounds)),
      );
    host
      .querySelector('[data-tool="content"]')
      .setAttribute('aria-pressed', String(view.fit === 'content' && !!contentBounds));
  }
  function zoom(scale, p, point) {
    if (!panes[0].img.naturalWidth || view.x === null) return;
    const next = clamp(scale, 0.005, 64);
    if (point) {
      view.x += (point[0] - p.el.clientWidth / 2) * (1 / view.scale - 1 / next);
      view.y += (point[1] - p.el.clientHeight / 2) * (1 / view.scale - 1 / next);
    }
    view.fit = false;
    view.scale = next;
    render();
  }
  function command(name) {
    if (name === 'fit' || name === 'content') {
      view.fit = name === 'fit' ? true : 'content';
      render();
    } else if (name === 'select' || name === 'pan') {
      tool = name;
      host
        .querySelectorAll('[data-tool="pan"],[data-tool="select"]')
        .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.tool === tool)));
      host.classList.toggle('selecting', tool === 'select');
    } else zoom(name === 'actual' ? 1 : view.scale * (name === 'in' ? 1.4 : 1 / 1.4));
  }
  const observer = new ResizeObserver(render);
  for (const [side, url] of Object.entries(urls)) {
    const el = document.createElement('div'),
      img = new Image();
    const name = side === 'source' ? '原图' : '译图';
    el.className = 'image-pane';
    el.tabIndex = 0;
    el.setAttribute('aria-label', name + '画布');
    el.dataset.side = side;
    el.innerHTML = '<span class="pane-label">' + name + '</span>';
    img.alt = name;
    img.draggable = false;
    el.append(img);
    bounds.append(el);
    const p = { el, img, left: 0, top: 0 };
    panes.push(p);
    if (onSelection) {
      p.box = document.createElement('div');
      p.box.className = 'region-box';
      p.box.hidden = true;
      el.append(p.box);
    }
    function point(e) {
      const b = el.getBoundingClientRect();
      return [e.clientX - b.left, e.clientY - b.top];
    }
    function pixel(pos) {
      return [
        clamp(Math.round((pos[0] - p.left) / view.scale), 0, img.naturalWidth),
        clamp(Math.round((pos[1] - p.top) / view.scale), 0, img.naturalHeight),
      ];
    }
    el.onpointerdown = (e) => {
      if (drag || !img.naturalWidth || e.button > 1) return;
      const pos = point(e),
        select = tool === 'select' && e.button === 0;
      if (
        select &&
        (pos[0] < p.left ||
          pos[1] < p.top ||
          pos[0] > p.left + img.naturalWidth * view.scale ||
          pos[1] > p.top + img.naturalHeight * view.scale)
      )
        return;
      e.preventDefault();
      el.focus({ preventScroll: true });
      el.setPointerCapture(e.pointerId);
      drag = { id: e.pointerId, pos, start: pixel(pos), x: view.x, y: view.y, select };
      if (select) {
        rect = null;
        onSelection(null);
        render();
      } else el.classList.add('panning');
    };
    el.onpointermove = (e) => {
      if (!drag || drag.id !== e.pointerId) return;
      const pos = point(e);
      if (drag.select) {
        const [x, y] = pixel(pos),
          [sx, sy] = drag.start;
        rect = [Math.min(x, sx), Math.min(y, sy), Math.abs(x - sx), Math.abs(y - sy)];
        onSelection(rect[2] && rect[3] ? rect : null);
      } else {
        view.fit = false;
        view.x = clamp(drag.x - (pos[0] - drag.pos[0]) / view.scale, 0, img.naturalWidth);
        view.y = clamp(drag.y - (pos[1] - drag.pos[1]) / view.scale, 0, img.naturalHeight);
      }
      render();
    };
    el.onpointerup = (e) => {
      if (drag && drag.id === e.pointerId) {
        el.onpointermove(e);
        el.releasePointerCapture(e.pointerId);
      }
    };
    el.onlostpointercapture = () => {
      drag = null;
      el.classList.remove('panning');
    };
    el.addEventListener(
      'wheel',
      (e) => {
        e.preventDefault();
        if (!drag)
          zoom(
            view.scale * Math.exp(-clamp(e.deltaY * (e.deltaMode === 1 ? 16 : 1), -600, 600) * 0.002),
            p,
            point(e),
          );
      },
      { passive: false },
    );
    el.onkeydown = (e) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const cmd = { '+': 'in', '=': 'in', '-': 'out', 1: 'actual', f: 'fit' }[e.key.toLowerCase()];
      if (cmd) {
        e.preventDefault();
        command(cmd);
      }
    };
    el.ondblclick = () => {
      if (!onSelection) command(view.fit ? 'actual' : 'fit');
    };
    img.onload = () => {
      if (side === 'source' && !onSelection) {
        // A small alpha mask is enough to frame a sparse sprite sheet. Rectangles still use original pixels.
        const ratio = Math.min(1, 512 / Math.max(img.naturalWidth, img.naturalHeight));
        const mask = document.createElement('canvas');
        mask.width = Math.max(1, Math.ceil(img.naturalWidth * ratio));
        mask.height = Math.max(1, Math.ceil(img.naturalHeight * ratio));
        const ctx = mask.getContext('2d');
        ctx.drawImage(img, 0, 0, mask.width, mask.height);
        const data = ctx.getImageData(0, 0, mask.width, mask.height).data;
        let x0 = mask.width,
          y0 = mask.height,
          x1 = -1,
          y1 = -1;
        for (let y = 0; y < mask.height; y++)
          for (let x = 0; x < mask.width; x++) {
            if (data[4 * (y * mask.width + x) + 3]) {
              x0 = Math.min(x0, x);
              y0 = Math.min(y0, y);
              x1 = Math.max(x1, x);
              y1 = Math.max(y1, y);
            }
          }
        if (x1 >= 0 && (x1 - x0 + 1) * (y1 - y0 + 1) < 0.85 * mask.width * mask.height) {
          const rx = img.naturalWidth / mask.width,
            ry = img.naturalHeight / mask.height;
          contentBounds = [x0 * rx, y0 * ry, (x1 - x0 + 1) * rx, (y1 - y0 + 1) * ry];
          host.querySelector('[data-tool="content"]').hidden = false;
        }
      }
      render();
    };
    img.onerror = () => {
      el.querySelector('.pane-label').textContent = name + '加载失败';
    };
    img.src = url;
    observer.observe(el);
  }
  function modes() {
    for (const p of panes) p.el.hidden = view.mode !== 'both' && view.mode !== p.el.dataset.side;
    render();
  }
  select = host.querySelector('select');
  if (select) {
    select.value = view.mode;
    select.onchange = () => {
      view.mode = select.value;
      modes();
    };
  }
  host.querySelectorAll('[data-tool]').forEach((b) => (b.onclick = () => command(b.dataset.tool)));
  host.classList.toggle('selecting', tool === 'select');
  modes();
  return {
    annotate(labels, choose) {
      for (const p of panes) {
        const layer = document.createElement('div');
        layer.className = 'label-overlay';
        for (const row of labels)
          for (const [x, y, right, bottom] of row.boxes) {
            const mark = document.createElement('button');
            mark.type = 'button';
            mark.tabIndex = -1;
            mark.title = row.source + ' → ' + row.target;
            mark.dataset.label = row.id;
            Object.assign(mark.style, {
              left: x + 'px',
              top: y + 'px',
              width: right - x + 'px',
              height: bottom - y + 'px',
            });
            mark.onpointerdown = (e) => {
              if (e.button === 0) e.stopPropagation();
            };
            mark.onclick = () => choose(row);
            mark.ondblclick = (e) => e.stopPropagation();
            layer.append(mark);
          }
        p.annotations = layer;
        p.el.append(layer);
      }
      render();
    },
    focusBox([x, y, right, bottom]) {
      const p = panes.find((p) => !p.el.hidden);
      if (!p || !p.img.naturalWidth) return;
      view.x = (x + right) / 2;
      view.y = (y + bottom) / 2;
      view.fit = false;
      view.scale = clamp(
        Math.min((0.65 * p.el.clientWidth) / (right - x), (0.48 * p.el.clientHeight) / (bottom - y)),
        0.005,
        12,
      );
      render();
    },
    get camera() {
      if (!restored || view.x === null) return camera;
      return {
        ...view,
        width: panes[0].img.naturalWidth,
        height: panes[0].img.naturalHeight,
        hadTarget: Boolean(urls.target),
      };
    },
    destroy() {
      observer.disconnect();
      for (const p of panes) {
        p.img.onload = null;
        p.img.onerror = null;
      }
    },
  };
}
