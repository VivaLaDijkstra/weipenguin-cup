(function () {
  var launcher = document.getElementById('fish-launcher');
  var panel = document.getElementById('fish-panel');
  var closeBtn = document.getElementById('fish-close');
  var log = document.getElementById('fish-log');
  var form = document.getElementById('fish-form');
  var input = document.getElementById('fish-input');
  var sendBtn = document.getElementById('fish-send');
  if (!launcher || !panel || !log || !form || !input || !sendBtn) return;

  var busy = false;
  var typing = null;

  function scrollDown() {
    log.scrollTop = log.scrollHeight;
  }

  function addMsg(text, kind) {
    var el = document.createElement('div');
    el.className = 'fish-msg ' + (kind === 'me' ? 'is-me' : 'is-bot');
    if (kind === 'error') el.className += ' is-error';
    el.textContent = text;
    log.appendChild(el);
    scrollDown();
    return el;
  }

  function showTyping() {
    if (typing) return;
    typing = document.createElement('div');
    typing.className = 'fish-msg is-bot is-typing';
    typing.textContent = '正在翻阅赛事章程';
    log.appendChild(typing);
    scrollDown();
  }

  function hideTyping() {
    if (typing && typing.parentNode) typing.parentNode.removeChild(typing);
    typing = null;
  }

  function setBusy(state) {
    busy = state;
    sendBtn.disabled = state;
    input.disabled = state;
    if (state) showTyping(); else hideTyping();
    if (!state && !panel.hidden) input.focus();
  }

  function openPanel() {
    panel.hidden = false;
    launcher.setAttribute('aria-expanded', 'true');
    scrollDown();
    setTimeout(function () { input.focus(); }, 30);
  }

  function closePanel() {
    panel.hidden = true;
    launcher.setAttribute('aria-expanded', 'false');
    launcher.focus();
  }

  launcher.addEventListener('click', function () {
    if (panel.hidden) openPanel(); else closePanel();
  });

  if (closeBtn) closeBtn.addEventListener('click', closePanel);
  panel.querySelectorAll('.quick button').forEach(function (button) {
    button.addEventListener('click', function () {
      if (busy) return;
      input.value = button.textContent;
      form.requestSubmit();
    });
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !panel.hidden) closePanel();
  });

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    var text = (input.value || '').trim();
    if (!text || busy) return;

    addMsg(text, 'me');
    input.value = '';
    setBusy(true);

    fetch('/api/fish/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text })
    }).then(function (res) {
      if (!res.ok) throw new Error('bad status ' + res.status);
      return res.json();
    }).then(function (data) {
      setBusy(false);
      var reply = data && typeof data.reply === 'string' ? data.reply : '';
      addMsg(reply || '它这次没说话。可以再问一次。', 'bot');
    }).catch(function () {
      setBusy(false);
      addMsg('没连上。可能是网络，也可能是它在斟酌措辞。稍后再问一次。', 'error');
    });
  });
})();
