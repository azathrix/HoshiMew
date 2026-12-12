'use strict';
const roleTitle = {
  text: '文本翻译',
  image: '图片编辑',
  vision: '文字识别',
  verify: '图片质检',
  proof: '译文校对',
  terms: '术语提取',
  fallback: '备用文本模型',
};
const engines = {
  openai: 'OpenAI 兼容',
  ollama: 'Ollama 服务',
  lmstudio: 'LM Studio',
  'ollama-cli': 'Ollama CLI',
  'codex-cli': 'Codex CLI',
  'opencode-cli': 'OpenCode CLI',
  grsai: 'Grsai 图片',
  edit: 'Images Edits',
};
const isTextCLI = (engine) => ['ollama-cli','codex-cli','opencode-cli'].includes(engine);
function cliHint(engine) {
  if (engine === 'ollama-cli') return '后台调用本机 Ollama，可读取本机模型。';
  if (!isTextCLI(engine)) return '';
  return (engine === 'codex-cli' ? 'Codex 内置目录不代表账号权限。仅加载 CLI 登录，隔离用户配置。' : 'OpenCode 用 provider/model 格式，独立临时会话。') +
    '填 default 使用默认模型。仅处理文本，可能调用云端并计费，建议先试译。';
}
const numberFmt = (n) => Number(n || 0).toLocaleString('zh-CN');
const expense = (u) =>
  u.unpriced && !u.cost
    ? '未定价'
    : '¥' +
      Number((u.cost || 0) / 1e6).toLocaleString('zh-CN', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
      }) +
      (u.unpriced ? ' + 未定价' : '');
function usageLine(u) {
  return [
    numberFmt(u.calls) + ' 次模型调用',
    u.cached ? '复用 ' + u.cached + ' 项' : '',
    u.retries ? '重试 ' + u.retries + ' 次' : '',
    u.fallbacks ? '切换备用 ' + u.fallbacks + ' 次' : '',
    u.seconds ? u.seconds.toFixed(1) + ' 秒' : '',
    expense(u),
  ]
    .filter(Boolean)
    .join(' · ');
}
async function modelCenter(initial = 'roles') {
  const data = await api('ai-center'),
    cfg = state.project.config,
    options = data.policy;
  const presets = data.models,
    roles = Object.fromEntries(Object.entries(options.roles).map(([k, v]) => [k, v.id]));
  const tabs = {
    roles: ['text', '角色与提示词'],
    models: ['folder', '模型预设'],
    limits: ['layout', '任务限制'],
    usage: ['queue', '用量统计'],
    terms: ['review', '术语候选'],
  };
  const base = { text: JSON.parse(cfg.text || '{}'), image: JSON.parse(cfg.image || '{}') };
  let tab = initial,
    selected = '',
    expanded = '',
    dirty = false,
    changed = false;
  const describe = (k) =>
    ({
      text: base.text.model || '未配置',
      image: base.image.model || '未配置',
      vision: base.image.visionModel || '沿用文本模型',
      verify: '沿用识字模型',
      proof: '仅规则检查',
      terms: '沿用文本模型',
      fallback: '不启用',
    })[k];
  function select(id, values, current) {
    return (
      '<select id="' +
      id +
      '">' +
      Object.entries(values)
        .map(
          ([value, label]) =>
            '<option value="' +
            esc(value) +
            '" ' +
            (value === current ? 'selected' : '') +
            '>' +
            esc(label) +
            '</option>',
        )
        .join('') +
      '</select>'
    );
  }
  function footer() {
    return '<div class="center-footer"><small>应用到当前工程，已提交的请求不受影响</small><button id="apply-policy" class="primary">保存方案</button></div>';
  }
  function setContent(html) {
    const view = $('center-view');
    view.parentElement.querySelector('.center-footer')?.remove();
    view.innerHTML = html;
    const footer = view.querySelector('.center-footer');
    if (footer) view.after(footer);
    if ($('apply-policy'))
      click('apply-policy', async () => {
        await savePolicy();
        $('modal').close();
        notice('已保存本工程 AI 方案');
      });
  }
  function markChanged() {
    changed = true;
    $('pending-plan').hidden = false;
  }
  async function savePolicy() {
    await send('model-policy', { ...options, roles });
    changed = false;
    await refresh();
  }
  function render() {
    popup(
      'AI 中心 · ' + state.project.name,
      '<div id="ai-workspace"><aside>' +
        Object.entries(tabs)
          .map(
            ([k, [icon, name]]) =>
              '<button data-center="' +
              k +
              '" class="' +
              (k === tab ? 'on' : '') +
              '">' +
              ic(icon) +
              name +
              '</button>',
          )
          .join('') +
        '<small id="pending-plan" ' +
        (changed ? '' : 'hidden') +
        '>工程方案尚未保存</small></aside><section><div class="center-head"><strong>' +
        tabs[tab][1] +
        '</strong><span id="center-state"></span></div><div id="center-view"></div></section></div>',
    );
    document.querySelectorAll('[data-center]').forEach(
      (btn) =>
        (btn.onclick = run(async () => {
          if (tab === 'models' && dirty && !confirm('放弃未保存的预设修改？')) return;
          dirty = false;
          tab = btn.dataset.center;
          if (tab === 'terms' || tab === 'usage') {
            const fresh = await api('ai-center');
            Object.assign(data, {
              usage: fresh.usage,
              totals: fresh.totals,
              candidates: fresh.candidates,
            });
          }
          render();
        })),
    );
    ({ roles: showRoles, models: showModels, limits: showLimits, usage: showUsage, terms: showTerms })[
      tab
    ]();
    icons();
  }

  function showRoles() {
    setContent(
      '<p class="center-note">按任务选择已保存的预设。同一个模型可以承担多个角色，启用译文校对会增加调用。</p>' +
        Object.entries(roleTitle)
          .map(([k, name]) => {
            const choices = {
              '': (['text', 'image'].includes(k) ? '工程设置 · ' : '默认 · ') + describe(k),
            };
            for (const [id, m] of Object.entries(presets)) {
              if (
                m.kind !== (k === 'image' ? 'image' : 'text') ||
                (['vision', 'verify'].includes(k) && isTextCLI(m.engine))
              )
                continue;
              choices[id] = m.name + ' / ' + m.model;
            }
            if (roles[k] && !choices[roles[k]])
              choices[roles[k]] = '沿用已保存的绑定 · ' + (options.roles[k]?.name || '');
            return (
              '<div class="role-line"><label for="role-' +
              k +
              '">' +
              name +
              '</label>' +
              select('role-' + k, choices, roles[k] || '') +
              (k === 'fallback'
                ? '<small>仅临时错误</small>'
                : '<button data-instruction="' +
                  k +
                  '" aria-expanded="' +
                  (expanded === k) +
                  '">' +
                  (options.prompts[k] ? '已设提示词' : '提示词') +
                  '</button>') +
              (expanded === k
                ? '<textarea id="instruction" rows="3" maxlength="2000" aria-label="' +
                  name +
                  '提示词" placeholder="追加到内置规则，例如保留游戏专有名词">' +
                  esc(options.prompts[k] || '') +
                  '</textarea>'
                : '') +
              '</div>'
            );
          })
          .join('') +
        '<div class="center-quick"><button id="to-presets">管理模型预设</button><small>主模型会写入工程设置。选回「工程设置」将沿用当前值。</small></div>' +
        footer(),
    );
    for (const k of Object.keys(roleTitle))
      $('role-' + k).onchange = (e) => {
        roles[k] = e.target.value;
        markChanged();
      };
    document.querySelectorAll('[data-instruction]').forEach(
      (b) =>
        (b.onclick = () => {
          expanded = expanded === b.dataset.instruction ? '' : b.dataset.instruction;
          showRoles();
          $('instruction')?.focus();
        }),
    );
    if ($('instruction'))
      $('instruction').oninput = (e) => {
        options.prompts[expanded] = e.target.value;
        markChanged();
      };
    click('to-presets', () => {
      tab = 'models';
      render();
    });
  }
  function showModels() {
    const current = presets[selected] || {},
      choices = { '': '＋ 新建模型预设' };
    for (const [id, m] of Object.entries(presets)) choices[id] = m.name + ' · ' + m.model;
    setContent(
      '<div class="preset-choice">' +
        select('preset-list', choices, selected) +
        '<button id="new-preset">新建</button></div>' +
        '<div class="center-two">' +
        field('预设名称', 'preset-name', current.name || '') +
        '<label class="form-field">接口类型' +
        select('preset-engine', engines, current.engine || 'openai') +
        '</label></div>' +
        '<p id="preset-cli-hint" class="center-note" hidden></p><div id="preset-http">' +
        field('服务地址', 'preset-address', current.address || '') +
        field('API 密钥（留空沿用此地址的凭据）', 'preset-key', '', 'password') +
        '</div>' +
        '<div class="model-row">' +
        field('模型名称', 'preset-model', current.model || '') +
        '<button id="preset-fetch">获取模型列表</button></div>' +
        '<div id="preset-feedback" aria-live="polite"></div><div class="center-quick"><button id="copy-text">从工程文本 AI 填入</button><button id="copy-image">从工程图片 AI 填入</button></div>' +
        '<p class="center-note">预设在本机各工程间共用。同类型、同地址的模型共用本机密钥。试译会使用模型额度。</p>' +
        '<div class="center-footer">' +
        (selected ? '<button id="remove-preset">删除预设</button>' : '') +
        '<button id="preset-test">试译样本</button><button class="primary" id="save-preset">保存预设</button></div>',
    );
    const engine = $('preset-engine'),
      address = $('preset-address'),
      key = $('preset-key'),
      model = $('preset-model'),
      feedback = $('preset-feedback');
    function change() {
      dirty = true;
      feedback.replaceChildren();
    }
    function update() {
      $('preset-http').hidden = isTextCLI(engine.value);
      $('preset-cli-hint').hidden = !isTextCLI(engine.value);
      $('preset-cli-hint').textContent = cliHint(engine.value);
    }
    update();
    engine.onchange = () => {
      change();
      key.value = '';
      address.value =
        {
          ollama: 'http://127.0.0.1:11434/v1',
          lmstudio: 'http://127.0.0.1:1234/v1',
          grsai: 'https://grsaiapi.com/v1/api',
        }[engine.value] || '';
      model.value = ['codex-cli','opencode-cli'].includes(engine.value) ? 'default' : '';
      update();
    };
    for (const input of [address, key, model, $('preset-name')])
      input.oninput = () => {
        change();
        if (input === address) key.value = '';
      };
    for (const k of ['text', 'image'])
      click('copy-' + k, () => {
        const info = base[k];
        engine.value =
          k === 'image' ? (info.protocol === 'grsai' ? 'grsai' : 'edit') : info.engine || 'openai';
        address.value = info.address || '';
        model.value = info.model || '';
        key.value = '';
        $('preset-name').value = info.model || '';
        change();
        update();
      });
    function pick(id) {
      if (!dirty || confirm('放弃未保存的预设修改？')) {
        selected = id;
        dirty = false;
        showModels();
      } else $('preset-list').value = selected;
    }
    $('preset-list').onchange = (e) => pick(e.target.value);
    click('new-preset', () => pick(''));
    function form() {
      return {
        id: selected,
        name: $('preset-name').value,
        engine: engine.value,
        address: address.value.trim(),
        model: model.value.trim(),
        key: key.value,
      };
    }
    async function test(mode) {
      const input = form(),
        pic = ['grsai', 'edit'].includes(input.engine);
      const pending = Array.from($('center-view').parentElement.querySelectorAll('input,button,select'));
      pending.forEach((el) => (el.disabled = true));
      feedback.textContent = '正在连接…';
      try {
        const result = await send('ai-test', {
          kind: pic ? 'image' : 'text',
          test: mode,
          config: { ...input, protocol: input.engine === 'grsai' ? 'grsai' : 'openai' },
        });
        if (feedback !== $('preset-feedback')) return;
        if (mode === 'models') {
          const opts = { '': '选择模型 · ' + result.models.length + ' 个结果' };
          for (const item of result.models) opts[item] = item;
          feedback.innerHTML = select('preset-choices', opts, '');
          $('preset-choices').onchange = (e) => {
            if (e.target.value) {
              model.value = e.target.value;
              dirty = true;
            }
          };
        } else if (pic) {
          feedback.innerHTML =
            '<img alt="样本译图" class="preset-preview" src="' + esc(result.target) + '">';
        } else feedback.textContent = '连接正常 · ' + result.source + ' → ' + result.target;
      } catch (e) {
        feedback.textContent = e.message;
      } finally {
        pending.forEach((el) => (el.disabled = false));
      }
    }
    click('preset-test', () => test('translate'));
    click('preset-fetch', () => test('models'));
    click('save-preset', async () => {
      const res = await send('model-save', form());
      Object.assign(presets, res.models);
      selected = res.id;
      dirty = false;
      showModels();
      $('center-state').textContent = '已保存到本机';
    });
    if (selected)
      click('remove-preset', async () => {
        if (!confirm('从本机预设库删除？已有工程仍保留绑定时使用的配置。')) return;
        await send('model-save', { id: selected, remove: true });
        delete presets[selected];
        for (const k of Object.keys(roles))
          if (roles[k] === selected && options.roles[k]?.id !== selected) delete roles[k];
        selected = '';
        dirty = false;
        showModels();
      });
  }
  function showLimits() {
    const fields = {
      parallel: '文本单批并行数（1–4）',
      rpm: '每分钟请求上限（0 不限）',
      timeout: '请求超时（5–900 秒）',
      retries: '临时错误重试次数（0–3）',
      textPrice: '文本 / 识字每次估价（元）',
      imagePrice: '图片生成每次估价（元）',
      budget: '单任务预算（元，0 不限）',
    };
    setContent(
      '<p class="center-note">并行数会将同一批文本拆成多个请求。图片逐张提交，生成结果的轮询和下载不计费。</p><div class="center-two">' +
        Object.entries(fields)
          .map(([k, label]) => field(label, 'limit-' + k, options[k], 'number'))
          .join('') +
        '</div><p class="center-note">按发起的请求次数估算，含重试和备用模型。价格留空为未定价，填 0 为免费。开启预算后，未定价或超出预算的请求会先停止。实际账单以服务商为准。</p>' +
        footer(),
    );
    for (const k of Object.keys(fields)) {
      const input = $('limit-' + k);
      const [min, max] = { parallel: [1, 4], rpm: [0, 600], timeout: [5, 900], retries: [0, 3] }[k] || [
        0, 1000000,
      ];
      input.min = min;
      input.max = max;
      input.step = ['textPrice', 'imagePrice', 'budget'].includes(k) ? '0.000001' : '1';
      input.oninput = () => {
        options[k] = input.value === '' && k.endsWith('Price') ? '' : Number(input.value);
        markChanged();
      };
    }
  }
  function showUsage() {
    const u = data.totals;
    setContent(
      '<div class="usage-grid">' +
        [
          ['模型调用', numberFmt(u.calls)],
          ['图片生成', numberFmt(u.images)],
          ['条目复用', u.processed ? Math.round((100 * u.cached) / u.processed) + '%' : '—'],
          ['预估费用', expense(u)],
        ]
          .map(([title, value]) => '<div><small>' + title + '</small><b>' + value + '</b></div>')
          .join('') +
        '</div>' +
        '<p class="center-note">本工程累计 · ' +
        numberFmt(u.tokens) +
        ' 个已上报 Token · ' +
        numberFmt(u.unpriced) +
        ' 次未定价 · ' +
        numberFmt(u.retries) +
        ' 次重试 · ' +
        numberFmt(u.fallbacks) +
        ' 次备用切换</p>' +
        '<div class="usage-list">' +
        (data.usage.length
          ? data.usage
              .map(
                (row) =>
                  '<div><strong>#' +
                  row.job +
                  '　' +
                  esc(row.name) +
                  '</strong><span>' +
                  esc(jobLabels[row.state]) +
                  '</span><small>' +
                  esc(usageLine(row)) +
                  '</small></div>',
              )
              .join('')
          : '<p>运行翻译任务后会在此显示调用和缓存记录。</p>') +
        '</div><div class="center-footer"><small>最近 50 个任务 · 不含手动试译</small><button id="refresh-usage">刷新统计</button></div>',
    );
    click('refresh-usage', async () => {
      const fresh = await api('ai-center');
      data.usage = fresh.usage;
      data.totals = fresh.totals;
      if (tab === 'usage') showUsage();
    });
  }
  function showTerms() {
    setContent(
      '<p class="center-note">从最多 25,000 条短文本和图片文字中筛选高频词，每次最多提交 96 条。已筛选的原词会跳过。勾选后加入本工程，保留已有术语。</p><div class="center-quick"><button id="extract-terms" class="primary">' +
        (changed ? '保存方案并提取术语' : 'AI 提取术语') +
        '</button><button id="reload-terms">刷新候选</button></div>' +
        (data.candidates.length
          ? '<label><input id="all-terms" type="checkbox"> 全选当前列表</label><div class="candidate-list">' +
            data.candidates
              .map(
                (r, i) =>
                  '<label><input type="checkbox" value="' +
                  i +
                  '"><span>' +
                  esc(r.source) +
                  '</span><strong>' +
                  esc(r.target) +
                  '</strong></label>',
              )
              .join('') +
            '</div><div class="center-footer"><button id="reject-terms">忽略选中</button><button class="primary" id="add-terms">加入工程术语库</button></div>'
          : '<p class="center-note">暂无候选。提取任务完成后回到这里查看。</p>'),
    );
    click('extract-terms', async () => {
      if (changed) await savePolicy();
      await operation('extract-terms');
      $('modal').close();
    });
    click('reload-terms', async () => {
      data.candidates = (await api('ai-center')).candidates;
      if (tab === 'terms') showTerms();
    });
    if (!$('all-terms')) return;
    const checks = Array.from(document.querySelectorAll('.candidate-list input'));
    $('all-terms').onchange = (e) => checks.forEach((c) => (c.checked = e.target.checked));
    async function apply(discard) {
      const items = checks.filter((c) => c.checked).map((c) => data.candidates[c.value].source);
      if (!items.length) throw Error('请先选择候选术语');
      const res = await send('model-terms', { items, discard });
      data.candidates = data.candidates.filter((r) => !items.includes(r.source));
      showTerms();
      $('center-state').textContent = discard ? '已忽略选中项' : '已加入 ' + res.saved + ' 个术语';
    }
    click('reject-terms', () => apply(true));
    click('add-terms', () => apply(false));
  }
  render();
}
