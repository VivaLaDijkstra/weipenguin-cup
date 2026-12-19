// Four-team solver from docs/s1-draft-demo.html. Fields contain MMR and optional allowed positions.
const demo = [
  '2630 3230 3830 4430',
  '5910 5520 5130 4870 4540 4260 4040 3730 3550 3210 3080 2880 2530 2240 1950 1640',
];
const example = [0, 2, 3, 7, 10, 9, 4, 1, 15, 14, 13, 11];
const order = [0, 1, 2, 3, 3, 2, 1, 0, 0, 1, 2, 3, 3, 2, 1, 0];
const bits = Array.from({ length: 16 }, (_, i) => 1 << i);
const sum = (a) => a.reduce((s, v) => s + v, 0);
const indices = (mask) => Array.from({ length: 16 }, (_, i) => i).filter((i) => mask & bits[i]);
const tag = (i) => '#' + String(i + 1).padStart(2, '0');
const fours = [];
for (let a = 0; a < 13; a++)
  for (let b = a + 1; b < 14; b++)
    for (let c = b + 1; c < 15; c++)
      for (let d = c + 1; d < 16; d++)
        fours.push({ mask: bits[a] | bits[b] | bits[c] | bits[d], list: [a, b, c, d] });
function read(raw, n) {
  const tokens = raw.trim().split(/[\s,，、]+/u);
  if (tokens.length !== n || !raw.trim()) throw Error(n === 4 ? '请填满 4 位话事人。' : '请填满 16 位选手。');
  return tokens.map((v, i) => {
    if (!/^[0-9]{1,6}(?:[/][1-5]{1,5})?$/.test(v))
      throw Error((n === 4 ? '话事人' : '选手') + tag(i) + ' 格式有误，请填整数分数或分数/位置。');
    const [mmr, positions = '12345'] = v.split('/');
    return { mmr: Number(mmr), pos: [...positions].reduce((m, k) => m | (1 << (Number(k) - 1)), 0), i };
  });
}
function fits(people) {
  const roles = people.map((p) => p.pos).sort((a, b) => pop(a) - pop(b));
  function pop(n) {
    let s = 0;
    for (; n; n &= n - 1) s++;
    return s;
  }
  function search(i, used) {
    if (i === roles.length) return true;
    for (let avail = roles[i] & ~used; avail; avail &= avail - 1)
      if (search(i + 1, used | (avail & -avail))) return true;
    return false;
  }
  return search(0, 0);
}
function make(raw) {
  const captains = read(raw[0], 4).sort((x, y) => x.mmr - y.mmr || x.i - y.i);
  const players = read(raw[1], 16);
  const all = captains.concat(players);
  const limit = Math.floor(sum(all.map((p) => p.mmr)) / 400);
  const restricted = all.some((p) => p.pos !== 31);
  const groups = captains.map((cap) =>
    restricted ? fours.filter((g) => fits([cap, ...g.list.map((i) => players[i])])) : fours
  );
  return { captains, players, limit, groups, raw, restricted };
}
function priced(base, rate) {
  const price = (p) => Math.floor((p.mmr * rate) / 10000);
  const fees = base.players.map(price),
    leaders = base.captains.map(price);
  // 另外三队即使花光预算，也要能接下剩余选手。
  const low = sum(fees) + sum(leaders) - 3 * base.limit;
  const masks = base.groups.map((a, t) =>
    a
      .filter((g) => {
        const cost = leaders[t] + sum(g.list.map((i) => fees[i]));
        return cost <= base.limit && cost >= low;
      })
      .map((g) => g.mask)
  );
  return { ...base, rate, fees, leaders, masks };
}
function solve(s, picks) {
  const owned = [0, 0, 0, 0],
    taken = [[], [], [], []];
  let used = 0;
  for (let k = 0; k < picks.length; k++) {
    const i = picks[k],
      t = order[k];
    if (!Number.isInteger(i) || i < 0 || i > 15 || t === undefined || used & bits[i])
      throw Error('无效选人记录');
    owned[t] |= bits[i];
    used |= bits[i];
    taken[t].push(i);
  }
  const teams = s.masks.map((list, t) => list.filter((m) => (m & used) === owned[t]));
  const turn = order[picks.length] ?? 0;
  const [b, c, d] = [0, 1, 2, 3].filter((t) => t !== turn);
  let count = 0,
    legal = 0;
  if (teams.every((a) => a.length)) {
    // 用 16 位表示选手集合。先统计另两队每种分法的补集，再查当前队与搭档队。
    const ways = new Uint16Array(65536);
    for (const x of teams[c]) for (const y of teams[d]) if (!(x & y)) ways[65535 ^ (x | y)]++;
    for (const x of teams[turn])
      for (const y of teams[b])
        if (!(x & y)) {
          const n = ways[x | y];
          if (n) {
            count += n;
            legal |= x;
          }
        }
  }
  const left = taken.map((list, t) => s.limit - s.leaders[t] - sum(list.map((i) => s.fees[i])));
  return { taken, used, turn, count, legal: legal & ~used, left };
}
function quote(base) {
  const direct = priced(base, 100);
  if (solve(direct, []).count) return direct;
  if (!solve(priced(base, 0), []).count) return null;
  let lo = 0,
    hi = 100;
  while (hi - lo > 1) {
    const mid = (hi + lo) >> 1;
    if (solve(priced(base, mid), []).count) lo = mid;
    else hi = mid;
  }
  return priced(base, lo);
}

export { demo, example, order, indices, fits, make, priced, solve, quote };
