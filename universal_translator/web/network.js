'use strict';

async function networkDialog(back) {
  const config = await api('network');
  const mode = (id, label) => '<label>' + label + '<select id="' + id + '">' +
    '<option value="system">跟随系统</option><option value="direct">直接连接</option>' +
    '<option value="custom">使用自定义代理</option></select></label>';
  popup('网络与代理', '<section id="network-config">' +
    '<div class="net-heading"><b>代理分流</b><small>本机所有工程共用</small></div>' +
    '<div class="net-modes">' + mode('net-ai', 'AI 翻译与识图') + mode('net-down', '编辑器与插件更新') + '</div>' +
    '<label>HTTP 代理地址<input id="net-url" placeholder="http://127.0.0.1:7890" autocomplete="off"></label>' +
    '<p>支持通过 HTTP 代理访问 HTTPS。localhost 和 127.0.0.1 直连。终端模型会收到代理环境变量，是否采用取决于客户端。</p>' +
    '<div class="net-heading"><b>下载加速</b><label>并行连接<select id="net-count">' +
    Array.from({length:8}, (_,i)=>'<option>'+(i+1)+'</option>').join('') + '</select></label></div>' +
    '<label>镜像前缀 · 每行一个，按顺序尝试<textarea id="net-mirrors" rows="3" spellcheck="false" placeholder="https://mirror.example.com/"></textarea></label>' +
    '<p>镜像前缀后会拼接完整的 GitHub 地址。失败时自动换源，最后回到 GitHub。留空仍支持并行下载与断点续传。清单始终从官方仓库获取。</p>' +
    '<small id="net-feedback" role="status"></small><div class="formend"><button id="net-test">测试仓库连接</button>' +
    '<button id="net-cancel">返回</button><button id="net-save" class="primary">保存网络设置</button></div></section>');
  $('net-ai').value = config.ai;
  $('net-down').value = config.downloads;
  $('net-url').value = config.proxy;
  $('net-count').value = config.connections;
  $('net-mirrors').value = config.mirrors.join('\n');
  const feedback = $('net-feedback');
  const read = () => ({
    ai: $('net-ai').value, downloads: $('net-down').value, proxy: $('net-url').value.trim(),
    connections: Number($('net-count').value),
    mirrors: $('net-mirrors').value.split(/\r?\n/).map(s => s.trim()).filter(Boolean),
  });
  const leave = () => back ? back() : $('modal').close();
  click('net-cancel', leave);
  click('net-save', async () => {
    await send('network', read());
    await leave();
    notice('已保存网络设置，下次请求生效');
  });
  click('net-test', async event => {
    const btn = event.currentTarget;
    btn.disabled = true;
    feedback.textContent = '正在读取 GitHub 官方插件清单…';
    const start = performance.now();
    const timer = setTimeout(() => {
      feedback.textContent = '仍在连接 GitHub。直连较慢时，可尝试系统代理或自定义代理。';
    }, 8000);
    try {
      const value = await send('network-test', read());
      feedback.textContent = '清单连接成功 · ' + value.plugins + ' 个插件 · ' + Math.round(performance.now()-start) + ' ms';
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      clearTimeout(timer);
      btn.disabled = false;
    }
  });
}
