import test from 'node:test';
import assert from 'node:assert/strict';
import { demo, example, indices, make, quote, solve, priced } from './src/draft-solver.js';

test('第 13 手为 A 队留下唯一买得起的选手', () => {
  const view = solve(quote(make(demo)), example);
  assert.equal(view.turn, 3);
  assert.deepEqual(view.left, [27, 36, 43, 44]);
  assert.deepEqual(indices(view.legal), [5, 6]);
  assert.equal(view.count, 2);
});

test('四轮都可以走到不超支的终局', () => {
  const state = quote(make(demo));
  for (let seed = 0; seed < 16; seed++) {
    const picks = [];
    for (let k = 0; k < 16; k++) {
      const view = solve(state, picks);
      const legal = indices(view.legal);
      assert.ok(legal.length);
      assert.equal(view.turn, Math.floor(k / 4) % 2 ? 3 - (k % 4) : k % 4);
      picks.push(legal[(seed + k) % legal.length]);
    }
    const end = solve(state, picks);
    assert.equal(new Set(picks).size, 16);
    assert.equal(end.legal, 0);
    assert.equal(end.count, 1);
    assert.ok(end.left.every((left) => left >= 0));
    assert.ok(end.taken.every((row) => row.length === 4));
  }
  assert.throws(() => solve(state, [1, 1]), /无效/);
});

test('分别检查位置无解、预算折价和名单格式', () => {
  assert.throws(() => make(['1 2 3', demo[1]]), /4 位话事人/);
  assert.equal(quote(make(['3000 3000 3000 3000', '3000/1 '.repeat(16)])), null);
  const roster = make(['3000 3000 3000 5000', '3000 '.repeat(16)]);
  assert.equal(quote(roster).rate, 93);
  assert.equal(solve(priced(roster, 94), []).count, 0);
  const restricted = quote(make(['3000/1 '.repeat(4), '3000/2 3000/3 3000/4 3000/5 '.repeat(4)]));
  assert.ok(restricted);
  assert.ok(!indices(solve(restricted, [0, 1, 2, 3]).legal).includes(7));
});
