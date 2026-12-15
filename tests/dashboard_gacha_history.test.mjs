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
const { buildHistory, comparisonSpread, filterHistory, periodRange, summarize } = await import(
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
      assert.deepEqual(banners.slice(0, 6).map(b => b.key),
        ['game:1', 'game:2', 'game:12', 'game:13', 'game:3', 'game:4']);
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
  const { milestones: [hit], stats } = history(records);
  assert.equal(hit.previous, null);
  assert.equal(hit.segment.length, 74);
  assert.equal(hit.row.copy, '명함');
  assert.deepEqual(hit.row.pity, { count: 74, tone: 'late', label: '천장급', result: 'win' });
  assert.deepEqual([stats.average, stats.intervals, stats.attempts, stats.winRate], [74, 1, 1, 100]);
  const loss = history([pull('2026-01-01', '5', { item_id: '1104' })]);
  assert.equal(loss.rows[0].pity.result, 'loss');
  assert.equal(loss.stats.winRate, 0);
  assert.match(loss.banners[0].next, /확천/);
});

test('첫 구간도 순서·등급 미상 또는 상한 초과면 승리나 횟수를 추정하지 않는다', () => {
  const [hit, previous] = initial(2, '1', '1404');
  for (const records of [
    [hit, { ...previous, time: hit.time }], [hit, { ...previous, rank: null }], initial(81, '1', '1404'),
  ]) {
    const { stats, rows } = history(records);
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
    assert.deepEqual([first.stats.average, first.stats.attempts], [50, 0]);
  }
  const later = history([
    ...initial(60, '1', '1101', '4'), pull('2025-01-01', '4', { item_id: '1211' }),
  ], 'zzz');
  assert.equal(later.rows[0].pity.count, 60);
  assert.equal(later.banners[0].cap, 90);
  const ticket = history(initial(1, '7', '1104'));
  assert.equal(ticket.rows[0].pity.label, null);
  assert.deepEqual([ticket.stats.intervals, ticket.stats.attempts], [0, 0]);
});

test('최고 등급 획득 간격 색은 게임별 확률 상승과 후반 경계에서 전환한다', () => {
  for (const [game, banner_type, cap, orange, red] of [
    ['wuwa', '1', 80, 66, 71], ['wuwa', '2', 80, 66, 71],
    ['zzz', '2', 90, 74, 79], ['zzz', '3', 80, 65, 70],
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

test('계정 평균은 완결 구간만, 통합 반천 성공률은 확정과 경쟁 없는 배너를 뺀 승패만 센다', () => {
  const records = [
    ['1', '1211'], ['1', '1101'],
    ['2', '1191'], ['2'], ['2', '1211'], ['2', '1191'], ['2', '1191'],
    ['3', '14119'], ['3'], ['3'], ['3', '14119'],
  ].map(([banner_type, item_id], i) => pull('2026-01-' + (10 + i), item_id ? '4' : '2', {
    banner_type, item_id: item_id ?? '12001',
  })).reverse();
  const { stats } = history(records, 'zzz');
  // 상시 1·1회, 캐릭터 1·2·1·1회, 무기 1·3회. 승패는 캐릭터 2승 1패와 무기 2승.
  assert.equal(stats.intervals, 8);
  assert.equal(stats.average, 11 / 8);
  assert.deepEqual([stats.wins, stats.attempts, stats.winRate], [4, 5, 80]);
  const { stackLuck, pickupLuck } = stats;
  assert.deepEqual([stackLuck.n, stackLuck.observed], [8, 11]);
  // 상시 초회 50회 제한 + 일반 90회형 5구간 + 엔진 80회형 2구간
  close(stackLuck.expected, 455.8084820609);
  close(stackLuck.z, (455.8084820609 - 11) / Math.sqrt(4283.2512153986));
  // 반천 50% 3회와 75% 2회, 확천 및 상시 제외
  assert.deepEqual([pickupLuck.n, pickupLuck.observed, pickupLuck.expected], [5, 4, 3]);
  close(pickupLuck.z, 1 / Math.sqrt(1.125));
  close(pickupLuck.percentile, 82.71107069, 0.0001);
  const incomplete = history([pull('2026-01-01', '3')]).stats;
  assert.deepEqual([incomplete.intervals, incomplete.average, incomplete.attempts, incomplete.winRate],
    [0, null, 0, null]);
});

function close(actual, expected, epsilon = 1e-6) {
  assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < epsilon,
    '기댓값 ' + expected + ', 실제 ' + actual);
}

test('게임별 일반 구간과 최초 50회 제한은 서로 다른 분산으로 획득 운을 계산한다', () => {
  // 독립 계산 기준값. 매 회차에 처음 획득하는 확률로 평균과 분산을 직접 합산하고
  // 40회에 획득한 사례의 백분위는 Python statistics.NormalDist로 산출했다.
  for (const [game, type, mean, variance, percentile] of [
    ['wuwa', '1', 55.55555556, 591.44357939, 73.87934325],
    ['zzz', '2', 62.5, 597.89499650, 82.12591363],
    ['hsr', '11', 62.5, 597.89499650, 82.12591363],
    ['zzz', '3', 50, 556.18355350, 66.42260193],
    ['zzz', '5', 50, 556.18355350, 66.42260193],
    ['hsr', '12', 53.47593583, 515.91497411, 72.35077527],
    ['wuwa', '5', 41.34466923, 219.90788843, 53.61252042],
    ['zzz', '1', 43.30848206, 181.40912591, 59.70195674],
    ['hsr', '2', 43.30848206, 181.40912591, 59.70195674],
  ]) {
    const { stackLuck, pickupLuck } = history(initial(40, type, '007', game === 'zzz' ? '4' : '5'), game).stats;
    assert.deepEqual([stackLuck.n, stackLuck.observed], [1, 40]);
    close(stackLuck.expected, mean);
    close(stackLuck.z, (mean - 40) / Math.sqrt(variance));
    close(stackLuck.percentile, percentile, 0.0001);
    assert.equal(pickupLuck, null);
  }
});

test('적게 뽑은 경우와 많이 이긴 경우에 각각 더 유리한 이론 위치를 표시한다', () => {
  const slow = history(initial(74, '1', '1404')).stats;
  const fast = history(initial(1, '1', '1104')).stats;
  close(slow.stackLuck.percentile, 22.41002433, 0.0001);
  close(fast.stackLuck.percentile, 98.75604244, 0.0001);
  close(slow.pickupLuck.percentile, 84.13447461, 0.0001);
  close(fast.pickupLuck.percentile, 15.86552539, 0.0001);
  const weapon = history(initial(50, '3', '14119', '4'), 'zzz').stats;
  close(weapon.stackLuck.percentile, 50, 0.0001);
  const guaranteed = history(initial(40, '2', '21020015')).stats;
  assert.equal(guaranteed.stackLuck.n, 1);
  assert.equal(guaranteed.pickupLuck, null);
});

test('모형 밖의 구간을 이론 비교에서 제외하되 원래의 평균과 이력은 보존한다', () => {
  for (const records of [[], initial(1, '7', '1104'), initial(1, '999', '1104'), initial(81, '1', '1404')]) {
    const { stats } = history(records);
    assert.equal(stats.stackLuck, null);
    assert.equal(stats.pickupLuck, null);
  }
  const beginner = history([
    ...initial(20, '2', '1104'), pull('2025-01-01', '5', { banner_type: '2', item_id: '1003' }),
  ], 'hsr').stats;
  assert.deepEqual([beginner.intervals, beginner.average], [2, 10.5]);
  assert.deepEqual([beginner.stackLuck.n, beginner.stackLuck.observed], [1, 1]);
});

test('비교 인원 100배마다 관측 비율의 표준편차는 10분의 1이며 무한대에서는 0이다', () => {
  const spread = n => comparisonSpread(20, n);
  close(spread(1_000), 1.264911064);
  close(spread(100_000), spread(1_000) / 10);
  close(spread(10_000_000), spread(100_000) / 10);
  close(spread(100_000_000), 0.004);
  close(comparisonSpread(80, 1_000), spread(1_000));
  assert.equal(spread(Infinity), 0);
});

test('원화는 일반 충전 기준으로 계정 합산 뒤 한 번만 반올림하고 전용권과 미확인 유형은 제외한다', () => {
  const cost = (game, types) => history(types.map(banner_type => pull('2026-01-01', '3', { banner_type })), game).stats;
  for (const [game, discounted, regular] of [['wuwa', '5', '6'], ['hsr', '2', '1']]) {
    const stats = cost(game, [...Array(10).fill(discounted), regular, '999']);
    assert.deepEqual([stats.pricedPulls, stats.excludedPulls, stats.currency, stats.won], [11, 1, 1440, 21208]);
  }
  const zzz = cost('zzz', [...Array(10).fill('1'), '5']);
  assert.deepEqual([zzz.pricedPulls, zzz.excludedPulls, zzz.currency, zzz.won], [10, 1, 1600, 23564]);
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
