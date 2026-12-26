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
const {
  autoCollectStatus, buildHistory, filterHistory, gachaTargetPayload, periodRange, selectionStats, summarize,
} = await import(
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
const statsFor = ({ banners, milestones }, game = 'wuwa', pool = '') =>
  selectionStats(game, banners, milestones, pool);
function singleModel(data, game) {
  const { models } = statsFor(data, game);
  assert.equal(models.length, 1);
  return models[0];
}

test('자동 수집 상태 칩은 소녀전선2만 CA 신뢰 여부로 켜기 버튼과 켜짐을 가른다', () => {
  const account = (fields) => ({ game: 'gfl2', server: 'asia', uid_masked: '••••',
    collection_enabled: true, records: [], ...fields });
  // 수집 꺼짐: 게임과 무관하게 꺼짐.
  assert.equal(autoCollectStatus(account({ collection_enabled: false })), 'off');
  // 소전2 수집 켜짐 + CA 미신뢰(필드 없음/false): 켜기 버튼.
  assert.equal(autoCollectStatus(account({})), 'enable');
  assert.equal(autoCollectStatus(account({ capture_trusted: false })), 'enable');
  // 소전2 수집 켜짐 + CA 신뢰: 켜짐.
  assert.equal(autoCollectStatus(account({ capture_trusted: true })), 'on');
  // 다른 게임은 CA 신뢰와 무관하게 수집 켜짐이면 켜짐, hsr은 백업 보관.
  assert.equal(autoCollectStatus(account({ game: 'wuwa' })), 'on');
  assert.equal(autoCollectStatus(account({ game: 'hsr', collection_enabled: false })), 'backup');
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
  const first = milestones.find(m => m.row === rows[4]);
  assert.equal(first.previous, null);
  assert.deepEqual(first.segment, [rows[4]]);
});

test('최신순으로 제공된 10연의 실제 획득 순번을 표시하고 다음 페이지의 올바른 획득으로 이동한다', () => {
  const batch = Array.from({ length: 10 }, () => pull('2026-03-03', '3', { order_known: true }));
  const { rows, banners, milestones } = history([
    ...batch,
    pull('2026-03-03', '4', { banner_type: '2' }),
    pull('2026-03-02', '5'),
  ]);
  const [hit] = milestones;
  const selected = filterHistory(rows, { ...all, pool: hit.row.pool });
  assert.equal(selected.length, 11);
  assert.deepEqual(selected.slice(0, 10).map(r => r.position), [10, 9, 8, 7, 6, 5, 4, 3, 2, 1]);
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
  assert.equal(tied.milestones[0].row.pity.count, null);
  assert.ok(tied.rows.every(r => r.position === null));
  const unknown = history([
    pull('2026-02-28', null), pull('2026-02-27', '5'),
    pull('2026-02-26', null), pull('2026-02-25', '5'),
  ], 'hsr');
  assert.equal(unknown.banners[0].after, null);
  assert.equal(unknown.milestones[0].segment, null);
  assert.equal(summarize(unknown.rows)['미상'], 2);
  assert.equal(history([pull('2026-02-28', null)]).banners[0].after, null);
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

test('원래 배너로만 분류하고 분류 이름은 게임마다 인게임 용어를 쓰며 같은 분류의 배너도 따로 선택할 수 있다', () => {
  // 모든 행의 획득품이 같고, API 순서는 화면의 분류 우선순위와 다르다.
  for (const [game, types, expected] of [
    ['wuwa', ['4', '3', '1', '10', '12', '2', '11', '13', '6', '5', '999', '7', '8', '9'], [
      ['character', '캐릭터', [2, 3, 4, 12]], ['weapon', '무기', [5, 6, 7, 13]],
      ['standard', '레귤러', [0, 1]], ['beginner', '초보자', [8, 9]],
      ['ticket', '감사 타겟 튜닝', [11]], ['other', '기타', [10]],
    ]],
    ['hsr', ['2', '12', '11', '1', '21', '22'], [
      ['character', '캐릭터', [2, 4]], ['weapon', '광추', [1, 5]],
      ['standard', '뭇별의 워프', [3]], ['beginner', '초행길 워프', [0]],
    ]],
    ['zzz', ['5', '1', '2', '102', '3', '103'], [
      ['character', '에이전트', [2, 3]], ['weapon', 'W-엔진', [4, 5]],
      ['standard', '일반', [1]], ['bangboo', '「Bangboo」', [0]],
    ]],
    ['gfl2', ['8', '5', '7', '1', '4', '6', '3'], [
      ['character', '인형', [5, 6]], ['weapon', '무기', [2, 4]],
      ['standard', '일반', [3]], ['beginner', '초보자', [1]], ['other', '기타', [0]],
    ]],
  ]) {
    const records = types.map(banner_type => pull('2026-05-01', '3', { banner_type, name: '무기' }));
    const { groups, rows, banners } = history(records, game);
    assert.deepEqual(groups, expected.map(([key, label, items]) => ({ key, label, total: items.length })), game);
    assert.equal(banners.length, types.length);
    if (game === 'wuwa') {
      assert.deepEqual(banners.slice(0, 6).map(b => b.key),
        ['game:1', 'game:2', 'game:12', 'game:13', 'game:3', 'game:4']);
      assert.deepEqual(['7', '8', '9'].map(type => banners.find(b => b.key === 'game:' + type).label),
        ['감사 타겟 튜닝', '캐릭터 새출발 튜닝', '무기 새출발 튜닝']);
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

test('신규 픽업 근거가 들어오면 같은 유형의 다음 회차 보장과 반천 통계를 함께 다시 계산한다', () => {
  for (const [game, banner_type, rank, item_id, odds] of [
    ['wuwa', '1', '5', '1699', 50],
    ['zzz', '2', '4', '1991', 50],
    ['zzz', '3', '4', '14199', 75],
  ]) {
    const hit = (day, banner_id, featured) =>
      pull('2026-01-0' + day, rank, { banner_type, banner_id, item_id, featured });
    const records = [
      hit(4, null, true),
      pull('2026-01-03', '3', { banner_type, banner_id: '11' }),
      { ...hit(2, '11', null), item_id: '88888' },
      hit(1, '10', true),
    ];
    const initial = history(records, game);
    assert.deepEqual(initial.milestones.map(m => m.row.pity.result), ['unknown', 'unknown', 'win']);
    assert.match(history(records.slice(1), game).banners[0].next, /미확인/);
    assert.equal(singleModel(initial, game).attempts, 1);
    const confirmed = records.with(2, { ...records[2], featured: false });
    const nextCard = history(confirmed.slice(1), game).banners[0];
    assert.match(nextCard.next, /확천/);
    assert.equal(nextCard.after, 1);
    const data = history(confirmed, game);
    assert.deepEqual(data.milestones.map(m => m.row.pity.result), ['guaranteed', 'loss', 'win']);
    assert.deepEqual(data.milestones.map(m => m.row.pity.count), [2, 1, 1]);
    assert.match(data.banners[0].next, /반천장/);
    const model = singleModel(data, game);
    assert.deepEqual([model.wins, model.attempts, model.winRate], [1, 2, 50]);
    assert.equal(model.pickupLuck.expected, 2 * odds / 100);
    assert.deepEqual(model.stackLuck, singleModel(initial, game).stackLuck);
    assert.equal(records[2].featured, null);
  }
});

test('판정 불일치와 모르는 유형은 경쟁 없음과 다르며 신규 근거를 다른 배너에 적용하지 않는다', () => {
  const result = (game, banner_type, item_id, featured, banner_id = null) =>
    history([pull('2026-01-01', game === 'zzz' ? '4' : '5',
      { banner_type, item_id, banner_id, featured })], game).rows[0].pity.result;
  assert.equal(result('wuwa', '1', '1404'), 'win');
  assert.equal(result('wuwa', '1', '1404', null), 'unknown');
  assert.equal(result('wuwa', '1', '1404', false), 'unknown');
  assert.equal(result('zzz', '2', '1211', true), 'unknown');
  assert.equal(result('zzz', '2', '1241', true), 'unknown');
  assert.equal(result('zzz', '2', '1241', undefined, '02001002'), 'unknown');
  assert.equal(result('wuwa', '999', '1404', true), 'unknown');
  assert.equal(result('wuwa', '2', '21020015', true), null);
  assert.equal(result('zzz', '1', '1211', false), null);
  assert.equal(result('zzz', '102', '1991', true), 'unknown');
  assert.equal(result('wuwa', '10', '1699', true), 'unknown');
  assert.equal(result('hsr', '11', '1999', true), 'unknown');
  const tied = history([true, false].map(featured => pull('2026-01-01', '5', { item_id: '1699', featured })));
  assert.deepEqual(tied.rows.map(r => r.pity.result), ['unknown', 'unknown']);
  assert.equal(singleModel(tied, 'wuwa').attempts, 0);
});

test('보장 직후 다시 픽뚫로 보이는 기록은 승패를 보류하고 다음 확실한 픽업에서 상태를 회복한다', () => {
  const records = [true, true, false, false].map((featured, i) =>
    pull('2026-01-0' + (4 - i), '5', { item_id: featured ? '1699' : '1104', featured }));
  assert.match(history(records.slice(2)).banners[0].next, /미확인/);
  const data = history(records);
  assert.deepEqual(data.rows.map(r => r.pity.result), ['win', 'unknown', 'unknown', 'loss']);
  assert.equal(singleModel(data, 'wuwa').attempts, 2);
});

test('젠존제 맞춤 변조의 픽뚫 후보는 과거 픽업·미확인 회차와 구분한다', () => {
  const hit = (day, banner_type, banner_id, item_id) => pull(day, '4', { banner_type, banner_id, item_id });
  const prior = hit('2025-01-01', '2', '2001001', '1191');
  const outcome = id => history([hit('2026-01-02', '2', id, '1241'), prior], 'zzz').rows[0].pity.result;
  assert.equal(outcome('2001002'), 'win');
  assert.equal(outcome('2001061'), 'loss');
  assert.equal(outcome(null), 'unknown');
});

test('젠존제 복각도 반천으로 시작하고 회차가 바뀌어도 직전 스택과 픽뚫 보장을 이어간다', () => {
  for (const [banner_type, banner_id, pickup, miss, odds] of [
    ['102', '2002001', '1401', '1211', '50/50'],
    ['103', '3002001', '14140', '14121', '75/25'],
  ]) {
    const records = [pickup, miss, pickup].map((item_id, i) =>
      pull('2026-01-0' + (3 - i), '4', { banner_type, banner_id, item_id }));
    const first = history(records.slice(2), 'zzz');
    assert.equal(first.rows[0].pity.result, 'win');
    assert.ok(first.banners[0].next.includes(odds));
    const newPhase = pull('2026-04-01', '3', { banner_type, banner_id: banner_id.slice(0, -1) + '4' });
    const newPhaseStart = history([newPhase, ...records.slice(1)], 'zzz');
    assert.match(newPhaseStart.banners[0].next, /확천.*픽업 확정/);
    assert.equal(newPhaseStart.banners[0].after, 1);
    const guaranteed = history([
      { ...records[0], time: '2026-04-02T00:01:00+09:00', banner_id: newPhase.banner_id },
      newPhase, ...records.slice(1),
    ], 'zzz');
    assert.equal(guaranteed.rows[0].pity.count, 2);
    assert.equal(guaranteed.rows[0].pity.result, 'guaranteed');
    assert.ok(guaranteed.banners[0].next.includes(odds));
  }
});

test('스타레일은 캐릭터·광추의 상시와 한정 판정을 확인한 항목에만 적용한다', () => {
  for (const [banner_type, featured, standard] of [
    ['11', '1308', '1104'], ['12', '23001', '23002'],
  ]) {
    const records = ['99999999', featured, featured, standard, featured].map((item_id, i) =>
      pull('2026-02-0' + (5 - i), '5', { banner_type, item_id }));
    const { rows, banners } = history(records, 'hsr');
    assert.deepEqual(rows.slice(0, 4).map(r => r.pity.result), ['unknown', 'win', 'guaranteed', 'loss']);
    assert.match(banners[0].next, /보장 미상/);
    assert.doesNotMatch(banners[0].next, /반천장|픽업 확정/);
    assert.match(history(records.slice(3), 'hsr').banners[0].next, /픽업 확정/);
  }
});

test('스타레일 초보자 워프는 조기 5성으로 보장만 소진하고 50회에 종료한다', () => {
  const records = Array.from({ length: 50 }, (_, i) =>
    pull('2026-01-01', i === 45 ? '5' : '3', {
      banner_type: '2', time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
    }));
  const card = n => history(records.slice(-n), 'hsr').banners[0];
  assert.equal(card(4).cap, 50);
  const ongoing = card(40);
  assert.doesNotMatch(ongoing.reason, /종료/);
  assert.match(ongoing.reason, /첫 5성 보장 사용/);
  assert.match(ongoing.next, /추가 보장 없음/);
  assert.match(card(50).reason, /종료/);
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

test('젠존제는 같은 일반 채널의 출처가 바뀌어도 스택을 이어가고 복각은 따로 센다', () => {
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
  assert.equal(banners.length, 2);
  assert.equal(rows[1].pool, rows[2].pool);
  assert.notEqual(rows[1].pool, rows[3].pool);
  assert.equal(rows[1].pity.count, 1);
  assert.equal(rows[2].pity.count, 2);
  assert.equal(rows[3].pity.count, 1);
  assert.deepEqual(hit.segment, [rows[2], rows[4]]);
  assert.equal(hit.previous, rows[5]);
  assert.equal(banners.find(b => b.key === hit.row.pool).after, 1);
  assert.equal(filterHistory(rows, { ...all, pool: hit.row.pool })[hit.offset], rows[2]);
  const filters = { period: 'month', pool: 'character', rank: 'S급', search: '여울' };
  assert.deepEqual(filterHistory(rows, filters, '2026-05-04'), [rows[2], rows[3], rows[5]]);
});

test('10연 안의 두 최고 등급은 서로 다른 간격으로 표시하고 검색 후에도 판정을 유지한다', () => {
  const batch = Array.from({ length: 10 }, (_, i) => pull('2026-04-10', [2, 8].includes(i) ? '5' : '3', {
    order_known: true, item_id: i === 2 ? '1603' : i === 8 ? '1104' : '007',
  }));
  const older = pull('2026-03-01', '5', { item_id: '1404' });
  const { rows, banners } = history([...batch, older]);
  assert.equal(banners[0].after, 2);
  assert.deepEqual([rows[2], rows[8], rows[10]].map(r => r.pity.count), [6, 2, 1]);
  assert.equal(rows[8].pity.result, 'loss');
  assert.equal(rows[2].pity.result, 'guaranteed');
  assert.equal(rows[10].pity.tone, 'early');
  assert.equal(rows[10].pity.result, 'win');
  const [hit] = filterHistory(rows, { ...all, rank: '5성', period: '7d', search: '1603' }, '2026-04-11');
  assert.equal(hit.pity.count, 6);
  assert.equal(hit.pity.result, 'guaranteed');
});

const initial = (n, banner_type, item_id, top = '5') => Array.from({ length: n }, (_, i) =>
  pull('2026-01-01', i ? '3' : top, {
    time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
    banner_type, item_id: i ? '007' : item_id,
  }));

test('명조 콜라보 첫 루시는 해당 유형 첫 기록부터 74회와 반천 성공으로 집계한다', () => {
  const records = initial(74, '10', '1511');
  const before = history(records.slice(1)).banners[0];
  assert.equal(before.after, 73);
  assert.match(before.next, /반천/);
  const data = history(records);
  const [hit] = data.milestones;
  const stats = singleModel(data);
  assert.equal(hit.previous, null);
  assert.equal(hit.segment.length, 74);
  assert.equal(hit.row.copy, '명함');
  assert.deepEqual(hit.row.pity, { count: 74, tone: 'late', label: '천장급', result: 'win' });
  assert.deepEqual([stats.average, stats.intervals, stats.attempts, stats.winRate], [74, 1, 1, 100]);
  const loss = history([pull('2026-01-01', '5', { item_id: '1104' })]);
  assert.equal(loss.rows[0].pity.result, 'loss');
  assert.equal(singleModel(loss).winRate, 0);
  assert.match(loss.banners[0].next, /확천/);
});

test('첫 구간도 순서·등급 미상 또는 상한 초과면 승리나 횟수를 추정하지 않는다', () => {
  const [hit, previous] = initial(2, '1', '1404');
  for (const records of [
    [hit, { ...previous, time: hit.time }], [hit, { ...previous, rank: null }], initial(81, '1', '1404'),
  ]) {
    const data = history(records);
    const { rows } = data;
    const stats = singleModel(data);
    assert.equal(rows[0].pity.count, null);
    assert.equal(rows[0].pity.label, null);
    assert.deepEqual([stats.intervals, stats.attempts], [0, 0]);
  }
});

test('최초 50회 보장과 후속 상한을 구분하고 단발 선택권을 평균과 천장에서 제외한다', () => {
  for (const [game, type, id, top] of [
    ['wuwa', '5', '1104', '5'], ['hsr', '2', '1003', '5'], ['zzz', '1', '1211', '4'],
  ]) {
    const first = history(initial(50, type, id, top), game);
    assert.equal(first.rows[0].pity.label, '천장');
    const stats = singleModel(first, game);
    assert.deepEqual([stats.average, stats.attempts], [50, 0]);
  }
  const later = history([
    ...initial(60, '1', '1101', '4'), pull('2025-01-01', '4', { item_id: '1211' }),
  ], 'zzz');
  assert.equal(later.rows[0].pity.count, 60);
  assert.equal(later.banners[0].cap, 90);
  const ticket = history(initial(1, '7', '1104'));
  assert.equal(ticket.rows[0].pity.label, null);
  assert.deepEqual(statsFor(ticket).models, []);
});

test('최고 등급 획득 간격 색은 게임별 확률 상승과 후반 경계에서 전환한다', () => {
  for (const [game, banner_type, cap, orange, red] of [
    ['wuwa', '1', 80, 66, 71], ['wuwa', '2', 80, 66, 71],
    ['zzz', '2', 90, 74, 79], ['zzz', '3', 80, 65, 70],
    ['gfl2', '1', 80, 59, 64], ['gfl2', '3', 80, 59, 64], ['gfl2', '4', 70, 51, 56],
    ['hsr', '11', 90, 74, 79], ['hsr', '12', 80, 66, 71],
  ]) {
    const top = game === 'zzz' ? '4' : '5';
    for (const [distance, tone, label] of [
      [1, 'early', '비틱'], [orange - 1, 'early', '비틱'], [orange, 'middle', '확률업'],
      [red - 1, 'middle', '확률업'], [red, 'late', '천장급'], [cap - 1, 'late', '천장급'], [cap, 'late', '천장'],
    ]) {
      const records = Array.from({ length: distance + 1 }, (_, i) =>
        pull('2026-01-01', i === 0 || i === distance ? top : '3', {
          banner_type, time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
        }));
      const { rows, banners } = history(records, game);
      assert.equal(banners[0].cap, cap);
      assert.equal(rows[0].pity.count, distance);
      assert.equal(rows[0].pity.tone, tone, [game, banner_type, distance].join('/'));
      assert.equal(rows[0].pity.label, label);
      assert.equal(rows.at(-1).pity.label, '비틱');
    }
  }
});

test('캐릭터 획득 차수는 계정 내에서 배너를 넘어 이어지고 필터로 재계산하지 않는다', () => {
  const records = Array.from({ length: 8 }, (_, i) => pull('2026-01-0' + (8 - i), '5', {
    item_id: '1404', banner_type: i % 2 ? '1' : '12',
  }));
  const { rows } = history(records);
  assert.deepEqual(rows.map(r => r.copy), ['8번째 획득', '6돌', '5돌', '4돌', '3돌', '2돌', '1돌', '명함']);
  assert.deepEqual(filterHistory(rows, { ...all, pool: 'game:1' }).map(r => r.copy), ['6돌', '4돌', '2돌', '명함']);
  assert.equal(history([records[0]]).rows[0].copy, '명함');
  const mixed = history([
    pull('2026-02-03', '4', { item_id: '14119' }),
    pull('2026-02-02', '4', { item_id: '1191', banner_type: '5' }),
    pull('2026-02-01', '4', { item_id: '1211' }),
  ], 'zzz');
  assert.deepEqual(mixed.rows.map(r => r.copy), [null, null, '명함']);
  assert.equal(history([pull('2026-02-03', '4', { item_id: '21050076' })]).rows[0].copy, null);
});

test('동시각에 반복된 캐릭터는 순번을 확인할 때만 각각의 차수를 붙이고 뒤의 차수에는 모두 센다', () => {
  const entry = (day, fields = {}) => pull(day, '4', { item_id: '1102', ...fields });
  const tied = entry('2026-02-02', { order_known: true });
  const copies = other => history([entry('2026-02-03'), tied, other]).rows.map(r => r.copy);
  assert.deepEqual(copies(tied), ['2돌', '1돌', '명함']);
  assert.deepEqual(copies(entry('2026-02-02')), ['2돌', null, null]);
  assert.deepEqual(copies({ ...tied, banner_type: '2' }), ['2돌', null, null]);
});

test('젠존제 계정 전체와 개별 선택 모두 캐릭터 50%와 무기 75%, 상시 첫 보장을 분리한다', () => {
  const records = [
    ['1', '1211'], ['1', '1101'],
    ['2', '1191'], ['2'], ['2', '1211'], ['2', '1191'], ['2', '1191'],
    ['3', '14119'], ['3'], ['3'], ['3', '14119'],
  ].map(([banner_type, item_id], i) => pull('2026-01-' + (10 + i), item_id ? '4' : '2', {
    banner_type, item_id: item_id ?? '12001',
  })).reverse();
  const data = history(records, 'zzz');
  const select = pool => statsFor(data, 'zzz', pool);
  const { models, won } = select('');
  assert.equal(won, 25921);
  assert.deepEqual(models.map(m => m.key), ['character', 'weapon', 'game:1']);
  const [character, weapon, standard] = models;
  // 캐릭터 1·2·1·1회 중 한 번은 픽뚫 뒤 확정이므로 반천 3전만 비교한다.
  assert.deepEqual([character.intervals, character.average, character.wins, character.attempts], [4, 1.25, 2, 3]);
  close(character.winRate, 66.66666667);
  assert.deepEqual([character.stackLuck.n, character.stackLuck.observed, character.stackLuck.expected], [4, 5, 250]);
  assert.equal(character.stackLuck.deltaPulls, -61.2);
  assert.equal(character.pickupLuck.expected, 1.5);
  close(character.pickupLuck.deltaPp, 16.66666667);
  assert.deepEqual([weapon.intervals, weapon.average, weapon.wins, weapon.attempts, weapon.winRate], [2, 2, 2, 2, 100]);
  assert.deepEqual(weapon.stackLuck, { n: 2, observed: 4, expected: 100, deltaPulls: -48 });
  assert.deepEqual(weapon.pickupLuck, { n: 2, observed: 2, expected: 1.5, deltaPp: 25 });
  assert.deepEqual([standard.intervals, standard.average, standard.competing, standard.pickupLuck], [2, 1, false, null]);
  close(standard.stackLuck.expected, 105.80848206);
  assert.equal(standard.stackLuck.deltaPulls, -51.9);
  for (const [pool, group, model, won] of [
    ['game:2', 'character', character, 11782], ['game:3', 'weapon', weapon, 9426],
  ]) {
    const card = select(pool);
    assert.equal(card.won, won);
    assert.equal(card.models.length, 1);
    assert.equal(card.models[0].key, pool);
    assert.equal(card.models[0].competing, true);
    assert.deepEqual(card.models[0].pickupLuck, model.pickupLuck);
    assert.deepEqual(card.models[0].stackLuck, model.stackLuck);
    assert.deepEqual(select(group).models, [model]);
  }
  const incomplete = singleModel(history([pull('2026-01-01', '3')]));
  assert.deepEqual([incomplete.intervals, incomplete.average, incomplete.attempts, incomplete.winRate],
    [0, null, 0, null]);
});

test('분류로 돌아오면 같은 모델의 복각·콜라보를 합치고 진행 중인 뽑기는 환산에만 더한다', () => {
  const data = history([
    pull('2026-01-08', '3', { item_id: '21050076' }),
    pull('2026-01-07', '5', { banner_type: '2', item_id: '21020015' }),
    pull('2026-01-06', '5', { banner_type: '10', item_id: '1511' }),
    pull('2026-01-05', '5', { banner_type: '12', item_id: '1404' }),
    pull('2026-01-04', '3', { banner_type: '12' }),
    pull('2026-01-03', '3', { banner_type: '12' }),
    pull('2026-01-02', '5', { item_id: '1104' }),
    pull('2026-01-01', '3', { banner_type: '8' }),
  ]);
  const select = pool => statsFor(data, 'wuwa', pool);
  for (const [pool, mean, rate, won] of [
    ['game:1', 1, 0, 4713], ['game:12', 3, 100, 7069], ['game:2', 1, null, 2356],
    ['game:8', null, null, 2356], ['character', 5 / 3, 200 / 3, 16495],
  ]) {
    const { models, won: cost } = select(pool);
    assert.equal(models.length, 1);
    assert.deepEqual([models[0].key, models[0].average, models[0].winRate], [pool, mean, rate]);
    assert.equal(cost, won);
  }
  assert.deepEqual(select('').models.map(m => [m.key, m.intervals, m.competing]),
    [['character', 3, true], ['weapon', 1, false]]);
  assert.deepEqual(select('game:999').models, []);
  assert.equal(select('game:999').won, null);
});

test('캐릭터 레귤러 튜닝과 무기 레귤러 튜닝은 같은 분류에서도 별개로 비교한다', () => {
  const data = history([
    pull('2026-01-03', '5', { banner_type: '3', item_id: '1104' }),
    pull('2026-01-02', '5', { banner_type: '4', item_id: '21020015' }),
    pull('2026-01-01', '3', { banner_type: '4' }),
  ]);
  const stats = statsFor(data, 'wuwa', 'standard');
  assert.deepEqual(stats.models.map(m => [m.label, m.average, m.competing, m.pickupLuck]),
    [['캐릭터 레귤러 튜닝', 1, false, null], ['무기 레귤러 튜닝', 2, false, null]]);
  assert.equal(stats.won, 7069);
  assert.deepEqual(statsFor(data, 'wuwa', 'game:4').models, [stats.models[1]]);
});

function close(actual, expected, epsilon = 1e-6) {
  assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < epsilon,
    '기댓값 ' + expected + ', 실제 ' + actual);
}

test('40회에 획득한 구간은 게임별 일반·최초 보장 기댓값과 횟수로 비교한다', () => {
  // 최초 50회 기댓값은 매 회차에 처음 획득하는 확률로 가중 평균한 값이다.
  for (const [game, type, mean, deltaPulls] of [
    ['wuwa', '1', 55.55555556, -15.6],
    ['zzz', '2', 62.5, -22.5],
    ['hsr', '11', 62.5, -22.5],
    ['zzz', '3', 50, -10],
    ['zzz', '5', 50, -10],
    ['gfl2', '1', 52.91005291, -12.9],
    ['gfl2', '3', 52.91005291, -12.9],
    ['gfl2', '4', 45.87155963, -5.9],
    ['gfl2', '6', 52.91005291, -12.9],
    ['gfl2', '7', 45.87155963, -5.9],
    ['hsr', '12', 53.47593583, -13.5],
    ['wuwa', '5', 41.34466923, -1.3],
    ['zzz', '1', 43.30848206, -3.3],
    ['hsr', '2', 43.30848206, -3.3],
  ]) {
    const data = history(initial(40, type, '007', game === 'zzz' ? '4' : '5'), game);
    const { stackLuck, pickupLuck } = singleModel(data, game);
    assert.deepEqual([stackLuck.n, stackLuck.observed], [1, 40]);
    close(stackLuck.expected, mean);
    assert.equal(stackLuck.deltaPulls, deltaPulls);
    assert.equal(pickupLuck, null);
  }
});

test('평균 스택은 초과한 횟수, 반천 성공률은 초과한 퍼센트포인트로 각각 비교한다', () => {
  const slow = singleModel(history(initial(74, '1', '1404')));
  const fast = singleModel(history(initial(1, '1', '1104')));
  assert.equal(slow.stackLuck.deltaPulls, 18.4);
  assert.equal(fast.stackLuck.deltaPulls, -54.6);
  assert.equal(slow.pickupLuck.deltaPp, 50);
  assert.equal(fast.pickupLuck.deltaPp, -50);
  const weapon = singleModel(history(initial(50, '3', '14119', '4'), 'zzz'), 'zzz');
  assert.equal(weapon.stackLuck.deltaPulls, 0);
  assert.equal(weapon.pickupLuck.deltaPp, 25);
  const guaranteed = singleModel(history(initial(40, '2', '21020015')));
  assert.equal(guaranteed.stackLuck.n, 1);
  assert.equal(guaranteed.pickupLuck, null);
});

test('모형 밖의 구간을 이론 비교에서 제외하되 원래의 평균과 이력은 보존한다', () => {
  for (const records of [[], initial(1, '7', '1104'), initial(1, '999', '1104')]) {
    assert.deepEqual(statsFor(history(records)).models, []);
  }
  const invalid = singleModel(history(initial(81, '1', '1404')));
  assert.equal(invalid.stackLuck, null);
  assert.equal(invalid.pickupLuck, null);
  const beginner = singleModel(history([
    ...initial(20, '2', '1104'), pull('2025-01-01', '5', { banner_type: '2', item_id: '1003' }),
  ], 'hsr'), 'hsr');
  assert.deepEqual([beginner.intervals, beginner.average], [2, 10.5]);
  assert.deepEqual([beginner.stackLuck.n, beginner.stackLuck.observed], [1, 1]);
});

test('원화는 일반 충전 기준으로 계정 합산 뒤 한 번만 반올림하고 전용권과 미확인 유형은 제외한다', () => {
  const cost = (game, types) => statsFor(history(types.map(banner_type => pull('2026-01-01', '3', { banner_type })), game), game);
  for (const [game, discounted, regular] of [['wuwa', '5', '6'], ['hsr', '2', '1']]) {
    const stats = cost(game, [...Array(10).fill(discounted), regular, '999']);
    assert.equal(stats.won, 21208);
  }
  const zzz = cost('zzz', [...Array(10).fill('1'), '5']);
  assert.equal(zzz.won, 23564);
  assert.equal(cost('wuwa', ['7']).won, null);
  assert.equal(cost('zzz', ['5']).won, null);
  assert.equal(cost('hsr', []).won, null);
});

test('픽뚫 직후만 보장하며 명조 무기와 상시에는 반천장 승리를 표시하지 않는다', () => {
  for (const [game, banner_type, featured, standard] of [
    ['wuwa', '1', '1404', '1104'], ['zzz', '2', '1191', '1211'], ['zzz', '3', '14119', '14110'],
  ]) {
    const records = [featured, featured, standard, featured].map((item_id, i) =>
      pull('2026-04-0' + (4 - i), game === 'zzz' ? '4' : '5', { item_id, banner_type }));
    const { rows, banners } = history(records, game);
    assert.deepEqual(rows.slice(0, 3).map(r => r.pity.result), ['win', 'guaranteed', 'loss']);
    assert.match(history(records.slice(2), game).banners[0].next, /확정/);
    assert.match(banners[0].next, /반천장/);
  }
  for (const banner_type of ['2', '3', '4', '13']) {
    const { rows } = history(['2026-04-02', '2026-04-01'].map(day =>
      pull(day, '5', { item_id: '21050076', banner_type })));
    assert.ok(rows.every(r => r.pity.result !== 'win'));
  }
});

test('수집 대상 등록 본문은 게임별 서버 코드와 숫자 UID일 때만 만든다', () => {
  assert.deepEqual(gachaTargetPayload('gfl2', ' haoplay-kr ', ' 0123 '), { game: 'gfl2', server: 'haoplay-kr', uid: '0123' });
  assert.deepEqual(gachaTargetPayload('wuwa', 'sea', '700000001'), { game: 'wuwa', server: 'sea', uid: '700000001' });
  assert.deepEqual(gachaTargetPayload('zzz', 'prod_gf_jp', '1300000001'),
    { game: 'zzz', server: 'prod_gf_jp', uid: '1300000001' });
  // 프리셋 게임은 목록 밖 서버를 받지 않고, 소녀전선2는 호스트와 같은 문자 규칙만 허용한다.
  assert.equal(gachaTargetPayload('wuwa', 'america', '700000001'), null);
  assert.equal(gachaTargetPayload('zzz', 'asia', '1300000001'), null);
  assert.equal(gachaTargetPayload('gfl2', 'haoplay kr', '1'), null);
  assert.equal(gachaTargetPayload('gfl2', '', '1'), null);
  // UID는 숫자만, 모두 0인 값은 거부한다. 지원하지 않는 게임도 거부한다.
  for (const uid of ['', '000', '12a', '-1', '1.5']) assert.equal(gachaTargetPayload('gfl2', 'haoplay-kr', uid), null);
  assert.equal(gachaTargetPayload('hsr', 'prod_official_asia', '800000001'), null);
});

test('소녀전선2는 확정된 규칙 표로 명조·젠존제와 같은 스택·픽업 판정과 통계를 쓴다', () => {
  const gfl2 = (day, rank, fields = {}) => pull(day, rank, { banner_type: '3', item_id: '1066', ...fields });
  const data = history([
    gfl2('2026-05-09', '4'),
    gfl2('2026-05-08', '5', { featured: true, banner_id: '302' }),
    gfl2('2026-05-07', '4', { banner_id: '302' }),
    gfl2('2026-05-06', '5', { featured: false, banner_id: '301' }),
    gfl2('2026-05-05', '5', { featured: true, banner_id: '301' }),
    gfl2('2026-05-04', '5', { banner_type: '1', item_id: '1080' }),
    gfl2('2026-05-03', '5', { banner_type: '6', banner_id: '61', item_id: '1090' }),
    gfl2('2026-05-02', '4', { banner_type: '6', banner_id: null }),
    gfl2('2026-05-01', '5', { banner_type: '4', banner_id: '401', featured: false, item_id: '10002' }),
  ], 'gfl2');
  const card = key => data.banners.find(b => b.key === key);
  // 지정 발주는 회차와 관계없이 한 카운터이고 80회 천장, 50/50이다.
  assert.equal(card('game:3').cap, 80);
  assert.equal(card('game:3').after, 1);
  assert.equal(card('game:3').next, '반천장 · 50/50');
  const results = data.milestones.filter(m => m.row.pool === 'game:3').map(m => m.row.pity.result);
  // 최신순: 픽뚫 직후 픽업은 확천, 그 앞의 픽업은 첫 구간이라 반천장 성공이다.
  assert.deepEqual(results, ['guaranteed', 'loss', 'win']);
  // 군비 강화도 회차와 관계없이 한 카운터이고 70회 천장, 75/25이며 픽뚫 뒤 다음 5성이 확정이다.
  assert.equal(card('game:4').cap, 70);
  assert.equal(card('game:4').next, '확천 · 픽업 확정');
  // 일반 발주는 상시 배너라 80회 천장만 세고 픽업 경쟁과 다음 보장 안내가 없다.
  assert.equal(data.milestones.find(m => m.row.pool === 'game:1').row.pity.result, null);
  assert.deepEqual([card('game:1').cap, card('game:1').next], [80, '']);
  // 선택형은 banner_id가 있으면 회차별, 없으면 유형 단위로 묶는다. 호스트 판정이 없는 5성은 미상이다.
  assert.equal(data.milestones.find(m => m.row.pool === 'game:6:61').row.pity.result, 'unknown');
  assert.equal(card('game:6:61').next, '픽업 보장 미확인');
  assert.equal(card('game:6').total, 1);
  assert.equal(card('game:6').cap, 80);
  // 선택형 인형 회차도 지정 발주와 같은 80회 규칙의 종합 확률로 기대 평균과 비교한다.
  const [characters] = statsFor(data, 'gfl2', 'character').models;
  assert.deepEqual([characters.intervals, characters.stackLuck.n, characters.stackLuck.observed], [4, 4, 5]);
  close(characters.stackLuck.expected, 211.64021164);
  assert.equal(characters.stackLuck.deltaPulls, -51.6);
  assert.deepEqual([characters.attempts, characters.wins], [2, 1]);
  // 초보자 발주는 기댓값 규칙이 없어 실제 평균에만 들어간다.
  const beginner = singleModel(history(initial(10, '5', '1066'), 'gfl2'), 'gfl2');
  assert.deepEqual([beginner.average, beginner.stackLuck], [10, null]);
});

test('소녀전선2 지정 발주와 군비 강화는 회차가 바뀌어도 스택과 반천 상태를 이어 가고 저장 시작점은 반천이다', () => {
  for (const [banner_type, cap, odds] of [['3', 80, '50/50'], ['4', 70, '75/25']]) {
    const key = 'game:' + banner_type;
    const row = (day, rank, banner_id, featured) =>
      pull('2026-03-0' + day, rank, { banner_type, banner_id, featured });
    // 5성이 아직 없으면 다음 5성은 반천이다.
    const empty = history([row(1, '4', '301')], 'gfl2');
    assert.deepEqual(empty.banners.map(b => [b.key, b.cap, b.next]), [[key, cap, '반천장 · ' + odds]]);
    const records = [
      row(7, '5', '303', true),
      row(6, '5', '302', true),
      row(5, '4', '302'),
      row(4, '4', '301'),
      row(3, '5', '301', false),
      row(2, '4', '301'),
      row(1, '5', '301', true),
    ];
    // 앞 회차의 픽뚫과 그 뒤에 쌓은 스택은 새 회차로 넘어간다.
    const carried = history(records.slice(2), 'gfl2').banners;
    assert.deepEqual(carried.map(b => [b.key, b.after, b.next]), [[key, 2, '확천 · 픽업 확정']]);
    // 최신순: 확천 뒤의 픽업은 반천 성공, 회차를 넘긴 3회째 픽업은 확천, 상시 품목은 픽뚫, 첫 픽업은 반천 성공이다.
    const data = history(records, 'gfl2');
    assert.deepEqual(data.milestones.map(m => [m.row.banner_id, m.row.pity.result, m.row.pity.count]),
      [['303', 'win', 1], ['302', 'guaranteed', 3], ['301', 'loss', 2], ['301', 'win', 1]]);
    assert.equal(data.banners[0].next, '반천장 · ' + odds);
    const model = singleModel(data, 'gfl2');
    assert.deepEqual([model.intervals, model.stackLuck.n, model.attempts, model.wins], [4, 4, 3, 2]);
  }
});

test('소녀전선2는 인형만 배너를 넘어서 획득 차수를 세며 동시각의 서로 다른 유형은 순서를 확정하지 않는다', () => {
  const doll = { item_id: '1066', catalogItem: { kind: 'character', rank: '5' } };
  const copies = rows => history(rows, 'gfl2').rows.map(r => r.copy);
  const entries = Array.from({ length: 8 }, (_, i) =>
    pull('2026-06-0' + (8 - i), '5', { ...doll, banner_type: i % 2 ? '1' : '3' }));
  assert.deepEqual(copies(entries), ['잉여 파편', '6돌', '5돌', '4돌', '3돌', '2돌', '1돌', '명함']);
  assert.deepEqual(copies([entries[0]]), ['명함']);
  const tied = { ...entries[2], order_known: true };
  assert.deepEqual(copies([entries[0], tied, tied]), ['2돌', '1돌', '명함']);
  assert.deepEqual(copies([entries[0], tied, { ...tied, banner_type: '1' }]), ['2돌', null, null]);
  assert.deepEqual(copies([tied, { ...tied, order_known: undefined }]), [null, null]);
  assert.deepEqual(copies([
    pull('2026-06-02', '5', { item_id: '10002', catalogItem: { kind: 'weapon', rank: '5' } }),
    pull('2026-06-01', '5', { item_id: '1066' }),
    pull('2026-05-01', '4', { item_id: '1038', catalogItem: { kind: 'character', rank: '4' } }),
  ]), [null, null, '명함']);
});

test('소녀전선2는 150개, 초보자만 120개로 계산하며 선택한 발주만 한국 일반 충전 가치로 환산한다', () => {
  const types = ['1', '3', '4', '6', '7', ...Array(10).fill('5'), '8', '9', '10', '999'];
  const data = history(types.map(banner_type => pull('2026-01-01', '3', { banner_type, banner_id: '42' })), 'gfl2');
  for (const [key, won] of [
    ['', 31374], ['character', 4827], ['game:7:42', 2413], ['game:5', 19307], ['other', null],
  ]) {
    assert.equal(statsFor(data, 'gfl2', key).won, won, key);
  }
});

test('소녀전선2 선택형은 회차의 첫 5성이 확정이고 그 뒤는 호스트의 상시 품목 대조로 반천과 확천을 세며 판정이 없으면 보류한다', () => {
  for (const [banner_type, odds] of [['6', '50/50'], ['7', '75/25']]) {
    const data = (banner_id, ...results) => history(results.map((featured, i) =>
      pull('2026-02-0' + (8 - i), '5', { banner_type, banner_id, featured })), 'gfl2');
    // 회차 ID가 없는 기록은 유형 단위로 같은 규칙을 쓴다.
    for (const banner_id of ['61', null]) {
      const key = 'game:' + banner_type + (banner_id ? ':61' : '');
      // 5성이 아직 없는 회차의 다음 5성은 확정이다.
      const empty = history([pull('2026-02-01', '4', { banner_type, banner_id })], 'gfl2');
      assert.deepEqual(empty.banners.map(b => [b.key, b.next]), [[key, '확천 · 픽업 확정']]);
      // 회차의 첫 5성은 확정이라 반천 시도·성공·승률·픽업 운에 넣지 않고, 그 다음 5성부터 반천이다.
      const first = data(banner_id, true);
      assert.equal(first.rows[0].pity.result, 'guaranteed');
      assert.equal(first.banners[0].next, '반천장 · ' + odds);
      const opened = singleModel(first, 'gfl2');
      assert.deepEqual([opened.competing, opened.attempts, opened.wins, opened.winRate, opened.pickupLuck],
        [true, 0, 0, null, null]);
      // 최신순: 픽뚫 직후의 픽업은 확천, 상시 품목은 픽뚫, 확정 뒤의 픽업은 반천 성공, 첫 픽업은 확정이다.
      const saved = data(banner_id, true, false, true, true);
      assert.deepEqual(saved.banners.map(b => b.key), [key]);
      assert.deepEqual(saved.rows.map(r => r.pity.result), ['guaranteed', 'loss', 'win', 'guaranteed']);
      const model = singleModel(saved, 'gfl2');
      assert.deepEqual([model.competing, model.attempts, model.wins, model.winRate], [true, 2, 1, 50]);
      assert.equal(model.pickupLuck.deltaPp, banner_type === '7' ? -25 : 0);
      assert.match(saved.banners[0].next, /반천장/);
      assert.match(data(banner_id, false).banners[0].next, /확천/);
      // 판정이 없는 5성과 그 직후의 픽업, 연속된 픽뚫은 승패를 정하지 않는다.
      const pending = data(banner_id, true, undefined);
      assert.deepEqual(pending.rows.map(r => r.pity.result), ['unknown', 'unknown']);
      assert.equal(singleModel(pending, 'gfl2').attempts, 0);
      assert.match(data(banner_id, undefined).banners[0].next, /미확인/);
      assert.equal(data(banner_id, false, false).rows[0].pity.result, 'unknown');
    }
    // 회차마다 사슬이 따로다. 앞 회차가 픽업으로 끝나도 새 회차의 첫 5성은 확정이고,
    // 앞 회차의 픽뚫과 남은 스택은 새 회차로 넘어가지 않는다.
    const round = (day, rank, banner_id, featured) =>
      pull('2026-02-0' + day, rank, { banner_type, banner_id, featured });
    const rounds = history([
      round(7, '5', '63', true),
      round(6, '5', '63', true),
      round(5, '4', '62'),
      round(4, '5', '62', false),
      round(3, '5', '62', true),
      round(2, '5', '61', true),
    ], 'gfl2');
    const pool = id => 'game:' + banner_type + ':' + id;
    assert.deepEqual(rounds.milestones.map(m => [m.row.pool, m.row.pity.result, m.row.pity.count]), [
      [pool(63), 'win', 1], [pool(63), 'guaranteed', 1],
      [pool(62), 'loss', 1], [pool(62), 'guaranteed', 1], [pool(61), 'guaranteed', 1],
    ]);
    assert.deepEqual(rounds.banners.map(b => [b.key, b.after, b.next]), [
      [pool(61), 0, '반천장 · ' + odds], [pool(62), 1, '확천 · 픽업 확정'], [pool(63), 0, '반천장 · ' + odds],
    ]);
    const model = singleModel(rounds, 'gfl2');
    assert.deepEqual([model.intervals, model.stackLuck.n, model.attempts, model.wins], [5, 5, 2, 1]);
  }
});

test('소녀전선2 일반 발주는 상시 배너로 다루어 호스트 판정이 있어도 반천·확천 없이 스택만 센다', () => {
  const data = history([true, false, undefined].map((featured, i) =>
    pull('2026-02-0' + (3 - i), '5', { banner_type: '1', banner_id: '11', featured })), 'gfl2');
  assert.deepEqual(data.rows.map(r => [r.pool, r.pity.result, r.pity.count]),
    [['game:1', null, 1], ['game:1', null, 1], ['game:1', null, 1]]);
  const [card] = data.banners;
  assert.deepEqual([card.group, card.cap, card.after, card.next, card.reason], ['standard', 80, 0, '', '']);
  const model = singleModel(data, 'gfl2');
  assert.deepEqual([model.competing, model.attempts, model.winRate, model.pickupLuck], [false, 0, null, null]);
  assert.deepEqual([model.intervals, model.average, model.stackLuck.n], [3, 1, 3]);
});

test('소녀전선2 초보자 발주는 첫 5성 뒤에도 총 50회까지 열려 있다', () => {
  const rows = [pull('2026-05-02', '5', { banner_type: '5' }), pull('2026-05-01', '4', { banner_type: '5' })];
  const card = history(rows, 'gfl2').banners[0];
  assert.equal(card.reason, '첫 5성 보장 사용');
  assert.equal(card.next, '추가 보장 없음');
  const full = history(Array.from({ length: 50 }, (_, i) => pull('2026-05-' + String(i % 28 + 1).padStart(2, '0'), i ? '3' : '5',
    { banner_type: '5' })), 'gfl2').banners[0];
  assert.equal(full.reason, '배너 종료');
});

// 오래된 순서의 구간 목록을 최신순 기록으로 만든다. n회째가 최고 등급이며 open이면 아직 얻지 못한 뽑기 n회다.
const timeline = (segments, top = '5') => segments.flatMap(({ n, open, ...hit }) =>
  Array.from({ length: n }, (_, i) => !open && i === n - 1 ? { ...hit, rank: top }
    : { banner_type: hit.banner_type, banner_id: hit.banner_id, rank: '3' }))
  .map(({ rank, ...fields }, i) => pull('', rank, {
    ...fields, time: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
  })).reverse();
const won = (n, fields) => ({ n, item_id: '1404', banner_type: '1', ...fields });
const lost = (n, fields) => won(n, { item_id: '1104', ...fields });
const unsure = (n, fields) => won(n, { item_id: '88888', ...fields });
const open = (n, fields) => won(n, { open: true, ...fields });
const costOf = (segments, game) =>
  singleModel(history(timeline(segments, game === 'zzz' ? '4' : '5'), game), game).pickupCost;
function sameCost(actual, n, observed, expected, deltaPulls) {
  assert.ok(actual, '픽업 획득 평균이 있어야 한다');
  assert.deepEqual([actual.n, actual.observed, actual.deltaPulls], [n, observed, deltaPulls]);
  close(actual.expected, expected);
}

test('픽업 획득 평균은 직전 픽업 다음부터 이번 픽업까지 픽뚫과 확천을 합산하고 기존 통계는 바꾸지 않는다', () => {
  // 명조 기대 = 1 ÷ 1.8% × 1.5 = 83.3333회.
  sameCost(costOf([won(5), won(10), won(20)]), 2, 30, 166.66666667, -68.3);
  const model = singleModel(history(timeline([won(1), lost(30), won(70)])));
  sameCost(model.pickupCost, 1, 100, 83.33333333, 16.7);
  close(model.average, 101 / 3);
  assert.deepEqual([model.intervals, model.wins, model.attempts], [3, 1, 2]);
  assert.deepEqual([model.stackLuck.n, model.stackLuck.observed, model.stackLuck.deltaPulls], [3, 101, -21.9]);
  close(model.stackLuck.expected, 166.66666667);
});

test('픽업 획득 평균은 저장 첫 구간과 픽업을 아직 얻지 못한 구간을 빼고 완결 구간이 없으면 비운다', () => {
  for (const segments of [
    [open(20)], [won(30)], [lost(30)], [lost(30), won(40)],
    [won(1), open(20)], [won(1), lost(30)], [won(1), lost(30), open(20)],
  ]) assert.equal(costOf(segments), null);
  // 저장 전부터 이어졌을 수 있는 픽뚫·확천은 버리고 그 픽업 다음부터 센다.
  sameCost(costOf([lost(30), won(40), won(7)]), 1, 7, 83.33333333, -76.3);
  sameCost(costOf([won(1), won(10), lost(30), open(20)]), 1, 10, 83.33333333, -73.3);
});

test('픽업 획득 평균은 판정·횟수를 확정할 수 없는 구간만 빼고 픽업을 확인한 다음 구간부터 다시 센다', () => {
  assert.equal(costOf([won(1), unsure(20)]), null);
  assert.equal(costOf([won(1), unsure(20), won(30)]), null);
  assert.equal(costOf([won(1), lost(5), unsure(20), won(30)]), null);
  assert.equal(costOf([won(1), won(81)]), null);
  sameCost(costOf([won(1), won(10), unsure(20), won(30), won(40), won(50)]), 3, 100, 250, -50);
  // 확천이어야 할 자리의 픽뚫은 모순이라 다음 픽업까지 버린다.
  sameCost(costOf([won(1), lost(5), lost(6), won(7), won(8)]), 1, 8, 83.33333333, -75.3);
  // 판정 미상 뒤의 픽뚫은 직전 픽업을 모르므로 그 확천까지 버리고 다음 픽업부터 센다.
  sameCost(costOf([won(1), unsure(20), lost(5), won(6), won(7)]), 1, 7, 83.33333333, -76.3);
  // 구간 안에 등급을 모르는 뽑기가 있으면 횟수를 확정할 수 없다.
  const records = timeline([won(1), won(10)]);
  assert.equal(singleModel(history(records.with(4, { ...records[4], rank: null }))).pickupCost, null);
});

test('픽업 획득 기대는 배너의 종합 확률과 픽업 확률로 정하고 회차 ID가 바뀌어도 이어지는 배너는 합산한다', () => {
  for (const [game, banner_type, pickup, miss, expected, deltaPulls, phases = []] of [
    ['wuwa', '1', '1404', '1104', 83.33333333, -43.3],
    ['wuwa', '12', '1404', '1104', 83.33333333, -43.3],
    ['zzz', '2', '1191', '1211', 93.75, -53.8],
    ['zzz', '102', '1401', '1211', 93.75, -53.8, ['2002001', '2002001']],
    ['zzz', '3', '14119', '14110', 62.5, -22.5],
    ['hsr', '11', '1308', '1104', 93.75, -53.8],
    ['hsr', '12', '23001', '23002', 66.84491979, -26.8],
    ['gfl2', '3', '1066', '1066', 79.36507937, -39.4, ['301', '302']],
    ['gfl2', '4', '10002', '10002', 57.33944954, -17.3, ['401', '402']],
  ]) {
    const judged = featured => game === 'gfl2' ? { featured } : {};
    const segment = (n, item_id, featured, banner_id = null) => ({ n, banner_type, item_id, banner_id, ...judged(featured) });
    sameCost(costOf([
      segment(1, pickup, true, phases[0]), segment(15, miss, false, phases[0]), segment(25, pickup, true, phases[1]),
    ], game), 1, 40, expected, deltaPulls);
  }
});

test('픽업 획득 평균은 픽업 100%·상시·초보자 배너에서 비운다', () => {
  for (const [game, types] of [
    ['wuwa', ['2', '3', '4', '5', '13']], ['zzz', ['1', '5']], ['hsr', ['1', '2']], ['gfl2', ['1', '5']],
  ]) for (const banner_type of types) {
    const hit = { banner_type, item_id: '21020015', featured: true };
    const model = singleModel(history(timeline([won(3, hit), won(4, hit), won(5, hit)], game === 'zzz' ? '4' : '5'), game), game);
    assert.deepEqual([model.intervals, model.pickupCost], [3, null], game + '/' + banner_type);
  }
});

test('소녀전선2 선택 발주의 픽업 획득 평균은 회차 첫 구간을 확천 기대로 세고 회차끼리 잇지 않는다', () => {
  for (const [banner_type, first, later, deltas] of [
    ['6', 52.91005291, 79.36507937, [-42.9, -51.1, -55.6, -44.4]],
    ['7', 45.87155963, 57.33944954, [-35.9, -36.6, -41.1, -37.4]],
  ]) {
    const at = (banner_id, featured) => ({ banner_type, banner_id, featured });
    const cost = (...segments) => costOf(segments, 'gfl2');
    const [a, miss, b] = [at('61', true), at('61', false), at('62', true)];
    assert.equal(cost(open(10, a)), null);
    sameCost(cost(won(10, a)), 1, 10, first, deltas[0]);
    sameCost(cost(won(10, a), won(20, a)), 2, 30, first + later, deltas[1]);
    sameCost(cost(won(10, a), won(5, miss), won(6, a)), 2, 21, first + later, deltas[2]);
    // 앞 회차의 픽뚫과 남은 스택은 새 회차의 첫 구간에 더하지 않는다.
    sameCost(cost(won(10, a), won(5, miss), open(3, a), won(7, b)), 2, 17, first * 2, deltas[3]);
    // 회차 첫 5성의 판정이 없으면 그 뒤에 확인한 픽업 다음부터 센다.
    sameCost(cost(won(10, at('61')), won(5, a), won(6, a)), 1, 6, later, banner_type === '6' ? -73.4 : -51.3);
  }
});

test('분류로 묶은 픽업 획득 평균은 시간이 섞인 두 배너를 각각의 구간으로 센다', () => {
  const other = { banner_type: '12' };
  const data = history(timeline([
    won(1), won(1, other), open(4), lost(10, other), won(3), won(20, other),
    lost(2), won(5, other), won(10), open(6, other),
  ]));
  const cost = pool => statsFor(data, 'wuwa', pool).models[0].pickupCost;
  // 일반 한정은 4+3, 2+10회, 복각은 10+20, 5회다.
  sameCost(cost('game:1'), 2, 19, 166.66666667, -73.8);
  sameCost(cost('game:12'), 2, 35, 166.66666667, -65.8);
  for (const pool of ['character', '']) sameCost(cost(pool), 4, 54, 333.33333333, -69.8);
});

test('픽업 획득 최악 값은 반천 배너의 보장 상한 두 배이며 완결 구간이 없어도 보인다', () => {
  for (const [game, banner_type, max, miss] of [
    ['wuwa', '1', 160, '1104'], ['wuwa', '12', 160, '1104'],
    ['zzz', '2', 180, '1211'], ['zzz', '3', 160, '14110'],
    ['hsr', '11', 180, '1104'], ['hsr', '12', 160, '23002'],
    ['gfl2', '3', 160, '1066'], ['gfl2', '4', 140, '10002'],
  ]) {
    const worst = segments => singleModel(history(timeline(segments, game === 'zzz' ? '4' : '5'), game), game).pickupWorst;
    const hit = { banner_type, item_id: miss, featured: false };
    for (const segments of [[open(3, hit)], [lost(3, hit)]]) {
      assert.deepEqual(worst(segments), { min: max, max }, game + '/' + banner_type);
    }
  }
  assert.deepEqual(singleModel(history(timeline([won(1), won(10)]))).pickupWorst, { min: 160, max: 160 });
  // 픽업 경쟁이 없으면 최악 값도 없다.
  assert.equal(singleModel(history(timeline([won(3, { banner_type: '2', item_id: '21020015' })]))).pickupWorst, null);
});

test('소녀전선2 선택 발주의 최악 값은 회차 첫 구간이 상한 한 번이고 분류로 묶으면 실제 구간의 범위다', () => {
  for (const [banner_type, fixed, cap] of [['6', '3', 80], ['7', '4', 70]]) {
    const at = (banner_id, featured = true) => ({ banner_type, banner_id, featured });
    const worst = (...segments) => singleModel(history(timeline(segments), 'gfl2'), 'gfl2').pickupWorst;
    const once = { min: cap, max: cap }, twice = { min: cap * 2, max: cap * 2 }, both = { min: cap, max: cap * 2 };
    assert.deepEqual(worst(open(3, at('61'))), once);
    assert.deepEqual(worst(won(3, at('61'))), once);
    assert.deepEqual(worst(won(3, at('61')), won(4, at('62'))), once);
    assert.deepEqual(worst(won(3, at('61')), won(4, at('61'))), both);
    // 첫 5성의 판정이 없으면 다음에 완결될 구간은 반천에서 시작한다.
    assert.deepEqual(worst(won(3, at('61', null))), twice);
    const pickup = { banner_type: fixed, featured: true };
    assert.deepEqual(worst(won(1, pickup), won(2, pickup)), twice);
    assert.deepEqual(worst(won(1, pickup), won(2, pickup), won(3, at('61'))), both);
  }
});
