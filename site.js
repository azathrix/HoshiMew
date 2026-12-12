const buttons = document.querySelectorAll('[data-view]');
const screenLink = document.querySelector('#screen');
const preview = screenLink.querySelector('img');
const editorText = preview.alt;
for (const button of buttons) {
  button.addEventListener('click', () => {
    for (const other of buttons) other.setAttribute('aria-pressed', String(button === other));
    const store = button.dataset.view === 'store';
    screenLink.href = preview.src = store ? 'store.png' : 'editor.png';
    preview.alt = store ? '插件仓库中的彩虹岛韩服和 MC 整合包插件' : editorText;
  });
}

// Keep the last known release link usable when GitHub's API is unavailable.
async function latestRelease() {
  const repo = 'azathrix/HoshiMew';
  const response = await fetch('https://api.github.com/repos/' + repo + '/releases/latest');
  if (!response.ok) return;
  const { tag_name: tag, assets } = await response.json();
  if (!/^v\d+\.\d+\.\d+$/.test(tag)) return;
  const file = 'HoshiMew-Setup-' + tag.slice(1) + '-x64.exe';
  if (!assets.some(asset => asset.name === file)) return;
  document.querySelector('.version span').textContent = tag;
  document.querySelector('.download').href = 'https://github.com/' + repo + '/releases/download/' + tag + '/' + file;
}
latestRelease().catch(() => {});
