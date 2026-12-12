'use strict';

function settings(afterSave, initialTab = 'text') {
  const cfg = state.project.config;
  const drafts = {
    text: { engine: 'openai', address: '', model: '', key: '', ...JSON.parse(cfg.text || '{}') },
    image: {
      protocol: 'grsai',
      atlas: false,
      visionModel: '',
      address: 'https://grsaiapi.com/v1/api',
      model: 'gpt-image-2.6',
      key: '',
      ...JSON.parse(cfg.image || '{}'),
    },
    policy: {
      compact: true,
      batchSize: 16,
      charBudget: 6000,
      guide: '',
      memory: 'fallback',
      ...JSON.parse(cfg.textPolicy || '{}'),
    },
    project: {
      legacySource: cfg.legacySource || '',
      source: cfg.source,
      review: cfg.review,
      ...(cfg.game === 'minecraft' ? { packFormat: cfg.packFormat } : {}),
    },
  };
  const roles = JSON.parse(cfg.aiPolicy || '{}').roles || {};
  const canRecognize = () =>
    !!(drafts.text.model && (roles.vision || (drafts.text.address && !isTextCLI(drafts.text.engine))));
  drafts.image.smart ??= canRecognize() && !drafts.image.atlas;
  let smartAuto = !('smart' in JSON.parse(cfg.image || '{}')) && !drafts.image.atlas;
  const original = JSON.parse(JSON.stringify(drafts));
  const tests = { text: {}, image: {} };
  let saveDefaults = false;
  let tab = initialTab,
    closed = false;
  $('modal').addEventListener(
    'close',
    () => {
      closed = true;
    },
    { once: true },
  );
  function read() {
    const v = drafts[tab];
    saveDefaults = $('default-ai').checked;
    if (tab === 'policy') {
      v.compact = $('compact-mode').checked;
      v.batchSize = Number($('batch-size').value);
      v.charBudget = Number($('batch-budget').value);
      v.memory = $('reuse-mode').value;
      v.guide = $('translation-guide').value;
    } else if (tab === 'project') {
      v.legacySource = $('cfg-legacy').value;
      v.source = $('cfg-source').value;
      v.review = $('review').value;
      if ($('pack-format')) v.packFormat = $('pack-format').value;
    } else {
      if (tab === 'text') v.engine = $('text-engine').value;
      v.address = $('address')?.value.trim() || '';
      v.model = $('model').value.trim();
      v.key = $('key')?.value || '';
      if (tab === 'image') {
        v.protocol = $('protocol').value;
        v.smart = $('smart-mode').checked;
        if ($('sheet-size')) v.sheetSize = Number($('sheet-size').value);
        v.atlas = v.smart || !!$('atlas-mode')?.checked;
        if ($('vision-model')) v.visionModel = $('vision-model').value.trim();
      }
    }
  }
  function testResult() {
    const t = tests[tab],
      node = $('ai-result');
    node.replaceChildren();
    if (!t.info && !t.error && !t.pending) {
      node.hidden = true;
      return;
    }
    node.hidden = false;
    if (t.pending) {
      const stage = document.createElement('span');
      stage.id = 'test-stage';
      stage.dataset.kind = tab;
      stage.textContent = t.pending === 'models' ? '正在获取模型目录…' : '已发送样本，等待模型响应…';
      node.append(stage);
      return;
    }
    const heading = document.createElement('strong');
    heading.textContent = t.error ? '请求失败' : t.info;
    node.append(heading);
    if (t.error) {
      const message = document.createElement('p');
      message.className = 'error';
      message.textContent = t.error;
      node.append(message);
    }
    if (t.sample) {
      const grid = document.createElement('div');
      grid.className = 'test-pair';
      for (const [label, value] of [
        ['原始样本', t.sample.source],
        ['模型返回', t.sample.target],
      ]) {
        const col = document.createElement('div'),
          cap = document.createElement('small');
        cap.textContent = label;
        col.append(cap);
        if (tab === 'image') {
          const img = document.createElement('img');
          img.alt = label;
          img.src = value;
          col.append(img);
        } else {
          const text = document.createElement('b');
          text.textContent = value;
          col.append(text);
        }
        grid.append(col);
      }
      node.append(grid);
    }
  }
  async function test(mode) {
    read();
    const kind = tab,
      t = tests[kind],
      config = { ...drafts[kind] };
    if (!isTextCLI(config.engine) && !config.address) throw Error('请先输入服务地址');
    if (mode === 'translate' && !config.model) throw Error('请先选择或输入模型名称');
    if (t.pending) return;
    Object.assign(t, { pending: mode, error: '', info: '', sample: null });
    render();
    const started = performance.now();
    try {
      const reply = await send('ai-test', {
        test: mode,
        kind,
        config,
        ...(kind === 'image' && config.atlas && mode === 'translate' ? { text: drafts.text } : {}),
        guide: drafts.policy.guide,
        ...(t.entry && mode === 'translate' ? { entry: t.entry } : {}),
      });
      if (mode === 'models') {
        t.models = reply.models;
        t.info = reply.models.length
          ? '已读取 ' + reply.models.length + ' 个模型选项'
          : '接口已连接，目录为空。可手动填写模型名。';
      } else {
        t.sample = reply;
        t.info = '试译完成 · ' + ((performance.now() - started) / 1000).toFixed(1) + ' 秒';
        if (reply.quality) t.info += ' · ' + reply.quality;
        if (reply.atlasGroups)
          t.info += ' · ' + reply.atlasGroups + ' 组文字 · ' + reply.atlasStates + ' 处位置';
      }
    } catch (e) {
      t.error = e.message + (mode === 'models' ? '。也可手动填写模型后试译。' : '');
    } finally {
      t.pending = '';
      if (!closed && tab === kind && $('ai-result')) render();
    }
  }
  function render() {
    if (tab === 'image' && smartAuto) drafts.image.smart = canRecognize();
    const v = drafts[tab];
    let content =
      '<div class="tabs">' +
      [
        ['text', '文本 AI'],
        ['image', '图片 AI'],
        ['policy', '翻译方案'],
        ['project', '工程与构建'],
        ['network', '网络与代理'],
      ]
        .map(
          ([key, label]) =>
            '<button data-tab="' +
            key +
            '" class="' +
            (key === tab ? 'on' : '') +
            '">' +
            label +
            '</button>',
        )
        .join('') +
      '</div>';
    if (tab === 'project') {
      content +=
        dirField('旧成果目录或数据库（更新并补译时复用）', 'cfg-legacy', v.legacySource) +
        dirField('游戏来源', 'cfg-source', v.source) +
        '<label class="form-field">打包范围<select id="review"><option value="optional">包含已校对和待校对条目</option><option value="required">仅包含已校对条目</option></select></label>';
      if (cfg.game === 'minecraft')
        content += field('资源包格式编号', 'pack-format', v.packFormat, 'number');
      content +=
        '<div class="form-field">构建输出目录<small class="path-display">' +
        esc(state.project.root + '/builds') +
        '</small></div>';
    } else if (tab === 'policy') {
      content +=
        '<div class="preset-row"><button id="policy-fast">批量节省 Token</button><button id="policy-safe">小批防截断</button><button id="policy-normal">默认</button></div>' +
        '<p class="preset-tip">短名称多时用大批次，长对白或经常截断时用小批次。出错时只补发未通过的条目。</p>' +
        '<div class="connection-fields">' +
        field('每批最多条目', 'batch-size', v.batchSize, 'number') +
        field('每批原文字符预算', 'batch-budget', v.charBudget, 'number') +
        '</div>' +
        '<label class="efficiency-option"><input type="checkbox" id="compact-mode">精简请求 · 共享文件路径，缩短回复格式</label>' +
        '<label class="form-field">同表或同类名称复用<select id="reuse-mode"><option value="fallback">优先已校对，可沿用一致的草稿</option><option value="approved">仅沿用已校对的译文</option></select></label>' +
        '<label class="form-field">给文本模型的风格说明<textarea id="translation-guide" rows="3" maxlength="2000" placeholder="例如：物品名简短，NPC 对话使用自然口语">' +
        esc(v.guide) +
        '</textarea></label>';
    } else {
      const t = tests[tab];
      if (tab === 'text')
        content +=
          '<label class="form-field">翻译引擎<select id="text-engine"><option value="openai">OpenAI 兼容服务</option><option value="ollama">本地 Ollama 服务</option><option value="lmstudio">本地 LM Studio 服务</option><option value="ollama-cli">Ollama CLI（后台运行）</option><option value="codex-cli">Codex CLI</option><option value="opencode-cli">OpenCode CLI</option></select></label>';
      if (tab === 'image')
        content +=
          '<label class="form-field">图片接口<select id="protocol"><option value="grsai">Grsai · 异步生成</option><option value="openai">OpenAI 兼容 · Images Edits</option></select></label>';
      content +=
        (isTextCLI(v.engine)
          ? '<p>' + esc(cliHint(v.engine)) + '</p>'
          : '<div class="connection-fields">' +
            field('服务地址', 'address', v.address) +
            field('API 密钥（留空沿用此地址的本机凭据）', 'key', v.key, 'password') +
            '</div>') +
        '<div class="model-row">' +
        field('模型名称', 'model', v.model) +
        '<button id="get-models">连接并获取模型列表</button></div>' +
        (t.models?.length
          ? '<select id="model-list" aria-label="已获取的模型"><option value="">从 ' +
            t.models.length +
            ' 个可用模型中选择</option>' +
            t.models.map((m) => '<option value="' + esc(m) + '">' + esc(m) + '</option>').join('') +
            '</select>'
          : '') +
        (tab === 'image'
          ? '<div class="atlas-settings"><label><input type="checkbox" id="smart-mode">自动识图与质检</label>' +
            (v.smart
              ? '<small>先做 OCR，无文字就跳过绘图。识字与回读会使用模型额度。</small>' +
                '<label>文字区域合并画布 <select id="sheet-size">' +
                [0, 512, 1024, 1536, 2048].map(n => '<option value="' + n + '"' +
                  (n === (v.sheetSize ?? 1024) ? ' selected' : '') + '>' + (n ? n + ' × ' + n : '关闭，按原图提交') + '</option>').join('') +
                '</select></label><small>按原尺寸裁剪文字区域，尽量合并多张图片。请选择绘图接口支持的尺寸。</small>'
              : '<label><input type="checkbox" id="atlas-mode">仅识别规则按钮图集</label>') +
            (v.smart || v.atlas
              ? (v.smart ? '' : '<small>仅识别重复的实色字形，其他图片直接交给图片模型。</small>') +
                (roles.vision
                  ? '<small>识字使用 AI 中心的「' + esc(roles.vision.name) + '」</small>'
                  : field('识字模型（留空沿用文本模型，需支持看图）', 'vision-model', v.visionModel)) +
                (roles.verify ? '<small>回读使用 AI 中心的「' + esc(roles.verify.name) + '」</small>' : '')
              : '') +
            '</div>'
          : '') +
        '<section class="test-box"><div><strong>接口试译</strong><small>' +
        (t.entry
          ? '试译所选工程条目，仅预览结果'
          : tab === 'image'
            ? '发送一张 START 按钮样图'
            : '发送一条物品名称') +
        '，会调用当前模型并使用服务额度。</small></div><button id="test-model">' +
        (tab === 'image' ? '试译图片' : '试译文本') +
        '</button>' +
        (state.current?.kind === tab
          ? '<label class="sample-option"><input type="checkbox" id="sample-entry"> 试译当前条目 · ' +
            esc(state.current.slot) +
            '</label>'
          : '') +
        '<div id="ai-result" class="result-box" aria-live="polite" hidden></div></section>';
    }
    popup(
      '工程设置',
      content +
        '<div class="formend"><label class="default-ai"><input type="checkbox" id="default-ai"> 新工程沿用这套 AI 配置</label><button id="cfg-save" class="primary">保存设置</button></div>',
    );
    $('default-ai').checked = saveDefaults;
    $('modal-body')
      .querySelectorAll('[data-tab]')
      .forEach(
        (b) =>
          (b.onclick = () => {
            read();
            if (b.dataset.tab === 'network') return run(() => networkDialog(render))();
            tab = b.dataset.tab;
            render();
          }),
      );
    if (tab === 'project') {
      $('review').value = v.review;
      bindBrowse('cfg-source', 'directory');
      bindBrowse('cfg-legacy', 'directory');
    } else if (tab === 'policy') {
      for (const [id, size, budget] of [['fast', 40, 6000], ['safe', 8, 2400], ['normal', 16, 6000]]) {
        click('policy-' + id, () => {
          $('batch-size').value = size;
          $('batch-budget').value = budget;
          $('compact-mode').checked = true;
          read();
        });
      }
      $('compact-mode').checked = v.compact;
      $('reuse-mode').value = v.memory;
      $('batch-size').min = 1;
      $('batch-size').max = 64;
      $('batch-budget').min = 256;
      $('batch-budget').max = 32000;
    } else {
      const t = tests[tab];
      if (tab === 'image') {
        for (const id of ['smart-mode', 'atlas-mode']) {
          const mode = $(id);
          if (!mode) continue;
          mode.checked = id === 'smart-mode' ? !!v.smart : !!v.atlas;
          mode.disabled = !!t.pending;
          mode.onchange = () => {
            smartAuto = false;
            read();
            Object.assign(t, { sample: null, info: '', error: '' });
            render();
          };
        }
        if ($('vision-model')) {
          $('vision-model').disabled = !!t.pending;
          $('vision-model').oninput = () => invalidate(false);
        }
        $('protocol').value = v.protocol;
        $('protocol').onchange = () => {
          read();
          const grs = v.protocol === 'grsai';
          v.address = grs ? 'https://grsaiapi.com/v1/api' : '';
          v.model = grs ? 'gpt-image-2.6' : '';
          v.key = '';
          tests.image = {};
          render();
        };
      }
      if (tab === 'text') {
        $('text-engine').value = v.engine;
        $('text-engine').onchange = () => {
          read();
          v.address =
            { ollama: 'http://127.0.0.1:11434/v1', lmstudio: 'http://127.0.0.1:1234/v1' }[v.engine] ||
            '';
          v.key = '';
          v.model = ['codex-cli','opencode-cli'].includes(v.engine) ? 'default' : '';
          tests.text = {};
          render();
        };
      }
      for (const id of [
        'text-engine',
        'address',
        'key',
        'model',
        'model-list',
        'protocol',
        'test-model',
        'get-models',
      ])
        if ($(id)) $(id).disabled = !!t.pending;
      if ($('sample-entry')) {
        const toggle = $('sample-entry');
        toggle.checked = !!t.entry;
        toggle.disabled = !!t.pending;
        toggle.onchange = () => {
          read();
          t.entry = toggle.checked ? { id: state.current.id, rev: state.current.rev } : null;
          Object.assign(t, { sample: null, info: '', error: '' });
          render();
        };
      }
      function invalidate(list) {
        Object.assign(t, { info: '', error: '', sample: null });
        if (list) {
          t.models = [];
          $('model-list')?.remove();
        }
        testResult();
      }
      if ($('address'))
        $('address').oninput = () => {
          if ($('key').value) $('key').value = '';
          invalidate(true);
        };
      if ($('key')) $('key').oninput = () => invalidate(true);
      $('model').oninput = () => invalidate(false);
      if ($('model-list')) $('model-list').value = t.models.includes(v.model) ? v.model : '';
      if ($('model-list'))
        $('model-list').onchange = () => {
          if ($('model-list').value) {
            $('model').value = $('model-list').value;
            invalidate(false);
          }
        };
      click('get-models', () => test('models'));
      click('test-model', () => test('translate'));
      testResult();
    }
    click('cfg-save', async () => {
      read();
      const updates = { saveDefaults };
      for (const k of ['text', 'image', 'policy', 'project']) {
        if (k !== tab && JSON.stringify(drafts[k]) === JSON.stringify(original[k])) continue;
        if (k === 'project') Object.assign(updates, drafts[k]);
        else updates[k === 'policy' ? 'textPolicy' : k] = drafts[k];
      }
      await send('settings', updates);
      $('modal').close();
      await refresh();
      notice('设置已保存');
      if (afterSave) await afterSave();
    });
  }
  render();
}
