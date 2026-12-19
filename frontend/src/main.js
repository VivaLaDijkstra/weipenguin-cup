import './style.css';
import './fish.js';
import { avatar, decorate, icon } from './icons.js';
import hero from './hero.svg';
import homeHTML from './home.html?raw';
import signupHTML from './signup.html?raw';
import recommendHTML from './recommend.html?raw';
import candidatesHTML from './candidates.html?raw';

const $ = (selector) => document.querySelector(selector);
const content = $('#content');
const status = $('#status');
const url = new URL(location.href);
const path = location.pathname.replace(/\/$/, '') || '/';
const pages = {
  '/': ['赛事大厅', homeHTML, '/api/home', showHome],
  '/signup': ['报名参赛', signupHTML, '/api/home', showSignup],
  '/recommend': ['推举话事人', recommendHTML, '/api/recommend', showRecommend],
  '/candidates': ['话事人墙', candidatesHTML, '/api/candidates', showCandidates],
  '/draft': ['四队试选', '', '/api/home', async () => (await import('./draft.js')).showDraft(content)],
};
const ranks = {
  herald: '先锋',
  guardian: '卫士',
  crusader: '十字军',
  archon: '执政官',
  legend: '传奇',
  ancient: '万古',
  divine: '超凡',
  immortal: '冠绝',
};

decorate(document);
const scheme = matchMedia('(prefers-color-scheme: dark)');
function updateTheme() {
  document.documentElement.classList.toggle('system-dark', scheme.matches);
  const dark = (document.documentElement.dataset.theme || (scheme.matches ? 'dark' : 'light')) === 'dark';
  $('#theme').innerHTML = icon(dark ? 'sun' : 'moon');
  $('#theme').ariaLabel = $('#theme').title = dark ? '切换浅色模式' : '切换深色模式';
  $('meta[name="theme-color"]').content = dark ? '#191815' : '#faf8f3';
  return dark;
}
updateTheme();
scheme.addEventListener?.('change', updateTheme);
$('#theme').onclick = () => {
  const theme = updateTheme() ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem('cup-theme', theme);
  } catch {}
  updateTheme();
};

function announce(message = '', ok = false) {
  status.textContent = message;
  status.hidden = !message;
  status.className = ok ? 'notice' : 'notice error';
  if (message) status.scrollIntoView({ block: 'nearest' });
}
async function api(endpoint, body) {
  const response = await fetch(endpoint, body ? { method: 'POST', body } : {}).catch(() => null);
  const data = await response?.json().catch(() => null);
  if (!data) throw Error('赛事服务连接失败，请检查网络后重试。');
  if (!response.ok) {
    if (response.status === 401) location.assign('/signup');
    throw Error(typeof data.detail === 'string' ? data.detail : '请检查填写内容后再试。');
  }
  return data;
}
function fill(root, data) {
  root.querySelectorAll('[data-field]').forEach((el) => (el.textContent = data[el.dataset.field] ?? ''));
}

document.addEventListener('click', async (e) => {
  const close = e.target.closest('[data-close]');
  if (close) close.closest('dialog').close();
  if (e.target.closest('[data-rules]')) {
    try {
      const rules = $('#rules');
      fill(rules, await api('/api/home'));
      rules.showModal();
    } catch (error) {
      announce(error.message);
    }
  }
});

function full(data) {
  return data.max_players > 0 && data.player_count >= data.max_players;
}
function showHome(data) {
  $('.hero-art').src = hero;
  const stages = [
    ['signup', '报名'],
    ['recommend', '提名'],
    ['vote', '投票'],
    ['auction', '拍卖'],
    ['schedule', '赛程'],
    ['playoff', '淘汰赛'],
    ['done', '收官'],
  ];
  const active = stages.findIndex(([key]) => key === data.stage);
  $('.steps').innerHTML = stages
    .map(
      ([key, label], i) => `
    <li class="${i < active ? 'done' : ''}" ${i === active ? 'aria-current="step"' : ''}>
      <span>${icon(i < active ? 'check' : key)}</span>${label}
    </li>`
    )
    .join('');
  const { max_players: limit, player_count: count, current_player: player } = data;
  $('#availability').textContent =
    limit > 0 ? (full(data) ? '本届已满' : `剩余 ${limit - count} 席`) : '不限名额';
  $('#limit').textContent = limit > 0 ? '/ ' + limit : '';
  const bar = $('.track');
  bar.hidden = limit <= 0;
  bar.setAttribute('aria-valuemax', limit);
  bar.setAttribute('aria-valuenow', Math.min(limit, count));
  $('#progress').style.width = (limit > 0 ? Math.min(100, (count * 100) / limit) : 0) + '%';
  $('#stage-hint').hidden = !data.stage_hint;
  if (player || full(data)) {
    $('#join').href = '/candidates';
    $('#join span').textContent = player ? '去话事人墙' : '查看候选人';
    if (!player) $('#nominate').hidden = true;
  }
  if (player) {
    $('#identity').hidden = false;
    $('#identity').textContent =
      `${player.nickname}，你已报名。` +
      (data.nominations ? `已有 ${data.nominations} 人举荐你。` : '') +
      (data.needs_speech ? '写下喊话就能上墙。' : '');
    if (data.needs_speech) {
      $('#nominate').href = '/recommend?self=1';
      $('#nominate').textContent = '补写喊话';
    }
  }
  renderCards(data.featured);
}

function showSignup(data) {
  if (data.current_player) return location.replace('/');
  const form = $('.form');
  form.hidden = full(data);
  $('#full').hidden = !full(data);
  $('#invite-field').hidden = $('#invite_code').disabled = data.invite_ready;
  const { is_player: player, is_candidate: candidate } = form.elements;
  for (const [key, name] of Object.entries(ranks)) $('#rank_tier').add(new Option(name, key));
  for (let i = 1; i <= 5; i++) {
    $('.positions').insertAdjacentHTML(
      'beforeend',
      `<label><input type="checkbox" name="positions" value="${i}"><span>${i} 号位</span></label>`
    );
  }
  function sync() {
    $('#speech-field').hidden = $('#speech').disabled = !candidate.checked;
    $('#player-fields').hidden = $('#player-fields').disabled = !player.checked;
  }
  candidate.onchange = () => {
    if (candidate.checked) player.checked = true;
    sync();
  };
  player.onchange = () => {
    if (!player.checked) candidate.checked = false;
    sync();
  };
  sync();
}

function showRecommend(data) {
  if (!data.current_player) return;
  $('.form').hidden = false;
  $('#recommend-notice').hidden = true;
  const target = $('#target_id');
  const me = String(data.current_player.id);
  for (const p of data.players) {
    const self = String(p.id) === me;
    const option = new Option(p.nickname + (self ? '（我）' : '') + (p.recommended ? ' · 已举荐' : ''), p.id);
    option.disabled = Boolean(p.recommended);
    target.add(option);
    if (self) $('#self').hidden = option.disabled;
  }
  function update() {
    const self = target.value === me;
    target.form.dataset.self = String(self);
    $('label[for="reason"]').textContent = self ? '我的竞选喊话' : '举荐理由';
    $('#reason-hint').textContent = self
      ? '提交后立即登上话事人墙，喊话将公开。'
      : '同一人只能举荐一次。对方需亲自写下喊话才会上墙。';
    $('.form button[type="submit"]').textContent = self ? '发布喊话' : '提交举荐';
    $('#reason').placeholder = self ? '准备怎么带队？' : '举荐理由将公开，写写为什么选他。';
  }
  $('#self').onclick = () => {
    target.value = me;
    update();
    $('#reason').focus();
  };
  target.onchange = update;
  if (url.searchParams.has('self') && !$('#self').hidden) target.value = me;
  update();
}

function renderCards(candidates, wall) {
  $('.empty').hidden = candidates.length > 0;
  for (const person of candidates) {
    const card = document.createElement(wall ? 'article' : 'a');
    card.className = 'cand';
    card.id = 'candidate-' + person.id;
    if (!wall) card.href = '/candidates#' + card.id;
    const meta = [ranks[person.rank_tier]];
    if (person.positions) meta.push(person.positions.split(',').join(' / ') + ' 号位');
    card.innerHTML = `<div class="cand-head">${avatar(person.id)}<div class="cand-info"><h3></h3><p></p></div>
      <span class="vote-count"></span></div><p class="speech"></p>`;
    card.querySelector('h3').textContent = person.nickname + (person.elected ? ' · 已当选' : '');
    card.querySelector('.cand-info p').textContent = meta.filter(Boolean).join('  ·  ') || '话事人候选';
    card.querySelector('.speech').textContent = person.speech;
    if (wall) {
      if (wall.show_votes) card.querySelector('.vote-count').textContent = person.vote_count + ' 票';
      const action = document.createElement(wall.current_player ? 'button' : 'a');
      action.className = 'btn';
      if (!wall.current_player) {
        action.href = '/signup?next=candidates';
        action.textContent = '报名后投票';
      } else if (wall.voted_candidate_id) {
        const selected = wall.voted_candidate_id === person.id;
        card.classList.toggle('selected', selected);
        action.textContent = selected ? '✓ 我的选择' : '已投票';
        action.disabled = true;
      } else {
        action.textContent = '投一票';
        action.setAttribute('aria-label', '投给' + person.nickname);
        action.onclick = () => confirmVote(person);
      }
      card.append(action);
    }
    $('.cand-list').append(card);
  }
}

function confirmVote(person) {
  const dialog = $('#confirm-vote');
  $('#vote-heading span').textContent = person.nickname;
  const button = $('#vote');
  dialog.showModal();
  button.onclick = async () => {
    button.disabled = true;
    try {
      await api('/api/vote', new URLSearchParams({ candidate_id: person.id }));
      dialog.close();
      await loadPage();
      $('.selected')?.scrollIntoView({ block: 'nearest' });
    } catch (err) {
      dialog.close();
      announce(err.message);
    } finally {
      button.disabled = false;
    }
  };
}
function showCandidates(data) {
  $('#already-voted').hidden = !data.voted_candidate_id;
  $('#vote-visibility').textContent = data.show_votes ? '票数已公开。' : '每人一票，截止后公布票数。';
  renderCards(data.candidates, data);
  if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: 'center' });
}

async function loadPage() {
  if (!Object.hasOwn(pages, path)) return announce('找不到这个页面，请从赛事大厅进入。');
  const [title, html, endpoint, render] = pages[path];
  document.title = title + ' · 微企鹅杯 S1';
  document.querySelector(`.nav a[href="${path}"]`)?.setAttribute('aria-current', 'page');
  const data = await api(endpoint);
  content.innerHTML = html;
  decorate(content);
  fill(content, data);
  $('#preview').hidden = !data.preview;
  $('#who').hidden = !data.current_player;
  $('#who').textContent = data.current_player?.nickname || '';
  $('#who').title = $('#who').textContent;
  announce();
  await render(data);
}

content.addEventListener('submit', async (event) => {
  const form = event.target;
  if (!form.matches('.form')) return;
  event.preventDefault();
  const button = form.querySelector('button[type="submit"]');
  if (button.disabled) return;
  const error = form.querySelector('.error');
  error.hidden = true;
  button.disabled = true;
  try {
    if (path === '/signup' && !form.querySelector('.roles :checked')) throw Error('请至少选一个参赛身份。');
    const self = form.dataset.self === 'true';
    await api(form.action, new FormData(form));
    if (path === '/signup') {
      const next = url.searchParams.get('next');
      return location.replace(['recommend', 'candidates'].includes(next) ? '/' + next : '/');
    }
    if (self) return location.replace('/candidates');
    await loadPage();
    announce('举荐已记录。对方可以在赛事大厅看到你的举荐，发布喊话后就能上墙。', true);
  } catch (err) {
    error.hidden = false;
    error.textContent = err.message;
    error.scrollIntoView({ block: 'nearest' });
  } finally {
    button.disabled = false;
  }
});

async function start() {
  const invite = url.searchParams.get('invite');
  if (invite) {
    await api('/api/invite', new URLSearchParams({ invite: invite.slice(0, 64) }));
    url.searchParams.delete('invite');
    history.replaceState(null, '', url);
  }
  await loadPage();
}

start().catch((err) => {
  announce(err.message);
  const retry = document.createElement('button');
  retry.textContent = '重试';
  retry.className = 'text-link';
  retry.onclick = () => location.reload();
  status.append(' ', retry);
});
window.addEventListener('pageshow', (event) => {
  if (event.persisted) loadPage().catch((err) => announce(err.message));
});
