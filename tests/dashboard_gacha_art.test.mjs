// 저장소 루트에서 node --test tests/dashboard_gacha_art.test.mjs
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = fileURLToPath(new URL('../src/api/dashboard/frontend/', import.meta.url));
const assets = join(root, 'src/assets/gacha');
const require = createRequire(join(root, 'package.json'));
const { build, normalizePath } = await import(pathToFileURL(require.resolve('vite')));
const entry = normalizePath(join(root, 'gacha-test-entry.js'));
const missing = '999999999999999999999999999';

// 제품 Vite 설정과 실제 glob으로 로컬 그림까지 메모리에서 빌드한다.
// 도감에만 있는 가상 품목 한 건을 추가해 그림이 없을 때의 이름 처리를 검증한다.
const { output } = await build({
  root, envFile: false, logLevel: 'error',
  plugins: [{
    name: 'gacha-test', enforce: 'pre',
    resolveId(id) { if (normalizePath(id) === entry) return entry; },
    load(id) {
      if (normalizePath(id) === entry) return `
        export * from './src/gachaArt';
        export * from './src/gachaHistory';
        import { createElement } from 'react';
        import { renderToStaticMarkup } from 'react-dom/server';
        import Dashboard from './src/GachaDashboard';
        export const render = accounts => renderToStaticMarkup(createElement(Dashboard, { accounts }));
      `;
      if (normalizePath(id).endsWith('/zzz-labels.json')) {
        return JSON.stringify({ ...JSON.parse(readFileSync(id, 'utf8')), [missing]: '그림 없는 품목' });
      }
    },
  }],
  build: { write: false, minify: false, rollupOptions: { input: entry, preserveEntrySignatures: 'strict' } },
});
// 스택 트레이스에는 번들 전체 대신 짧은 파일명을 남긴다.
const code = output.find(file => file.isEntry).code + '\n//# sourceURL=gacha-test-entry.js';
const { gameLogo, itemArt, withItemNames, buildHistory, filterHistory, render } = await import(
  'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
);
const account = (game, records) => ({ game, records, server: 'asia', uid_masked: '••••', collection_enabled: false });
const pull = (id, fields = {}) => ({
  time: new Date().toISOString(), banner_scheme: 'game', banner_type: '1',
  banner_id: null, item_id: id, name: null, rank: '3', ...fields,
});

test('세 게임의 모든 로고·품목·일러스트가 호스트 정적 경로에 원본과 같은 내용으로 들어간다', () => {
  const files = new Map(output.map(file => [file.fileName, file.source]));
  for (const game of ['wuwa', 'zzz', 'hsr']) {
    assert.ok(gameLogo(game));
    for (const name of readdirSync(join(assets, game)).filter(n => /\.(webp|png|jpg)$/.test(n))) {
      const [, kind, id] = name.match(/^\w+-(logo|item|hero)(?:-(\d+))?\./);
      const src = kind === 'logo' ? gameLogo(game) : itemArt(game, id, kind);
      // 같은 그림을 여러 ID가 공유할 때 Vite가 한 파일로 묶을 수 있다.
      assert.match(src, /^\/static\/dashboard\/dashboard-[\w-]+\.(webp|jpg|png)$/, name);
      const file = src.split('/').at(-1);
      assert.ok(files.has(file), name);
      assert.ok(readFileSync(join(assets, game, name)).equals(files.get(file)), name);
    }
  }
});

test('동일 번호도 게임별로 구별하며 문자열 ID를 숫자로 줄이거나 외부 경로로 해석하지 않는다', () => {
  assert.ok(itemArt('zzz', '1211'));
  assert.ok(itemArt('wuwa', '1211'));
  assert.notEqual(itemArt('zzz', '1211'), itemArt('wuwa', '1211'));
  for (const id of [null, '', 1211, '01211', '1211 ', missing, '../1211', 'https://invalid.example/1211', '__proto__']) {
    assert.equal(itemArt('zzz', id), undefined);
  }
  assert.equal(gameLogo('없는 게임'), undefined);
  assert.equal(itemArt('없는 게임', '1211'), undefined);
});

test('이미지가 있는 젠존제의 빈 이름만 보완하고 검색·원본·다른 계정을 구분한다', () => {
  const source = account('zzz', [pull('1211'), pull('1211', { name: '' }), pull(missing), pull(null)]);
  const other = account('zzz', [pull('1211', { name: '원문' })]);
  const names = a => a.records.map(r => r.name);
  const filled = withItemNames(source);
  assert.deepEqual(names(filled), ['리나', '리나', null, null]);
  assert.deepEqual(names(source), [null, '', null, null]);
  assert.deepEqual(names(withItemNames(other)), ['원문']);
  assert.deepEqual(names(withItemNames(account('wuwa', source.records))), names(source));
  const search = a => filterHistory(buildHistory(a).rows, { period: 'all', pool: '', rank: '', search: '리나' });
  assert.equal(search(filled).length, 2);
  assert.equal(search(other).length, 0);
});

test('배너는 최근 최고 등급을 대표로 삼고 미확정이면 최근 획득, 그림이 없으면 문양을 표시한다', t => {
  const requests = t.mock.method(globalThis, 'fetch', () => assert.fail('외부 요청'));
  const html = render([account('zzz', [
    pull('1011'), pull('1091', { rank: '4' }),
    pull('1211', { banner_scheme: 'rng.moe', rank: '4' }),
    pull('1011', { banner_scheme: 'rng.moe' }),
    pull(missing, { banner_type: '3', name: '미등록' }),
  ]), account('zzz', [pull('1011', { name: '다른 계정' })])]);
  const cards = [...html.matchAll(/<button class="pool-card [^>]+>.*?<\/button>/gs)].map(m => m[0]);
  assert.equal(cards.length, 3);
  assert.ok(cards.some(c => c.includes('미야비') && c.includes(itemArt('zzz', '1091', 'hero'))));
  assert.ok(cards.some(c => c.includes('최근 획득 · 리나') && c.includes(itemArt('zzz', '1211'))));
  assert.ok(cards.some(c => c.includes('미등록') && c.includes('<svg') && !c.includes('<img')));
  assert.ok(html.includes(gameLogo('zzz')));
  assert.ok(html.match(/<button class="stop .*?<\/button>/s)?.[0].includes(itemArt('zzz', '1091')));
  assert.ok(html.match(/<tbody>.*?<\/tbody>/s)?.[0].includes(itemArt('zzz', '1091')));
  assert.doesNotMatch(html, /다른 계정|그림 없는 품목/);
  assert.doesNotMatch(html, /src="(?!\/static\/dashboard\/)/);
  assert.doesNotMatch(render([account('zzz', [])]), /pool-card|portrait/);
  assert.equal(requests.mock.callCount(), 0);
});
