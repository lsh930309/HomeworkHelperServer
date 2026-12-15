// 저장소 루트에서 node --test tests/dashboard_gacha_history.test.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';

// Node 20에서도 대시보드가 사용하는 TypeScript로 순수 계산 모듈만 읽는다.
const source = new URL('../src/api/dashboard/frontend/src/gachaHistory.ts', import.meta.url);
const ts = createRequire(source)('typescript');
const { outputText } = ts.transpileModule(readFileSync(source, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2020 },
});
const { buildHistory, filterHistory, periodRange, summarize } = await import(
  'data:text/javascript;base64,' + Buffer.from(outputText).toString('base64')
);

const all = { period: 'all', pool: '', rank: '', search: '' };
const pull = (day, rank, fields = {}) => ({
  time: day + 'T00:01:00+09:00', banner_scheme: 'game', banner_type: '1', banner_id: null,
  item_id: '007', name: '여울', rank, ...fields,
});
const history = (records, game = 'wuwa') => buildHistory({
  game, server: 'asia', uid_masked: '••••', collection_enabled: false, records,
});

test('배너별 최근 최고 등급과 두 획득 사이의 건수는 같은 유형에서만 센다', () => {
  const { rows, banners, milestones } = history([
    pull('2026-05-06', '3'),
    pull('2026-05-05', '5', { banner_type: '2' }),
    pull('2026-05-04', '5'),
    pull('2026-05-03', '4'),
    pull('2026-05-02', '5'),
  ]);
  const card = banners.find(b => b.key === rows[0].pool);
  assert.equal(card.total, 4);
  assert.equal(card.after, 1);
  assert.equal(card.latest, rows[2]);
  assert.equal(banners.find(b => b.key === rows[1].pool).after, 0);
  const hit = milestones.find(m => m.row === rows[2]);
  assert.equal(hit.previous, rows[4]);
  assert.deepEqual(hit.segment, [rows[2], rows[3]]);
  assert.equal(milestones.find(m => m.row === rows[4]).segment, null);
});

test('같은 시각의 반복 품목과 원본 순번을 보존해 다음 페이지의 올바른 획득으로 이동한다', () => {
  const batch = Array.from({ length: 10 }, () => pull('2026-03-03', '3'));
  const { rows, banners, milestones } = history([
    ...batch,
    pull('2026-03-03', '4', { banner_type: '2' }),
    pull('2026-03-02', '5'),
  ]);
  const [hit] = milestones;
  const selected = filterHistory(rows, { ...all, pool: hit.row.pool });
  assert.equal(selected.length, 11);
  assert.deepEqual(selected.slice(0, 10).map(r => r.position), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  assert.ok(selected.slice(0, 10).every(r => r.batchSize === 10));
  assert.equal(hit.offset, 10);
  assert.equal(selected[hit.offset], rows[11]);
  assert.equal(banners.find(b => b.key === hit.row.pool).after, 10);
});

test('최고 등급이 동시각 묶음에 있거나 등급을 알 수 없으면 정확한 경과 횟수를 단정하지 않는다', () => {
  const batch = Array.from({ length: 10 }, (_, i) => pull('2026-02-27', i === 4 ? '5' : '3'));
  const tied = history([...batch, pull('2026-02-25', '5')]);
  assert.equal(tied.banners[0].after, null);
  assert.equal(tied.milestones[0].segment, null);
  const unknown = history([
    pull('2026-02-28', null), pull('2026-02-27', '5'),
    pull('2026-02-26', null), pull('2026-02-25', '5'),
  ], 'hsr');
  assert.equal(unknown.banners[0].after, null);
  assert.equal(unknown.milestones[0].segment, null);
  assert.equal(summarize(unknown.rows)['미상'], 2);
  assert.equal(history([pull('2026-02-28', '3')]).banners[0].after, null);
});

test('호스트 현지 달력 경계와 이름·문자열 ID·등급 필터를 적용해도 배너 전체는 유지한다', () => {
  const today = '2028-03-03';
  assert.deepEqual(periodRange('7d', today), { start: '2028-02-26', end: today });
  assert.deepEqual(periodRange('30d', '2028-01-02'), { start: '2027-12-04', end: '2028-01-02' });
  const { rows, banners } = history([
    pull('2028-03-04', '3'), pull(today, '4'),
    pull('2028-03-01', '3', { item_id: '00A01', name: null }),
    pull('2028-02-29', '3'), pull('2028-02-26', '3'), pull('2028-02-25', '5'),
  ]);
  const search = filters => filterHistory(rows, { ...all, ...filters }, today);
  assert.deepEqual(search({ period: 'month' }), [rows[1], rows[2]]);
  assert.deepEqual(search({ period: 'month', search: '00A01' }), [rows[2]]);
  const matching = search({ period: '7d', pool: rows[0].pool, rank: '3성', search: '여울' });
  assert.deepEqual(matching, [rows[3], rows[4]]);
  assert.equal(summarize(matching)['3성'], 2);
  assert.deepEqual(search({ search: '없는 이름' }), []);
  assert.equal(search(all).length, 6);
  assert.equal(banners[0].after, 5);
});

test('같은 번호의 다른 코드 체계와 빈 계정은 서로의 배너 집계에 영향을 주지 않는다', () => {
  const mixed = history([
    pull('2026-05-06', '4'),
    pull('2026-05-05', '4', { banner_scheme: 'rng.moe' }),
    pull('2026-05-04', '3'),
  ], 'zzz');
  assert.equal(mixed.banners.length, 2);
  assert.notEqual(mixed.rows[0].pool, mixed.rows[1].pool);
  assert.deepEqual(filterHistory(mixed.rows, { ...all, pool: mixed.rows[1].pool }), [mixed.rows[1]]);
  assert.equal(mixed.rows[0].rankLabel, 'S급');
  assert.equal(mixed.rows[0].top, true);
  assert.equal(mixed.rows[1].top, false);
  const empty = history([], 'zzz');
  assert.deepEqual(empty.rows, []);
  assert.deepEqual(empty.groups, []);
  assert.deepEqual(empty.banners, []);
  assert.deepEqual(empty.milestones, []);
});

test('원래 배너로만 분류하고 같은 분류의 복각·콜라보·상시 배너도 따로 선택할 수 있다', () => {
  // 모든 행의 획득품이 같고, API 순서는 화면의 분류 우선순위와 다르다.
  for (const [game, types, expected] of [
    ['wuwa', ['4', '3', '1', '10', '12', '2', '11', '13', '6', '5', '999', '7', '8', '9'], [
      ['character', '캐릭터', [2, 3, 4, 12]], ['weapon', '무기', [5, 6, 7, 13]],
      ['standard', '상시', [0, 1]], ['beginner', '초보자', [8, 9]],
      ['ticket', '선택권', [11]], ['other', '기타', [10]],
    ]],
    ['hsr', ['2', '12', '11', '1', '21', '22'], [
      ['character', '캐릭터', [2, 4]], ['weapon', '무기', [1, 5]],
      ['standard', '상시', [3]], ['beginner', '초보자', [0]],
    ]],
    ['zzz', ['5', '1', '2', '102', '3', '103'], [
      ['character', '캐릭터', [2, 3]], ['weapon', '무기', [4, 5]],
      ['standard', '상시', [1]], ['bangboo', '방부', [0]],
    ]],
  ]) {
    const records = types.map(banner_type => pull('2026-05-01', '3', { banner_type, name: '무기' }));
    const { groups, rows, banners } = history(records, game);
    assert.deepEqual(groups, expected.map(([key, label, items]) => ({ key, label, total: items.length })), game);
    assert.equal(banners.length, types.length);
    if (game === 'wuwa') {
      assert.deepEqual(['7', '8', '9'].map(type => banners.find(b => b.key === 'game:' + type).label),
        ['감사 이벤트 선택권', '새 여정 공명자', '새 여정 무기']);
    }
    for (const [pool, , indices] of expected) {
      assert.deepEqual(filterHistory(rows, { ...all, pool }).map(r => r.index), indices);
      for (const i of indices) {
        const key = 'game:' + types[i];
        assert.equal(rows[i].group, pool);
        assert.equal(banners.find(b => b.key === key).group, pool);
        assert.deepEqual(filterHistory(rows, { ...all, pool: key }), [rows[i]]);
      }
    }
    assert.deepEqual(filterHistory(rows, all), rows);
  }
});

test('젠존제 백업은 확인된 여섯 유형에서만 등급을 해석하고 미확인 코드는 기타에 보존한다', () => {
  const backup = (banner_type, rank) => pull('2026-05-01', rank, { banner_type, banner_scheme: 'rng.moe' });
  const known = ['1001', '2001', '12001', '3001', '13001', '5001'];
  const { rows, groups } = history([
    ...known.flatMap(type => ['4', '3', '2'].map(rank => backup(type, rank))),
    backup('1', '4'), backup('02001', '4'),
  ], 'zzz');
  assert.deepEqual(groups.map(g => [g.key, g.total]), [
    ['character', 6], ['weapon', 6], ['standard', 3], ['bangboo', 3], ['other', 2],
  ]);
  const expected = ['standard', 'character', 'character', 'weapon', 'weapon', 'bangboo'];
  expected.forEach((group, i) => {
    assert.deepEqual(rows.slice(i * 3, i * 3 + 3).map(r => [r.group, r.rankLabel, r.top]), [
      [group, 'S급', true], [group, 'A급', false], [group, 'B급', false],
    ]);
  });
  for (const r of [...rows.slice(-2), ...history([backup('2001', '5')], 'hsr').rows]) {
    assert.equal(r.group, 'other');
    assert.equal(r.top, false);
  }
});

test('같은 분류의 다른 출처와 복각을 건너뛰어 원래 배너의 획득 간격과 위치를 보존한다', () => {
  const backup = { banner_scheme: 'rng.moe', banner_type: '2001' };
  const { rows, milestones, banners } = history([
    pull('2026-05-06', '3', backup),
    pull('2026-05-05', '4', { banner_type: '2' }),
    pull('2026-05-04', '4', backup),
    pull('2026-05-03', '4', { ...backup, banner_type: '12001' }),
    pull('2026-05-02', '2', backup),
    pull('2026-05-01', '4', backup),
  ], 'zzz');
  const hit = milestones.find(m => m.row === rows[2]);
  assert.deepEqual(hit.segment, [rows[2], rows[4]]);
  assert.equal(hit.previous, rows[5]);
  assert.equal(banners.find(b => b.key === hit.row.pool).after, 1);
  assert.equal(filterHistory(rows, { ...all, pool: hit.row.pool })[hit.offset], rows[2]);
  const filters = { period: 'month', pool: 'character', rank: 'S급', search: '여울' };
  assert.deepEqual(filterHistory(rows, filters, '2026-05-04'), [rows[2], rows[3], rows[5]]);
});
