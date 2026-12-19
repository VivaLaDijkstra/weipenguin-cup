import { demo, example, indices, fits, make, priced, solve, quote } from './draft-solver.js';
import { icon } from './icons.js';
import './draft.css';

const letters = 'ABCD';
const captains = ['南风', '冰糖', '小岛', '北极星'];
const players = '青柠 松子 夜航 落日 芋圆 小满 早茶 墨鱼 白熊 热可可 栗子 雪球 海盐 小麦 山竹 团子'.split(
  ' '
);
const numbered = (i) => '#' + String(i + 1).padStart(2, '0');
const roles = (p) =>
  p.pos === 31 ? '全能' : [1, 2, 3, 4, 5].filter((n) => p.pos & (1 << (n - 1))).join('/') + ' 号位';

export function showDraft(root) {
  root.innerHTML = `
    <section class="page-head wide-head">
      <div><p class="eyebrow"><b></b>赛制提案 · 本地模拟</p><h1>四队试选</h1>
        <p>你来代选四队。每轮反转顺序，确保每队凑齐五个位置且不超支。试选不影响正式分队。</p>
      </div>
      <button class="btn" id="example">试试第 13 手</button>
    </section>
    <div class="draft-board"></div>
    <section class="panel draft-table">
      <div class="section-head">
        <div aria-live="polite"><h2 id="turn"></h2><p id="choice" class="hint"></p></div>
        <div class="actions">
          <button class="btn" id="undo">${icon('undo')}撤回</button>
          <button class="btn" id="reset">重选</button>
          <button class="btn primary" id="auto">自动选完</button>
        </div>
      </div>
      <div id="draft-pool"></div>
      <p class="hint" id="draft-note"></p>
      <textarea aria-label="分队结果" rows="5" hidden id="result" readonly></textarea>
    </section>
    <details class="custom"><summary>换名单试算</summary>
      <p class="hint">按录入顺序编号，空格或逗号分隔。4200 代表全位置，4200/45 代表只打 4、5 号位。名单仅在本页使用。</p>
      <label class="field">4 位话事人（低分先选）<input id="captains" autocomplete="off"></label>
      <label class="field">16 位选手<textarea id="players" rows="3" autocomplete="off"></textarea></label>
      <p class="error" role="alert" id="problem"></p>
      <div class="actions"><button class="btn" id="restore">恢复虚拟名单</button>
        <button class="btn primary" id="apply">按原价试算</button><button class="btn primary" id="discount" hidden></button></div>
    </details>`;

  const $ = (selector) => root.querySelector(selector);
  let season, picks, view, pending, sample;
  const name = (i) => (sample ? players[i] : numbered(i));
  const captain = (i) => (sample ? captains[i] : '队长' + numbered(season.captains[i].i));
  const team = (i) => [captain(i), ...view.taken[i].map(name)];
  function render() {
    view = solve(season, picks);
    const { turn, left, used, legal, count } = view;
    const done = picks.length === 16;
    $('.draft-board').innerHTML = view.taken
      .map(
        (row, t) => `
      <section class="team ${t === turn && !done ? 'picking' : ''}">
        <div class="section-head"><h3>${letters[t]} 队</h3><span>余 ${left[t]} 点</span></div>
        <strong>${captain(t)} <small>队长 · ${season.leaders[t]} 点</small></strong>
        <p>${row.length ? row.map(name).join('、') : '等待选人'}</p>
      </section>`
      )
      .join('');
    $('#turn').textContent = done ? '分队完成' : `第 ${picks.length + 1} / 16 手 · ${letters[turn]} 队选人`;
    $('#choice').textContent = done
      ? '四队各 5 人，位置齐全，均未超支。'
      : `第 ${1 + Math.floor(picks.length / 4)} 轮 · 可选 ${indices(legal).length} 人 · 还有 ${count.toLocaleString('zh-CN')} 种分队方案`;
    $('#undo').disabled = $('#reset').disabled = !picks.length;
    $('#auto').innerHTML = done ? icon('copy') + '复制阵容' : '自动选完';
    $('#result').hidden = true;
    const pool = $('#draft-pool');
    pool.replaceChildren();
    for (const i of indices(65535 ^ used)) {
      const p = season.players[i];
      let reason = '';
      if (!(legal & (1 << i))) {
        const roster = [season.captains[turn], ...view.taken[turn].map((j) => season.players[j]), p];
        reason = season.fees[i] > left[turn] ? '预算不足' : !fits(roster) ? '位置冲突' : '四队无法选满';
      }
      const button = document.createElement('button');
      button.disabled = Boolean(reason);
      button.innerHTML = `<span>${name(i)}<strong>${season.fees[i]} 点</strong></span><small>${reason || p.mmr + ' 分 · ' + roles(p)}</small>`;
      button.onclick = () => {
        if (view.legal & (1 << i)) {
          picks.push(i);
          render();
        }
      };
      pool.append(button);
    }
    const note =
      sample && picks.join() === example.join() ? 'A 队只剩 27 点，要为他们留下 25 点的海盐。' : '';
    $('#draft-note').textContent =
      `${sample ? '虚拟' : '自填'}名单 · 每队 ${season.limit} 点（含队长） · ${season.rate === 100 ? '原价' : season.rate + '% 定价'}。${note}`;
  }

  function clearOffer() {
    pending = null;
    $('#discount').hidden = true;
    $('#apply').hidden = false;
    $('#problem').textContent = '';
  }
  function begin(next, history = [], isSample = false) {
    season = next;
    picks = [...history];
    sample = isSample;
    $('#captains').value = season.raw[0];
    $('#players').value = season.raw[1];
    clearOffer();
    $('.custom').open = false;
    render();
  }
  function loadSample(history) {
    begin(priced(make(demo), 100), history, true);
  }
  $('#undo').onclick = () => {
    picks.pop();
    render();
  };
  $('#reset').onclick = () => begin(season, [], sample);
  $('#example').onclick = () => loadSample(example);
  $('#restore').onclick = () => loadSample([]);
  $('#auto').onclick = async () => {
    if (picks.length === 16) {
      const result = view.taken
        .map((_, i) => `${letters[i]} 队（余 ${view.left[i]} 点） ${team(i).join('、')}`)
        .join('\n');
      try {
        await navigator.clipboard.writeText('微企鹅杯 · 四队试选\n' + result);
        $('#auto').textContent = '阵容已复制';
      } catch {
        $('#result').value = result;
        $('#result').hidden = false;
        $('#result').select();
      }
      return;
    }
    while (picks.length < 16) {
      const choices = indices(view.legal);
      picks.push(choices[Math.floor(Math.random() * choices.length)]);
      view = solve(season, picks);
    }
    render();
  };
  $('#captains').oninput = $('#players').oninput = clearOffer;
  $('#apply').onclick = () => {
    clearOffer();
    try {
      const next = quote(make([$('#captains').value.trim(), $('#players').value.trim()]));
      if (!next) throw Error('位置无法配齐，请调整名单或可打位置。');
      if (next.rate === 100) return begin(next);
      pending = next;
      $('#apply').hidden = true;
      $('#discount').hidden = false;
      $('#discount').textContent = `按 ${next.rate}% 试选`;
      $('#problem').textContent = `按原价无法成队。预算不变时，最高可按原价的 ${next.rate}% 统一定价。`;
    } catch (error) {
      $('#problem').textContent = error.message;
    }
  };
  $('#discount').onclick = () => {
    if (pending) begin(pending);
  };
  loadSample([]);
}
