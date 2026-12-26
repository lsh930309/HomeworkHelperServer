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
        export { Dashboard, renderToStaticMarkup };
        export { default as App } from './src/App';
        import { TransferDialog } from './src/GachaTransfer';
        export { ZzzTransfer, TransferDialog, postTransfer } from './src/GachaTransfer';
        export { default as React } from 'react';
        export const render = (accounts, initialGame, initialAccount) =>
          renderToStaticMarkup(createElement(Dashboard, { accounts, initialAccount: { game: initialGame, ...initialAccount } }));
        export const dialog = (account, direction, initialSite) =>
          renderToStaticMarkup(createElement(TransferDialog, { account, direction, initialSite }));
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
const { gameLogo, itemArt, catalogArt, watchCatalog, withItemNames, buildHistory, filterHistory,
  render, dialog, postTransfer, React, App, Dashboard, renderToStaticMarkup,
  TransferDialog, ZzzTransfer } = await import(
  'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
);
const account = (game, records) => ({ game, records, server: 'asia', uid_masked: '••••', collection_enabled: false });
const pull = (id, fields = {}) => ({
  time: new Date().toISOString(), banner_scheme: 'game', banner_type: '1',
  banner_id: null, item_id: id, name: null, rank: '3', ...fields,
});
const cardsIn = html => [...html.matchAll(/<button [^>]*class="pool-card [^>]+>.*?<\/button>/gs)].map(m => m[0]);
const statsIn = html => html.match(/<section class="account-stats".*?<\/section>/s)[0];
const textIn = html => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
// 헤더의 대화상자 버튼을 영역별로 센다. 계정 영역(owner)에는 수집 대상 버튼, 기록 영역(record-actions)에는
// 가져오기·내보내기와 사이트 선택 버튼만 있다.
const dialogButtons = (html, area) => html.match(area === 'owner'
  ? /<div class="owner">.*?<div class="record-actions">/s : /<div class="record-actions">.*?<\/header>/s)[0]
  .match(/<button [^>]*aria-haspopup="dialog"[^>]*>.*?<\/button>/gs) ?? [];
const assertTargetButton = html => {
  const [target, ...rest] = dialogButtons(html, 'owner');
  assert.equal(rest.length, 0);
  assert.match(target, /class="transfer-target"/);
  assert.match(textIn(target), /수집 대상/);
};

test('게임 탭은 표시 이름순이고 첫 계정과 선택한 계정은 표시 순서에 영향받지 않는다', () => {
  const tabs = html => {
    const group = html.match(/<div class="games"[^>]*>(.*?)<\/div>/s)[1];
    return [...group.matchAll(/<button [^>]*aria-pressed="(true|false)" aria-label="([^"]+)"/g)]
      .map(([, pressed, name]) => [name, pressed === 'true']);
  };
  const accounts = [account('gfl2', [pull('1080')]), account('zzz', [pull('1191')])];
  assert.deepEqual(tabs(render(accounts)), [
    ['명조', false], ['소녀전선2', false], ['젠레스 존 제로', true],
  ]);
  assert.deepEqual(tabs(render([...accounts, account('hsr', [])], 'gfl2')), [
    ['명조', false], ['붕괴: 스타레일', false], ['소녀전선2', true], ['젠레스 존 제로', false],
  ]);
});

test('명조 계정과 새로고침 뒤에 두 대화상자 버튼을 표시하고 고정 주소는 각 창에서만 연다', t => {
  const requests = t.mock.method(globalThis, 'fetch', () => assert.fail('외부 요청'));
  const source = { ...account('wuwa', [pull('1404')]), uid_masked: '••••1234' };
  const html = render([source]);
  const header = html.match(/<header\b.*?<\/header>/s)[0];
  assert.match(header, /계정.*<select.*••••1234.*새로고침<\/button>.*aria-haspopup="dialog"/s);
  assert.doesNotMatch(html, /<dialog|wuwatracker\.com/);
  const buttons = dialogButtons(header, 'record-actions');
  assert.equal(buttons.length, 2);
  assertTargetButton(header);
  const settings = 'https://wuwatracker.com/ko/settings?category=data';
  for (const [button, direction, action, urls] of [
    [buttons[0], 'export', /복원/, ['https://wuwatracker.com/ko/import', settings]],
    [buttons[1], 'import', /가져오기/, [settings]],
  ]) {
    for (const attr of ['aria-label', 'title']) {
      const label = button.match(new RegExp(' ' + attr + '="([^"]*)"'))?.[1];
      assert.match(label, /WuWa Tracker/);
      assert.match(label, action);
    }
    assert.match(button, /<svg [^>]*aria-hidden="true"/);
    assert.equal(textIn(button), '');
    const view = dialog(source, direction);
    assert.match(view, /<dialog\b/);
    assert.match(view, /<input [^>]*type="file"/);
    assert.match(view, /••••1234/);
    const links = view.match(/<a [^>]*>/g);
    assert.equal(links?.length, urls.length);
    const hrefs = [];
    for (const link of links) {
      const attr = name => link.match(new RegExp(' ' + name + '="([^"]*)"', 'i'))?.[1];
      hrefs.push(attr('href'));
      assert.equal(attr('target'), '_blank');
      assert.match(attr('aria-label'), /새 탭/);
      assert.deepEqual(attr('rel').split(/\s+/).sort(), ['noopener', 'noreferrer']);
      assert.equal(attr('referrerpolicy'), 'no-referrer');
      assert.doesNotMatch(link, /1234|1404|asia|\sping=/);
    }
    assert.deepEqual(hrefs.sort(), urls.sort());
  }
  assert.doesNotMatch(html, /(?:src|action)="(?:https?:)?\/\//);
  assert.equal(requests.mock.callCount(), 0);
});

test('명조 계정에 기록이 없어도 버튼을 제공하고 다른 게임과 빈 계정 화면에는 숨긴다', () => {
  const accounts = [account('wuwa', []), account('zzz', [pull('1191')]), account('hsr', [])];
  for (const html of [render([]), render(accounts, 'zzz'), render(accounts, 'hsr')]) {
    assert.match(html, /새로고침/);
    assert.doesNotMatch(html, /wuwatracker\.com|WuWa Tracker/);
  }
  assert.doesNotMatch(render(accounts, 'hsr'), /aria-haspopup="dialog"/);
  const wuwa = render(accounts, 'wuwa');
  assert.equal(wuwa.match(/aria-haspopup="dialog"/g)?.length, 3);
  assert.equal(dialogButtons(wuwa, 'record-actions').length, 2);
  assertTargetButton(wuwa);
});

test('젠존제는 두 방향 모두 rng.moe를 기본으로 열고 명조에는 사이트 선택이 없다', t => {
  const requests = t.mock.method(globalThis, 'fetch', () => assert.fail('외부 요청'));
  const zzz = account('zzz', [pull('1191')]);
  const accounts = [account('wuwa', []), zzz];
  const header = render(accounts, 'zzz').match(/<header\b.*?<\/header>/s)[0];
  assert.equal(header.match(/aria-haspopup="dialog"/g)?.length, 4);
  const actions = dialogButtons(header, 'record-actions');
  assert.equal(actions.length, 3);
  assert.match(actions.join(''), /transfer-target.*rng\.moe.*transfer-open.*transfer-open/s);
  assertTargetButton(header);
  assert.doesNotMatch(header, /stardb\.gg|zzz\.rng\.moe|<dialog/);
  for (const direction of ['import', 'export']) {
    const initial = dialog(zzz, direction);
    assert.match(initial, /<button[^>]*aria-pressed="true"[^>]*>rng\.moe/);
    assert.match(initial, /href="https:\/\/zzz\.rng\.moe\/en\/settings"/);
    const html = dialog(zzz, direction, 'stardb');
    assert.match(html, /<dialog\b/);
    assert.match(html, /<button[^>]*aria-pressed="true"[^>]*>StarDB/);
    assert.match(html, /<button[^>]*aria-pressed="false"[^>]*>rng\.moe/);
    assert.match(html, /href="https:\/\/stardb\.gg\/ko\/account"/);
    if (direction === 'export') {
      assert.match(html, /href="https:\/\/stardb\.gg\/ko\/zzz\/rngmoe-import"/);
      assert.match(html, /공개/);
    }
    assert.doesNotMatch(dialog(accounts[0], direction), /StarDB|rng\.moe/);
  }
  assert.equal(requests.mock.callCount(), 0);
});

test('소녀전선2는 계정 유무와 관계없이 수집 대상과 새로고침만 두고 가져오기·내보내기 진입점이 없다', t => {
  t.mock.method(globalThis, 'fetch', () => assert.fail('첫 화면은 외부 요청을 하지 않는다'));
  const another = account('wuwa', [pull('1404')]);
  const source = { ...account('gfl2', [pull('1066', { banner_type: '3', rank: '5' })]),
    server: 'haoplay-kr', uid_masked: '••••3456' };
  const empty = [render([]), render([another], 'gfl2')];
  for (const html of empty) {
    assert.match(textIn(html), /아직 소녀전선2 기록이 없습니다/);
    assert.match(textIn(html), /등록된 계정 없음/);
    assert.match(textIn(html), /수집 대상 등록/);
    assertTargetButton(html);
  }
  const registered = render([another, source], 'gfl2');
  assert.match(textIn(registered), /haoplay-kr · ••••3456/);
  assert.match(textIn(registered), /자동 수집 꺼짐/);
  assert.doesNotMatch(registered, /등록된 계정 없음/);
  assertTargetButton(registered);
  const enabled = { ...source, collection_enabled: true };
  // 수집을 허용했어도 호스트 CA 신뢰 전에는 '자동 수집 켜기' 버튼, 신뢰 뒤에는 켜짐 상태를 표시한다.
  const untrusted = render([enabled], 'gfl2');
  assert.match(textIn(untrusted), /자동 수집 켜기/);
  const trusted = render([{ ...enabled, capture_trusted: true }], 'gfl2');
  assert.match(textIn(trusted), /자동 수집 켜짐/);
  const waiting = render([{ ...enabled, records: [] }], 'gfl2');
  assert.match(textIn(waiting), /수집 대상으로 등록되어 있습니다/);
  for (const html of [...empty, registered, untrusted, trusted, waiting]) {
    assert.match(textIn(html), /새로고침/);
    assert.equal(dialogButtons(html, 'record-actions').length, 0);
    assert.doesNotMatch(html, /transfer-open|<dialog|type="file"|JSON 선택|exilium|가져오|내보내|복원/i);
  }
});

test('소녀전선2의 발주 구분과 도감은 다른 게임의 재화나 확률을 표시하지 않는다', () => {
  const source = {
    ...account('gfl2', [
      pull('1066', { banner_type: '3', rank: '5', banner_id: '142001' }),
      pull('10002', { banner_type: '4', rank: '5', banner_id: '24001' }),
      pull('1066', { banner_type: '1', rank: '5' }),
    ]),
    catalog: {
      1066: { name: '보이마스티나', kind: 'character', rank: '5', hero: true },
      10002: { name: '극비 문서', kind: 'weapon', rank: '5', hero: false },
    },
  };
  const named = withItemNames(source);
  assert.deepEqual(named.records.map(r => r.name), ['보이마스티나', '극비 문서', '보이마스티나']);
  const html = render([source]);
  assert.match(html, /지정 발주/);
  assert.match(html, /군비 강화/);
  assert.match(html, /일반 발주/);
  assert.match(html, /gacha-art\/gfl2\/1066\//);
  assert.doesNotMatch(html, /폴리크롬|성옥|별의 소리|뭇별의 워프|일반 채널|50\/50|75\/25|₩/);
});

test('가져오기 후 갱신한 목록에서 선택한 서버와 마스킹 계정 번호를 모두 유지한다', () => {
  const first = { ...account('wuwa', [pull('1404')]), collection_enabled: true, uid_masked: '••••1234' };
  const chosen = { ...first, collection_enabled: false, uid_masked: '••••1234 (2)' };
  const other = { ...chosen, server: 'eu' };
  const html = render([first, other, chosen], 'wuwa', { server: chosen.server, uid_masked: chosen.uid_masked });
  assert.match(html, /<option [^>]*selected[^>]*>asia · ••••1234 \(2\)<\/option>/);
  assert.match(render([first, other], 'wuwa', chosen), /<option [^>]*selected[^>]*>asia · ••••1234<\/option>/);
});

test('파일 원문을 로컬 경로에만 보내고 반영 요청에만 사용자가 본 집계를 포함한다', async t => {
  const source = { ...account('wuwa', [pull('1404')]), uid_masked: '••••1234' };
  const backup = '{"marker":9007199254740993, "pulls": []}';
  const summary = { total: 1, new: 1, duplicates: 0, held: 0, reasons: [] };
  const { signal } = new AbortController();
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, options });
    return { ok: true, json: async () => summary };
  });
  for (const action of ['preview', 'import', 'export']) {
    const expected = action === 'import' ? summary : undefined;
    await postTransfer(action, source, backup, true, signal, expected);
    assert.equal(calls.length, 1);
    const { url, options } = calls.pop();
    assert.equal(url, '/api/gacha-history/wuwatracker/' + action);
    assert.equal(options.method, 'POST');
    assert.equal(options.redirect, 'error');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.signal, signal);
    assert.deepEqual(JSON.parse(options.body), {
      backup, server: source.server, uid_masked: source.uid_masked, confirm_server: true,
      ...(expected && { expected }),
    });
  }
});

function transferControls(t, direction, game = 'wuwa') {
  // 실제 대화상자의 입력·확인 핸들러에 파일과 응답을 전달한다. DOM과 효과는 실행하지 않는다.
  const refs = [], state = [];
  let index;
  t.mock.method(React, 'useEffect', () => {});
  t.mock.method(React, 'useRef', initial => refs[index++] ??= { current: initial });
  t.mock.method(React, 'useState', initial => {
    const slot = index++;
    if (!(slot in state)) state[slot] = initial;
    return [state[slot], next => { state[slot] = next; }];
  });
  globalThis.window = { setTimeout() {}, clearTimeout() {} };
  t.after(() => { delete globalThis.window; });
  function controls() {
    index = 0;
    const tree = TransferDialog({ account: account(game, []), direction });
    const elements = [];
    function inspect(node) {
      if (!React.isValidElement(node)) return;
      elements.push(node);
      React.Children.forEach(node.props.children, inspect);
    }
    inspect(tree);
    return {
      site: name => elements.find(el => el.type === 'button' && el.props.children === name).props,
      links: elements.filter(el => el.type === 'a').map(el => el.props),
      text: elements.flatMap(el => React.Children.toArray(el.props.children).filter(c => typeof c === 'string')).join(' '),
      input: elements.find(el => el.type === 'input')?.props,
      action: elements.find(el => el.type === 'button' && el.props.className === 'primary')?.props,
    };
  }
  const calls = [];
  t.mock.method(globalThis, 'fetch', (url, opts) => new Promise(resolve => calls.push({
    url, body: JSON.parse(opts.body), signal: opts.signal, reply: body => resolve({ ok: true, json: () => body }),
  })));
  const tick = () => new Promise(resolve => setImmediate(resolve));
  async function choose(text) {
    const target = { files: [new Blob([text])], value: '선택한 파일' };
    controls().input.onChange({ target });
    await tick();
    assert.equal(target.value, '');
  }
  return { controls, calls, tick, choose };
}

function syncControls(t, owner, onSynced = () => assert.fail('예상하지 않은 재조회')) {
  const refs = [], state = [], requests = [];
  let index, unmount;
  t.mock.method(React, 'useEffect', fn => { unmount = fn() ?? unmount; });
  t.mock.method(React, 'useLayoutEffect', () => {});
  t.mock.method(React, 'useRef', initial => refs[index++] ??= { current: initial });
  t.mock.method(React, 'useState', initial => {
    const slot = index++;
    if (!(slot in state)) state[slot] = initial;
    return [state[slot], next => { state[slot] = next; }];
  });
  t.mock.method(globalThis, 'fetch', (url, options) => new Promise(resolve => requests.push({
    url, body: JSON.parse(options.body), options,
    reply: (body, status = 200) => resolve({ ok: status === 200, status, json: () => body }),
  })));
  function view() {
    index = 0;
    const tree = ZzzTransfer({ account: owner, onSynced });
    const buttons = [], text = [];
    let file;
    function inspect(node) {
      if (!React.isValidElement(node)) {
        if (typeof node === 'string' || typeof node === 'number') text.push(node);
        return;
      }
      if (node.type === TransferDialog) {
        file = node.props;
        return;
      }
      if (typeof node.type === 'function') return inspect(node.type(node.props));
      assert.notEqual(node.type, 'input');
      if (node.type === 'button') buttons.push(node.props);
      React.Children.forEach(node.props.children, inspect);
    }
    inspect(tree);
    return { buttons, text: text.join(' '), file };
  }
  function click(label) {
    const button = view().buttons.find(b => b.children === label);
    assert.ok(button && !button.disabled, label);
    return button.onClick();
  }
  return { view, requests, click, unmount: () => unmount(), tick: () => new Promise(resolve => setImmediate(resolve)) };
}

const zzzId = { server: 'prod_gf_jp', uid_masked: '••••6789 (2)' };
const zzzOwner = { ...account('zzz', [pull('1191')]), ...zzzId };
const zzzReceipt = { ...zzzId, changed: 1, matched: 1, held: 0 };

test('첫 ↑↓는 각각 rng.moe로 한 번만 보내고 ↓는 목록 갱신이 끝난 후에만 저장 결과를 표시한다', async t => {
  const loaded = [];
  const { view, requests, click, tick } = syncControls(t, zzzOwner,
    (receipt, signal) => new Promise(resolve => loaded.push({ receipt, signal, resolve })));
  const [target, up, down] = view().buttons;
  assert.match(target['aria-label'], /rng\.moe/);
  assert.match(up['aria-label'], /rng\.moe/);
  assert.match(down['aria-label'], /rng\.moe/);
  const sending = up.onClick();
  up.onClick();
  down.onClick();
  assert.equal(requests.length, 1);
  assert.ok(view().buttons.every(b => b.disabled));
  assert.equal(view().file, undefined);
  const [{ url, body, options, reply }] = requests;
  assert.equal(url, '/api/gacha-history/zzz/sync');
  assert.deepEqual(body, { ...zzzId, direction: 'export', site: 'rngmoe' });
  assert.equal(options.method, 'POST');
  assert.equal(options.redirect, 'error');
  assert.equal(options.cache, 'no-store');
  reply(zzzReceipt);
  await sending;
  assert.equal(loaded.length, 0);
  assert.match(view().text, /전용 Firefox.*rng\.moe.*반영/);
  click('닫기');
  const receiving = view().buttons[2].onClick();
  assert.deepEqual(requests[1].body, { ...zzzId, direction: 'import', site: 'rngmoe' });
  requests[1].reply(zzzReceipt);
  await tick();
  assert.equal(loaded.length, 1);
  assert.deepEqual(loaded[0].receipt, zzzReceipt);
  assert.doesNotMatch(view().text, /저장했어요/);
  assert.ok(view().buttons.every(b => b.disabled));
  loaded[0].resolve();
  await receiving;
  assert.match(view().text, /호스트에 저장했어요/);
  assert.equal(requests.length, 2);
});

test('StarDB는 계정과 서버를 확인해 선택한 뒤에만 보내고 보류 건수를 구분한다', async t => {
  const { view, click, requests } = syncControls(t, zzzOwner);
  view().buttons[0].onClick();
  click('StarDB');
  assert.ok(view().text.includes(zzzId.uid_masked));
  assert.ok(view().text.includes(zzzId.server));
  assert.match(view().text, /공개/);
  click('취소');
  assert.match(view().buttons[0]['aria-label'], /rng\.moe/);
  view().buttons[0].onClick();
  click('StarDB');
  click('이 사이트 사용');
  assert.equal(requests.length, 0);
  assert.match(view().buttons[0]['aria-label'], /StarDB/);
  const sending = view().buttons[1].onClick();
  assert.deepEqual(requests[0].body, { ...zzzId, direction: 'export', site: 'stardb', confirm_server: true });
  requests[0].reply({ ...zzzReceipt, held: 3 });
  await sending;
  assert.match(view().text, /보류\s*3\s*건/);
  assert.match(view().text, /StarDB 반영/);
  assert.equal(requests.length, 1);
});

test('rng.moe 연결이 없으면 연결 창만 열고 StarDB 전환이나 자동 재시도를 하지 않는다', async t => {
  const { view, requests, click } = syncControls(t, zzzOwner);
  const pending = view().buttons[2].onClick();
  requests[0].reply({ detail: '전용 Firefox 연결을 확인하세요.' }, 503);
  await pending;
  assert.match(view().text, /Firefox 연결/);
  const connecting = click('Firefox 연결');
  assert.equal(requests[1].url, '/api/gacha-history/zzz/connect');
  assert.deepEqual(requests[1].body, { site: 'rngmoe' });
  requests[1].reply({ connected: true });
  await connecting;
  assert.doesNotMatch(view().text, /저장했어요|반영됐어요/);
  assert.equal(requests.length, 2);
});

test('젠존제는 다른 계정의 응답과 불완전한 결과를 거절하고 떠난 뒤 도착한 응답은 표시하지 않는다', async t => {
  const loaded = [];
  const { view, requests, click, unmount } = syncControls(t, zzzOwner, receipt => loaded.push(receipt));
  for (const reply of [{ ...zzzReceipt, uid_masked: '••••6789' }, { ...zzzReceipt, held: -1 }]) {
    const pending = view().buttons[2].onClick();
    requests.at(-1).reply(reply);
    await pending;
    assert.match(view().text, /확인/);
    assert.doesNotMatch(view().text, /저장했어요/);
    click('닫기');
  }
  const pending = view().buttons[2].onClick();
  unmount();
  requests.at(-1).reply(zzzReceipt);
  await pending;
  assert.doesNotMatch(view().text, /저장했어요/);
  assert.equal(requests.length, 3);
  assert.deepEqual(loaded, []);
});

test('사이트 설정에서 파일 작업을 선택하면 해당 대화상자만 열고 자동 전송 대상은 유지한다', t => {
  const { view, click, requests } = syncControls(t, zzzOwner);
  for (const [button, direction] of [['↑ 파일 만들기', 'export'], ['↓ 파일 가져오기', 'import']]) {
    view().buttons[0].onClick();
    click('StarDB');
    click(button);
    const { file } = view();
    assert.equal(file.account, zzzOwner);
    assert.equal(file.direction, direction);
    assert.equal(file.initialSite, 'stardb');
    file.onDismiss();
    assert.match(view().buttons[0]['aria-label'], /rng\.moe/);
  }
  assert.equal(requests.length, 0);
});

test('젠존제 재조회에서 계정이 사라지거나 기록이 부족하면 기존 목록과 선택을 유지한다', async t => {
  // App의 가챠 탭과 대시보드를 이어서 호출해 화면 목록이 교체되는 시점까지 검사한다.
  const state = [];
  let index = 0, load, stop;
  t.mock.method(React, 'useState', initial => {
    const slot = index++;
    if (!(slot in state)) state[slot] = initial;
    return [state[slot], next => { state[slot] = next; }];
  });
  t.mock.method(React, 'useEffect', fn => { load = fn; });
  globalThis.window = { setTimeout() {}, clearTimeout() {} };
  t.after(() => { stop?.(); delete globalThis.window; });
  const other = { ...zzzOwner, uid_masked: '••••6789' };
  let updated = [zzzOwner];
  t.mock.method(globalThis, 'fetch', async url => {
    assert.equal(url, '/api/dashboard/gacha-history');
    return Response.json({ accounts: updated });
  });
  function panel() {
    index = 0;
    const [, history] = React.Children.toArray(App().props.children);
    return history.type(history.props);
  }
  function transfer(accounts) {
    const dashboard = panel();
    const tree = dashboard.type({ ...dashboard.props, accounts: accounts ?? dashboard.props.accounts });
    let found;
    function visit(node) {
      if (!React.isValidElement(node)) return;
      if (node.type === ZzzTransfer) found = node;
      else React.Children.forEach(node.props.children, visit);
    }
    visit(tree);
    return found;
  }
  const [nav] = React.Children.toArray(App().props.children);
  React.Children.toArray(nav.props.children).find(b => b.props.children === '가챠 기록').props.onClick();
  panel();
  stop = load();
  await new Promise(resolve => setImmediate(resolve));
  const current = transfer();
  assert.notEqual(current.key, transfer([other]).key);
  assert.notEqual(current.key, transfer([{ ...zzzOwner, server: 'prod_gf_us' }]).key);
  const { signal } = new AbortController();
  const records = [...zzzOwner.records, pull('1401')];
  for (updated of [[], [{ ...other, records }], [{ ...zzzOwner, game: 'gfl2', records }], [zzzOwner]]) {
    await assert.rejects(current.props.onSynced(zzzReceipt, signal), /다시 확인/);
    assert.deepEqual(panel().props.accounts, [zzzOwner]);
    assert.equal(transfer().key, current.key);
  }
  updated = [other, { ...zzzOwner, records }];
  await current.props.onSynced(zzzReceipt, signal);
  assert.deepEqual(panel().props.accounts, updated);
  assert.deepEqual(transfer().props.account, updated[1]);
});

test('늦은 파일 응답을 무시하고 새로 선택한 원본과 확인한 미리보기만 저장한다', async t => {
  const { controls, calls, tick, choose } = transferControls(t, 'import');
  const source = '{"marker":9007199254740993, "pulls": []}';
  await choose('{"previous":true}');
  await choose(source);
  assert.equal(calls[0].signal.aborted, true);
  assert.equal(calls[1].body.confirm_server, false);
  calls[1].reply({ held: 1, reasons: ['server_unconfirmed'] });
  await tick();
  controls().action.onClick();
  const summary = { total: 1, new: 1, duplicates: 0, held: 0, reasons: [] };
  calls[2].reply(summary);
  calls[0].reply({ ...summary, new: 0, duplicates: 1 });
  await tick();
  assert.equal(controls().action.disabled, false);
  controls().action.onClick();
  assert.deepEqual(calls.map(call => call.url.split('/').at(-1)), ['preview', 'preview', 'preview', 'import']);
  assert.deepEqual(calls[3].body, { ...calls[1].body, backup: source, confirm_server: true, expected: summary });
  calls[3].reply({ inserted: 1 });
  await tick();
  assert.equal(controls().input, undefined);
});

function captureDownload(t) {
  const clicks = [];
  let blob;
  t.mock.method(URL, 'createObjectURL', file => { blob = file; return 'blob:local'; });
  globalThis.document = { createElement: () => ({ click() { clicks.push([this.href, this.download]); } }) };
  t.after(() => { delete globalThis.document; });
  return { clicks, text: () => blob.text() };
}

test('복원 사본이 있을 때만 명시적 다운로드로 원문을 보존한다', async t => {
  const { controls, calls, tick, choose } = transferControls(t, 'export');
  const { clicks, text } = captureDownload(t);
  const backup = '{"marker":9007199254740993, "pulls": [{"name":"합성"}]}';
  const summary = { total: 1, ready: 1, matched: 0, held: 0, reasons: [] };
  await choose('{"pulls":[]}');
  assert.equal(controls().action.disabled, true);
  assert.equal(calls[0].url, '/api/gacha-history/wuwatracker/export');
  calls[0].reply({ summary, backup });
  await tick();
  assert.equal(controls().action.disabled, false);
  assert.equal(clicks.length, 0);
  controls().action.onClick();
  assert.deepEqual(clicks, [['blob:local', 'restored-wuwatracker-pulls.json']]);
  assert.equal(await text(), backup);
  await choose(backup);
  calls[1].reply({ summary: { ...summary, ready: 0, matched: 1 }, backup: null });
  await tick();
  assert.equal(controls().action.disabled, true);
  controls().action.onClick();
  assert.equal(clicks.length, 1);
});

test('젠존제는 StarDB 보류분을 제외한 제출 파일과 rng.moe 전체 복원본을 구분한다', async t => {
  const { controls, calls, tick, choose } = transferControls(t, 'export', 'zzz');
  const { clicks, text } = captureDownload(t);
  const summary = { total: 2, matched: 0, ready: 1, held: 1, reasons: ['unknown_item'] };
  controls().site('StarDB').onClick();
  await choose('{"nap":[]}');
  assert.equal(calls[0].url, '/api/gacha-history/zzz/export');
  assert.equal(calls[0].body.site, 'stardb');
  calls[0].reply({ summary, backup: '{"submission":1}' });
  await tick();
  assert.match(controls().text, /보류분을 제외/);
  assert.equal(controls().action.disabled, false);
  controls().action.onClick();
  assert.equal(await text(), '{"submission":1}');
  controls().site('rng.moe').onClick();
  assert.equal(controls().action.disabled, true);
  assert.match(controls().text, /모든 프로필과 설정이 교체/);
  const [link] = controls().links;
  assert.equal(link.href, 'https://zzz.rng.moe/en/settings');
  assert.equal(link.referrerPolicy, 'no-referrer');
  await choose('{"data":{}}');
  assert.equal(calls[1].body.site, 'rngmoe');
  calls[1].reply({ summary: { ...summary, held: 0, matched: 1, reasons: [], renumbered: 1 }, backup: '{"all":1}' });
  await tick();
  assert.match(controls().text, /순번/);
  assert.equal(clicks.length, 1);
  controls().action.onClick();
  assert.equal(await text(), '{"all":1}');
  assert.deepEqual(clicks.map(([, name]) => name), ['stardb-zzz-rng.json', 'restored-zzz-rngmoe.json']);
});

test('사이트 변경 시 이전 서버 확인과 늦은 응답을 폐기하고 저장 중에는 전환하지 않는다', async t => {
  const { controls, calls, tick, choose } = transferControls(t, 'import', 'zzz');
  controls().site('StarDB').onClick();
  await choose('{"previous":true}');
  calls[0].reply({ held: 1, reasons: ['server_unconfirmed'] });
  await tick();
  controls().action.onClick();
  assert.equal(calls[1].body.confirm_server, true);
  controls().site('rng.moe').onClick();
  assert.ok(calls[1].signal.aborted);
  assert.equal(controls().action.disabled, true);
  const source = '{"current":true}';
  await choose(source);
  const summary = { total: 2, duplicates: 1, time_shifted: 1, new: 1, held: 0, reasons: [] };
  calls[2].reply(summary);
  calls[1].reply({ ...summary, new: 0, time_shifted: 0 });
  await tick();
  assert.match(controls().text, /8시간/);
  controls().action.onClick();
  assert.equal(controls().site('StarDB').disabled, true);
  assert.equal(calls[3].url, '/api/gacha-history/zzz/import');
  assert.deepEqual(calls[3].body, { site: 'rngmoe', server: 'asia', uid_masked: '••••',
    backup: source, confirm_server: false, expected: summary });
  calls[3].reply({ inserted: 1 });
  await tick();
  assert.equal(controls().input, undefined);
});

test('네 게임의 모든 로고·품목·일러스트가 호스트 정적 경로에 원본과 같은 내용으로 들어간다', () => {
  const files = new Map(output.map(file => [file.fileName, file.source]));
  for (const game of ['wuwa', 'zzz', 'hsr', 'gfl2']) {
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

test('게임 로고는 같은 크기의 투명 정사각형이라 화면에서 게임별 예외 없이 표시한다', () => {
  for (const game of ['wuwa', 'zzz', 'hsr', 'gfl2']) {
    const png = readFileSync(join(assets, game, game + '-logo.png'));
    // IHDR의 너비·높이와 색상 형식(6 = RGBA)
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20), png[25]], [256, 256, 6], game);
  }
  const css = readFileSync(join(root, 'src/gacha.css'), 'utf8');
  assert.doesNotMatch(css, /\.game-logo\.\w/);
});

test('카드·획득 항목·획득 내역은 게임과 카드 순서에 관계없이 배너 분류의 색을 쓴다', () => {
  const css = readFileSync(join(root, 'src/gacha.css'), 'utf8');
  const light = group => {
    const rules = [...css.matchAll(/^\.gacha ([^{]*)\{ --light: (#\w{6}); --base/gm)]
      .filter(([, selector]) => selector.split(/[\s,()]+/).includes('.group-' + group));
    assert.equal(rules.length, 1, group);
    return rules[0][2];
  };
  assert.deepEqual(['character', 'weapon', 'standard', 'bangboo', 'beginner', 'ticket', 'other'].map(light),
    ['#afd7ff', '#a0e4e6', '#e8d7b8', '#c9d2de', '#c9d2de', '#c9d2de', '#c9d2de']);

  const groupsIn = (html, name) => [...html.matchAll(new RegExp('class="' + name + ' group-(\\w+)', 'g'))].map(m => m[1]);
  for (const [game, rank, types] of [
    ['wuwa', '5', { 1: 'character', 2: 'weapon', 12: 'character', 3: 'standard', 4: 'standard', 5: 'beginner', 7: 'ticket' }],
    ['zzz', '4', { 3: 'weapon', 1: 'standard', 5: 'bangboo' }],
  ]) {
    for (const [type, group] of Object.entries(types)) {
      const html = render([account(game, [pull('1', { banner_type: type, rank })])]);
      for (const name of ['pool-card', 'stop', 'banner']) assert.deepEqual(groupsIn(html, name), [group], game + type + name);
    }
    const all = render([account(game, Object.keys(types).map(type => pull('1', { banner_type: type, rank })))]);
    assert.deepEqual(groupsIn(all, 'pool-card').sort(), Object.values(types).sort());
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

test('등록 그림 주소는 지원 게임과 원본 품목 번호로만 만들며 소녀전선2 도감도 구분한다', () => {
  assert.equal(catalogArt('wuwa', '1211'), '/api/dashboard/gacha-art/wuwa/1211/icon');
  assert.equal(catalogArt('zzz', '1211'), '/api/dashboard/gacha-art/zzz/1211/icon');
  assert.equal(catalogArt('gfl2', '1066', 'hero'), '/api/dashboard/gacha-art/gfl2/1066/hero');
  assert.equal(catalogArt('gfl2', '10002'), '/api/dashboard/gacha-art/gfl2/10002/icon');
  assert.equal(catalogArt('hsr', '1211'), undefined);
  assert.equal(catalogArt('zzz', '1211', '../hero'), undefined);
  for (const id of [null, '', 1211, '01211', '1211 ', missing, '../1211', 'https://invalid.example/1211', '__proto__']) {
    assert.equal(catalogArt('wuwa', id), undefined);
  }
});

test('로컬 이름과 그림을 우선 표시해도 원문 검색·획득 순서·배너 판정·통계와 원본을 보존한다', t => {
  const requests = t.mock.method(globalThis, 'fetch', () => assert.fail('외부 요청'));
  for (const [game, banner_type, rank, id, original, name, kind, hero] of [
    ['wuwa', '1', '5', '1404', 'Jiyan', '등록 기염', 'character', true],
    ['wuwa', '2', '5', '21020015', 'Emerald of Genesis', '등록 회류', 'weapon', false],
    ['zzz', '2', '4', '1191', 'Ellen', '등록 엘렌', 'character', true],
    ['zzz', '3', '4', '14119', 'Deep Sea Visitor', '등록 심해 방문객', 'weapon', false],
  ]) {
    const base = account(game, [
      pull(id, { banner_type, rank, name: original }),
      pull('999', { banner_type, rank: '3', time: '2020-01-01T00:00:00Z' }),
    ]);
    const source = { ...base, catalog: { [id]: { name, kind, rank, hero } } };
    const snapshot = structuredClone(source);
    const { rows } = buildHistory(withItemNames(source));
    assert.equal(rows[0].name, name);
    for (const search of [original.toLowerCase(), name, id]) {
      assert.deepEqual(filterHistory(rows, { pool: '', period: 'all', rank: '', search }), [rows[0]]);
    }
    const outcomes = r => [r.item_id, r.pool, r.rank, r.copy, r.pity];
    assert.deepEqual(rows.map(outcomes), buildHistory(base).rows.map(outcomes));
    const html = render([source, base]);
    assert.equal(statsIn(html), statsIn(render([base])));
    const prefix = '/api/dashboard/gacha-art/' + game + '/' + id + '/';
    const [card] = cardsIn(html);
    assert.ok(card.includes(name) && card.includes(prefix + (hero ? 'hero' : 'icon')));
    if (hero) {
      const iconOnly = { ...source, catalog: { [id]: { ...source.catalog[id], hero: false } } };
      const fallback = render([iconOnly]);
      assert.ok(cardsIn(fallback)[0].includes(itemArt(game, id, 'hero')));
      assert.ok(fallback.includes(prefix + 'icon') && !fallback.includes(prefix + 'hero'));
    }
    for (const area of [html.match(/<button class="stop .*?<\/button>/s)[0], html.match(/<tbody>.*?<\/tbody>/s)[0]]) {
      assert.ok(area.includes(name) && area.includes(prefix + 'icon'));
    }
    const other = render([base, source]);
    assert.ok(!other.includes(name) && !other.includes(prefix) && other.includes(itemArt(game, id)));
    assert.deepEqual(source, snapshot);
  }
  assert.equal(requests.mock.callCount(), 0);
});

test('새 품목 도감이 등급이나 픽업 여부를 추정하지 않으며 등급이 충돌하면 연결하지 않는다', () => {
  const entry = { name: '새 공명자', kind: 'character', rank: '5', hero: false };
  const source = (rank, id = '9998') => ({
    ...account('wuwa', [pull(id, { name: '원문', rank })]), catalog: { '9998': entry },
  });
  const named = source('5');
  const [hit] = buildHistory(withItemNames(named)).rows;
  assert.equal(hit.pity.result, 'unknown');
  assert.match(cardsIn(render([named]))[0], /gacha-art\/wuwa\/9998\/icon/);
  const unknown = source(null);
  const [row] = buildHistory(withItemNames(unknown)).rows;
  assert.deepEqual([row.name, row.rank, row.top, row.pity], [entry.name, null, false, null]);
  assert.equal(cardsIn(render([unknown])).length, 0);
  for (const other of [source('4'), source('5', '09998'), source('5', '9999')]) {
    const html = render([other]);
    assert.match(html, /원문/);
    assert.doesNotMatch(html, /새 공명자|gacha-art/);
  }
});

test('소녀전선2만 원본의 빈 등급을 도감 등급으로 채워 표시·최고 등급·통계에 쓰고 원본과 미등록 품목은 그대로 둔다', () => {
  const entry = { name: '보이마스티나', kind: 'character', rank: '5', hero: false };
  const source = account('gfl2', [
    pull('1066', { banner_type: '3', rank: null }),
    pull('1080', { banner_type: '3', rank: null }),
    pull('1066', { banner_type: '3', rank: null }),
  ]);
  source.catalog = { 1066: entry };
  const snapshot = structuredClone(source);
  const { rows, banners, ranks, milestones } = buildHistory(withItemNames(source));
  assert.deepEqual(rows.map(r => [r.item_id, r.rank, r.rankLabel, r.top]), [
    ['1066', '5', '5성', true], ['1080', null, '미상', false], ['1066', '5', '5성', true],
  ]);
  assert.deepEqual(ranks, ['5성', '미상']);
  assert.deepEqual(milestones.map(m => m.row.index), [0, 2]);
  assert.equal(banners[0].latest, rows[0]);
  // 같은 시각의 두 획득은 순서 근거가 없어 공통 판정대로 스택을 단정하지 않는다.
  assert.equal(banners[0].reason, '동시각 획득 순서 미확인');
  assert.deepEqual(source, snapshot);
  // 도감이 없으면 같은 기록은 미상으로 남는다.
  const bare = buildHistory(withItemNames({ ...source, catalog: undefined }));
  assert.deepEqual(bare.rows.map(r => r.rankLabel), ['미상', '미상', '미상']);
  assert.equal(bare.milestones.length, 0);
  // 명조의 빈 등급은 도감 등급으로 채우지 않는다.
  const wuwa = { ...account('wuwa', [pull('9998', { rank: null })]), catalog: { 9998: entry } };
  const [row] = buildHistory(withItemNames(wuwa)).rows;
  assert.deepEqual([row.name, row.rank, row.rankLabel, row.top], [entry.name, null, '미상', false]);
});

// 외부 통신이나 실제 대기 없이 열린 탭의 요청·타이머·취소 경계를 확인한다.
function catalogTab(t, respond) {
  const timers = new Map();
  const calls = [];
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  const document = Object.assign(new EventTarget(), { hidden: false });
  globalThis.document = document;
  globalThis.window = {
    setTimeout(callback, delay) { timers.set(callback, delay); return callback; },
    clearTimeout(callback) { timers.delete(callback); },
  };
  t.after(() => { delete globalThis.window; delete globalThis.document; });
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, ...options });
    const item = await respond(url, calls.length);
    return { ok: Boolean(item), json: async () => item };
  });
  return {
    timers, calls,
    hide(hidden) {
      document.hidden = hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    },
    async next() {
      assert.equal(timers.size, 1, '다음 조회를 한 번만 예약한다');
      const [[callback, delay]] = timers;
      timers.delete(callback);
      now += delay;
      callback();
      await new Promise(resolve => setImmediate(resolve));
      return delay;
    },
  };
}

test('소녀전선2는 인형·무기의 그림이 없어도 이름과 5성 스택을 표시하고 그림만 나중에 보완한다', async t => {
  const source = {
    ...account('gfl2', [
      pull('1080', { banner_type: '3', rank: null, featured: true }),
      pull('10002', { banner_type: '4', rank: null, featured: false }),
    ]),
    catalog: {
      1080: { name: '새 인형', kind: 'character', rank: '5', hero: false, icon: false },
      10002: { name: '새 장비', kind: 'weapon', rank: '5', hero: false, icon: false },
    },
  };
  const snapshot = structuredClone(source);
  const before = render([source]);
  const cards = cardsIn(before);
  assert.equal(cards.length, 2);
  assert.match(textIn(cards[0]), /새 인형.*명함.*1회/);
  assert.match(textIn(cards[1]), /새 장비.*1회/);
  assert.doesNotMatch(cards[1], /class="copy"/);
  assert.doesNotMatch(before, /gacha-art\/gfl2\//);
  const stats = textIn(statsIn(before));
  assert.match(stats, /평균 스택 1\.0회 기대 52\.9회 반천 성공률/);
  assert.match(stats, /누적 원화 환산 2,413원 추정액 · 무료 재화 포함$/);
  const { rows } = buildHistory(withItemNames(source));
  assert.deepEqual(rows.map(r => [r.rankLabel, r.pity.count]), [['5성', 1], ['5성', 1]]);
  assert.equal(filterHistory(rows, { period: 'all', pool: '', rank: '5성', search: '새 장비' }).length, 1);

  const tab = catalogTab(t, url => url.endsWith('/1080')
    ? { name: '새 인형', kind: 'character', rank: '5', hero: true }
    : { name: '새 장비', kind: 'weapon', rank: '5', hero: false });
  const updated = {};
  const stop = watchCatalog(source, patch => Object.assign(updated, patch));
  await tab.next();
  assert.equal(tab.timers.size, 0);
  stop();
  const after = render([{ ...source, catalog: updated }]);
  assert.match(after, /gacha-art\/gfl2\/1080\/hero/);
  assert.match(after, /gacha-art\/gfl2\/10002\/icon/);
  assert.equal(statsIn(after), statsIn(before));
  assert.deepEqual(source, snapshot);
});

test('소녀전선2 선택 발주는 회차의 첫 5성을 확천으로, 그 뒤는 호스트 판정대로 왕관·픽뚫·미확인을 가르고 일반 발주에는 반천 평가를 붙이지 않는다', () => {
  // 판정을 최신순으로 넘긴다. 마지막 값이 회차의 첫 5성이다.
  const display = (banner_type, kind, ...results) => render([{
    ...account('gfl2', results.map((featured, i) => pull('1066', {
      banner_type, banner_id: '61', rank: '5', featured, time: new Date(Date.now() - i * 60_000).toISOString(),
    }))),
    catalog: { 1066: { name: '선택 대상', kind, rank: '5', hero: false, icon: false } },
  }]);
  for (const [banner_type, kind, odds] of [['6', 'character', '50'], ['7', 'weapon', '75']]) {
    // 회차의 첫 5성은 확정이라 왕관이 없고 반천 성공률과 성공 횟수에 들어가지 않는다.
    const first = display(banner_type, kind, true);
    assert.match(textIn(cardsIn(first)[0]), new RegExp('확천.*반천장 · ' + odds + '/' + (100 - odds)));
    assert.doesNotMatch(cardsIn(first)[0], /character-win|aria-label="반천장 성공"|픽뚫/);
    assert.match(textIn(statsIn(first)), /반천 성공률 — 픽업 획득 평균/);
    // 두 번째 5성부터 반천으로 센다.
    const won = display(banner_type, kind, true, true);
    assert.match(cardsIn(won)[0], /aria-label="반천장 성공"/);
    assert.equal(cardsIn(won)[0].includes('character-win'), kind === 'character');
    assert.match(textIn(cardsIn(won)[0]), new RegExp('반천장 · ' + odds + '/' + (100 - odds)));
    assert.match(textIn(statsIn(won)), new RegExp('반천 성공률 100\\.0% 기대 ' + odds + '\\.0% 픽업 획득 평균'));
    const lost = display(banner_type, kind, false, true);
    assert.match(textIn(cardsIn(lost)[0]), /픽뚫.*확천 · 픽업 확정/);
    assert.doesNotMatch(cardsIn(lost)[0], /character-win|aria-label="반천장 성공"/);
    assert.match(textIn(statsIn(lost)), /반천 성공률 0\.0% 기대/);
    const unknown = display(banner_type, kind, undefined);
    assert.match(textIn(cardsIn(unknown)[0]), /픽업 보장 미확인/);
    assert.doesNotMatch(cardsIn(unknown)[0], /character-win|aria-label="반천장 성공"|픽뚫/);
    assert.match(textIn(statsIn(unknown)), /반천 성공률 — 픽업 획득 평균/);
  }
  // 일반 발주는 호스트 판정이 붙어 있어도 상시 배너처럼 스택만 보여 준다.
  const standard = display('1', 'character', true);
  assert.match(textIn(cardsIn(standard)[0]), /선택 대상.*1회/);
  assert.doesNotMatch(cardsIn(standard)[0], /character-win|aria-label="반천장 성공"|픽뚫|확천|반천장|미확인/);
  assert.match(textIn(statsIn(standard)), /평균 스택 1\.0회.*반천 성공률 해당 없음 픽업 획득 평균 해당 없음/);
  assert.doesNotMatch(textIn(statsIn(standard)), /최악|자료 없음/);
});

test('열린 기록에서 빠진 도감만 한 번씩 읽고 일시 장애에서 회복하면 조회를 끝낸다', async t => {
  const item = { name: '새 공명자', kind: 'character', rank: '5', hero: true };
  const source = account('wuwa', [
    pull('60001', { rank: '5', name: 'Original' }), pull('60001', { rank: null }),
    pull('1404'), pull('060001'), pull('../1'), pull(null),
  ]);
  const snapshot = structuredClone(source);
  const tab = catalogTab(t, (_, n) => {
    if (n === 1) throw new Error('오프라인');
    return n === 2 ? null : item;
  });
  const updates = [];
  const stop = watchCatalog(source, patch => updates.push(patch));
  const first = await tab.next();
  assert.ok(await tab.next() > first);
  assert.deepEqual(updates, []);
  await tab.next();
  assert.deepEqual(updates, [{ 60001: item }]);
  assert.equal(tab.timers.size, 0);
  assert.equal(tab.calls.length, 3);
  for (const call of tab.calls) {
    assert.equal(call.url, '/api/dashboard/gacha-art/wuwa/60001');
    assert.equal(call.method ?? 'GET', 'GET');
    assert.equal(call.redirect, 'error');
  }
  stop();
  const enriched = { ...source, catalog: updates[0] };
  const { rows } = buildHistory(withItemNames(enriched));
  assert.equal(filterHistory(rows, { search: 'Original', period: 'all', pool: '', rank: '' }).length, 1);
  assert.match(cardsIn(render([enriched]))[0], /gacha-art\/wuwa\/60001\/hero/);
  assert.equal(statsIn(render([enriched])), statsIn(render([source])));
  assert.deepEqual(source, snapshot);
});

test('내장 큰 그림·무기·방부와 미지원·등록 완료 품목은 재조회하지 않고 다른 등급의 도감은 연결하지 않는다', async t => {
  const item = { name: '새 엔진', kind: 'weapon', rank: '4', hero: false };
  const tab = catalogTab(t, () => item);
  const updates = [];
  const watch = source => watchCatalog(source, patch => updates.push(patch));
  for (const source of [
    account('zzz', [pull('1191'), pull('12001'), pull('54001')]), account('hsr', [pull('60001')]),
    account('wuwa', [pull('1404'), pull('21010011')]),
    account('zzz', [pull('60001', { rank: '4' }), pull('60001', { rank: '3' })]),
    { ...account('zzz', [pull('60001', { rank: '4' })]), catalog: { 60001: item } },
  ]) {
    const stop = watch(source);
    assert.equal(tab.timers.size, 0);
    stop?.();
  }
  assert.equal(tab.calls.length, 0);
  const stop = watch(account('zzz', [pull('60001', { rank: '3' })]));
  await tab.next();
  stop();
  assert.deepEqual(updates, []);
});

test('내장 초상화만 있는 캐릭터는 중복 없이 큰 그림을 보완하고 이력과 통계를 보존한다', async t => {
  const tab = catalogTab(t, (url, n) => ({
    name: url.endsWith('/1211') ? '리나' : '능양', kind: 'character',
    rank: url.endsWith('/1211') ? '4' : '5', hero: n % 2 === 0,
  }));
  for (const [game, id, rank] of [['zzz', '1211', '4'], ['wuwa', '1104', '5']]) {
    const source = account(game, [pull(id, { rank }), pull(id, { rank })]);
    const before = render([source]);
    const snapshot = structuredClone(source);
    const patches = [];
    const stop = watchCatalog(source, patch => patches.push(patch));
    assert.equal(await tab.next(), 4_000);
    assert.deepEqual(patches, []);
    assert.equal(await tab.next(), 8_000);
    assert.equal(patches.length, 1);
    assert.equal(tab.timers.size, 0);
    stop();
    const updated = { ...source, catalog: patches[0] };
    const after = render([updated]);
    assert.ok(cardsIn(after)[0].includes('/api/dashboard/gacha-art/' + game + '/' + id + '/hero'));
    assert.equal(statsIn(after), statsIn(before));
    assert.deepEqual(source, snapshot);
    const done = watchCatalog(updated, () => assert.fail('완료된 그림 재조회'));
    assert.equal(tab.timers.size, 0);
    done();
  }
  assert.equal(tab.calls.length, 4);
});

test('새 품목을 먼저 연결한 뒤 내장 이름과 관계없이 큰 그림은 4초에 보완한다', async t => {
  const weapon = { name: '새 엔진', kind: 'weapon', rank: '4', hero: false };
  const icon = { name: '새 에이전트', kind: 'character', rank: '4', hero: false };
  const hero = { ...icon, hero: true };
  const tab = catalogTab(t, url => url.endsWith('/60001') ? weapon : hero);
  const updates = [];
  const source = {
    ...account('zzz', [pull('60002', { rank: '4' }), pull('60001', { rank: '4' })]),
    catalog: { 60002: icon },
  };
  const stop = watchCatalog(source, patch => updates.push(patch));
  const start = Date.now();
  await tab.next();
  assert.deepEqual(tab.calls.map(call => call.url), ['/api/dashboard/gacha-art/zzz/60001']);
  assert.deepEqual(updates, [{ 60001: weapon }]);
  await tab.next();
  assert.equal(Date.now() - start, 4_000);
  assert.deepEqual(updates[1], { 60002: hero });
  assert.equal(tab.timers.size, 0);
  assert.equal(source.catalog[60002].hero, false);
  stop();
});

test('탭 숨김과 계정 전환이 진행 중인 조회를 취소하고 뒤늦게 도착한 그림을 버린다', async t => {
  const pending = [];
  const tab = catalogTab(t, () => new Promise(resolve => pending.push(resolve)));
  const updates = [];
  const icon = { name: '아이콘', kind: 'character', rank: '4', hero: false };
  const source = { ...account('zzz', [pull('60002', { rank: '4' })]), catalog: { 60002: icon } };
  const stop = watchCatalog(source, patch => updates.push(patch));
  await tab.next();
  tab.hide(true);
  assert.ok(tab.calls[0].signal.aborted);
  assert.equal(tab.timers.size, 0);
  tab.hide(false);
  await tab.next();
  pending[0]({ ...icon, hero: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(updates, []);
  stop();
  assert.ok(tab.calls[1].signal.aborted);
  pending[1]({ ...icon, hero: true });
  await new Promise(resolve => setImmediate(resolve));
  tab.hide(true);
  tab.hide(false);
  assert.deepEqual(updates, []);
  assert.equal(tab.timers.size, 0);
  assert.equal(tab.calls.length, 2);
});

test('이미지가 있는 젠존제의 빈 이름만 보완하고 검색·원본·다른 계정을 구분한다', () => {
  const source = account('zzz', [pull('1211'), pull('1211', { name: '' }), pull(missing), pull(null)]);
  const other = account('zzz', [pull('1211', { name: '원문' })]);
  const names = a => a.records.map(r => r.name);
  const filled = withItemNames(source);
  assert.deepEqual(names(filled), ['리나', '리나', null, null]);
  assert.deepEqual(names(source), [null, '', null, null]);
  assert.deepEqual(names(withItemNames(other)), ['원문']);
  const search = a => filterHistory(buildHistory(a).rows, { period: 'all', pool: '', rank: '', search: '리나' });
  assert.equal(search(filled).length, 2);
  assert.equal(search(other).length, 0);
});

test('명조 공명자는 한국어로 표시하고 영어 원문·한국어·품목 ID로 같은 획득을 찾는다', () => {
  const source = account('wuwa', [
    pull('1404', { name: 'Jiyan', rank: '5' }),
    pull('1603', { name: 'Camellya', rank: '5', time: '2020-01-01T00:00:00Z' }),
    pull('1211', { time: '2019-12-31T00:00:00Z' }), pull('1211', { name: '', time: '2019-12-30T00:00:00Z' }),
  ]);
  const original = structuredClone(source);
  const { rows } = buildHistory(withItemNames(source));
  assert.deepEqual(rows.map(r => r.name), ['기염', '카멜리아', '데니아', '데니아']);
  const find = search => filterHistory(rows, { period: 'all', pool: 'character', rank: '5성', search });
  for (const term of ['기염', ' jIYan ', '1404']) assert.deepEqual(find(term), [rows[0]]);
  for (const term of ['카멜리아', 'Camellya', '1603']) assert.deepEqual(find(term), [rows[1]]);
  const html = render([source]);
  assert.match(cardsIn(html)[0], /기염/);
  assert.match(html.match(/<button class="stop .*?<\/button>/s)[0], /기염/);
  assert.match(html.match(/<tbody>.*?<\/tbody>/s)[0], /기염.*카멜리아.*데니아/s);
  assert.doesNotMatch(html, /Jiyan|Camellya/);
  assert.deepEqual(source, original);
});

test('명조 도감 무기에는 한국어 이름을 붙이고 원문·한국어·품목 번호로 같은 기록을 찾는다', () => {
  const ids = readdirSync(join(assets, 'wuwa')).flatMap(name => {
    const id = name.match(/^wuwa-item-(2\d{7})\./)?.[1];
    return id ? [id] : [];
  });
  const catalog = withItemNames(account('wuwa', ids.map(id => pull(id))));
  assert.ok(ids.length >= 125);
  for (const row of catalog.records) assert.match(row.name, /[가-힣]/, row.item_id);
  const source = account('wuwa', [
    pull('21050076', { name: 'Original weapon', banner_type: '2', rank: '5' }),
    pull('21020015', { name: 'Emerald of Genesis', banner_type: '4', rank: '5' }),
  ]);
  const original = structuredClone(source);
  const { rows } = buildHistory(withItemNames(source));
  assert.deepEqual(rows.map(row => row.name), ['위조된 작은별', '천년의 회류']);
  rows.forEach((row, i) => {
    for (const search of [row.name, source.records[i].name.toLowerCase(), row.item_id]) {
      assert.deepEqual(filterHistory(rows, { period: 'all', pool: '', rank: '', search }), [row]);
    }
  });
  const html = render([source]);
  assert.match(cardsIn(html)[0], /위조된 작은별/);
  assert.match(cardsIn(html)[1], /천년의 회류/);
  assert.doesNotMatch(html, /Original weapon|Emerald of Genesis|class="copy"/);
  assert.deepEqual(source, original);
});

test('미등록·잘못된 ID 및 다른 게임에는 명조 도감의 이름을 붙이지 않는다', () => {
  const source = account('wuwa', [
    pull('021050076', { name: '원래 무기명' }), pull(missing, { name: '미등록' }),
    pull('01211'), pull(1211), pull(null), pull('toString'), pull('1211 '),
  ]);
  const original = structuredClone(source);
  assert.deepEqual(withItemNames(source), original);
  assert.deepEqual(source, original);
  const other = account('hsr', [pull('1211', { name: '원래 이름' }), pull('1211')]);
  assert.deepEqual(withItemNames(other).records.map(r => r.name), ['원래 이름', null]);
});

test('카드와 선택 목록은 독점, W-엔진, 재개봉, 일반 채널 순이며 첫 분류의 전체 기간을 보여 준다', t => {
  const requests = t.mock.method(globalThis, 'fetch', () => assert.fail('외부 요청'));
  const html = render([account('zzz', [
    pull('1191', { rank: '4', name: '상시 전용' }),
    pull('1011', { banner_type: '3', rank: '4', name: '무기 전용' }),
    pull('1011', { banner_type: '2' }),
    pull('1091', { banner_type: '2', rank: '4', time: '2020-01-01T00:00:00Z' }),
    pull(missing, { banner_scheme: 'rng.moe', banner_type: '12001', rank: '4', name: '미등록', time: '2019-12-31T00:00:00Z' }),
  ]), account('zzz', [pull('1011', { name: '다른 계정' })])]);
  assert.doesNotMatch(html, /pool-groups/);
  assert.doesNotMatch(html.split('</header>')[1], /rng\.moe/);
  assert.equal(html.match(/role="group" aria-label="배너 선택"/g).length, 1);
  assert.match(html, /class="pool-scope"[^>]*>에이전트 전체 · 3건/);
  const stats = statsIn(html);
  assert.match(stats, /aria-label="에이전트 전체 통계"/);
  assert.match(textIn(stats), /에이전트 전체 · 전체 기간.*평균 스택 \d+\.\d회 기대 62\.5회.*누적 원화 환산 7,069원 무료 재화 포함$/);
  assert.doesNotMatch(html, /<details\b|<summary\b|계산 기준|확률 및 천장 기준/);
  assert.doesNotMatch(html, /card-nav|이전 배너|다음 배너/);
  assert.match(html, /aria-pressed="true">전체 기간/);
  const cards = cardsIn(html);
  const titles = ['독점 채널', 'W-엔진 채널', '독점 재개봉', '일반 채널'];
  assert.deepEqual(cards.map(c => c.match(/class="cardTitle">([^<]+)/)[1]), titles);
  const choices = html.match(/<optgroup label="배너별">(.*?)<\/optgroup>/s)[1];
  assert.deepEqual([...choices.matchAll(/<option [^>]*>([^<]+)/g)].map(m => m[1]), titles);
  assert.deepEqual(cards.map(c => c.includes('data-in-group="true"')), [true, false, true, false]);
  assert.ok(cards.every(c => c.includes('aria-pressed="false"') && c.includes('class="cardTitle"')));
  assert.ok(cards[1].includes('무기 전용') && cards[3].includes('상시 전용'));
  assert.ok(cards.some(c => c.includes('미야비') && c.includes(itemArt('zzz', '1091', 'hero'))));
  assert.ok(cards.some(c => c.includes('미등록') && c.includes('<svg') && !c.includes('<img')));
  assert.ok(html.includes(gameLogo('zzz')));
  assert.equal(html.match(/<button class="stop /g).length, 2);
  assert.equal(html.match(/<tbody>.*?<\/tbody>/s)[0].match(/<tr /g).length, 3);
  assert.ok(html.match(/<button class="stop .*?<\/button>/s)?.[0].includes(itemArt('zzz', '1091')));
  assert.ok(html.match(/<tbody>.*?<\/tbody>/s)?.[0].includes(itemArt('zzz', '1091')));
  assert.doesNotMatch(html.match(/<tbody>.*?<\/tbody>/s)[0], /무기 전용|상시 전용/);
  assert.doesNotMatch(html, /다른 계정|그림 없는 품목/);
  assert.doesNotMatch(html, /src="(?!\/static\/dashboard\/)/);
  assert.doesNotMatch(render([account('zzz', [])]), /pool-card|portrait/);
  assert.equal(requests.mock.callCount(), 0);
});

test('최고 등급을 판정할 수 없는 계정은 카드 없이 미확인 코드와 원본 행을 보존한다', () => {
  const html = render([account('zzz', [
    pull('1211', { banner_scheme: 'rng.moe', rank: '4' }),
    pull('1011', { banner_scheme: 'rng.moe' }),
  ])]);
  assert.match(html, /class="pool-scope"[^>]*>계정 전체 · 2건/);
  assert.equal(cardsIn(html).length, 0);
  assert.doesNotMatch(html, /aria-label="배너 선택"|이전 배너|다음 배너/);
  assert.doesNotMatch(html, /aria-label="획득 보기"/);
  assert.doesNotMatch(statsIn(html), /luck-delta|평균 스택/);
  assert.match(textIn(statsIn(html)), /스택·반천 집계 대상 없음 누적 원화 환산 —$/);
  const table = html.match(/<tbody>.*?<\/tbody>/s)[0];
  assert.equal(table.match(/<tr /g).length, 2);
  assert.ok(table.includes('리나') && table.includes(itemArt('zzz', '1211')));
  assert.match(html, /등급 4/);
  assert.doesNotMatch(html.split('</header>')[1], /rng\.moe/);
  assert.doesNotMatch(html, /<button class="stop /);
});

test('최고 등급을 못 뽑은 캐릭터·무기·상시는 카드만 숨기고 배너 선택과 집계에 남긴다', () => {
  for (const hasWeapon of [false, true]) {
    const html = render([account('wuwa', [
      pull('1211', { rank: '4' }),
      pull('21050076', { rank: hasWeapon ? '5' : '4', banner_type: '2' }),
      pull('1211', { rank: '4', banner_type: '3' }),
    ])]);
    const cards = cardsIn(html);
    assert.equal(cards.length, hasWeapon ? 1 : 0);
    if (hasWeapon) assert.match(cards[0], /무기 이벤트 튜닝/);
    const stats = statsIn(html);
    if (hasWeapon) {
      assert.match(textIn(stats), /무기 전체.*반천 성공률 해당 없음.*누적 원화 환산 2,356원/);
    } else {
      assert.doesNotMatch(stats, /luck-delta|0\.0%/);
      assert.deepEqual([...stats.matchAll(/<th scope="row">([^<]+)<\/th>/g)].map(m => m[1]), ['캐릭터', '무기', '캐릭터 레귤러 튜닝']);
      // 항목 이름은 표 맨 위에 한 번만 쓴다. 완결 구간이 없으면 값을 비우고 최악 값만 남긴다.
      assert.match(textIn(stats), /최고 등급 평균 스택 반천 성공률 픽업 획득 평균 캐릭터 — — — 최악 160회 무기 — 해당 없음 해당 없음 캐릭터 레귤러 튜닝/);
      assert.match(textIn(stats), /누적 원화 환산 7,069원/);
    }
    assert.doesNotMatch(html, /이전 배너|다음 배너/);
    const options = html.match(/<select aria-label="배너 유형".*?<\/select>/s)[0];
    assert.match(options, /전체 배너 · 3건/);
    assert.match(options, /캐릭터 이벤트 튜닝.*무기 이벤트 튜닝.*캐릭터 레귤러 튜닝/s);
    assert.match(options, /캐릭터 전체 · 1건.*무기 전체 · 1건.*레귤러 전체 · 1건/s);
    const table = html.replace(stats, '').match(/<tbody>.*?<\/tbody>/s)[0];
    assert.equal(table.match(/<tr /g).length, hasWeapon ? 1 : 3);
    assert.match(table, /무기 이벤트 튜닝/);
    if (!hasWeapon) assert.match(table, /캐릭터 이벤트 튜닝.*캐릭터 레귤러 튜닝/s);
  }
});

test('카드는 배너 총 건수를 강조하고 최고 등급 이후 건수나 순서 미확인 사유를 구분한다', () => {
  const time = '2020-01-01T00:00:00Z';
  const html = render([account('zzz', [
    pull('1011', { banner_type: '2' }),
    pull('1091', { banner_type: '2', rank: '4', time }),
    pull('1191', { banner_type: '102', rank: '4', time }),
    pull('1211', { banner_type: '102', time }),
    pull('1011', { banner_type: '102', time }),
  ])]);
  const cards = cardsIn(html);
  const total = card => card.match(/<strong[^>]*>(.*?)<\/strong>/s)[1].replace(/<[^>]*>/g, '');
  const normal = cards.find(c => c.includes('미야비'));
  const tied = cards.find(c => c.includes('엘렌'));
  assert.equal(total(normal), '2건');
  assert.equal(total(tied), '3건');
  assert.match(normal.replace(/<[^>]*>/g, ''), /스택 1 \/ 90.*S급까지 최대 89회/);
  assert.match(tied, /class="interval"[^>]*>[^<]*동시각 획득 순서 미확인/);
  assert.doesNotMatch(tied, /최대 \d+회/);
});

test('카드는 품목 줄 끝에 짧은 날짜를 붙이고 긴 이름만 줄이며 선택 상태는 버튼 속성으로 전달한다', t => {
  t.mock.timers.enable({ apis: ['Date'], now: new Date(2026, 5, 15) });
  const cardOf = time => {
    const html = render([account('wuwa', [pull('1404', { rank: '5', time })])]);
    return { html, card: cardsIn(html)[0] };
  };
  for (const [time, shown] of [
    ['2026-01-01T00:00:00', '01.01'], ['2026-12-18T21:40:12', '12.18'],
    ['2025-12-31T23:59:59', '25.12.31'], ['2027-01-02T00:00:00', '27.01.02'],
  ]) {
    const { html, card } = cardOf(time);
    const date = '<time dateTime="' + time + '">' + shown + '</time>';
    assert.ok(card.includes(date), time);
    assert.equal(card.match(/<time /g).length, 1);
    assert.ok(html.includes('계정 최근 획득 ' + date), time);
  }

  const { card } = cardOf('2026-06-01T00:00:00');
  // 이름과 돌파, 횟수와 픽업 결과, 날짜 순으로 한 줄에 놓인다.
  assert.match(card, /class="recent"><span><b class="item-name[^>]*>[^<]+<\/b><span class="copy">[^<]+<\/span><\/span><span class="pull-count".*<\/span><time /s);
  assert.doesNotMatch(card, /유형 선택|선택 해제|최근 5성|[◆◇]|cardGroup|class="pick"/);
  assert.match(card, /^<button [^>]*aria-pressed="false" data-in-group="true"/);
  assert.doesNotMatch(card, /^<button [^>]*aria-label/);

  const css = readFileSync(join(root, 'src/gacha.css'), 'utf8');
  assert.match(css, /\.recent \.item-name \{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; \}/);
  assert.match(css, /\.recent :is\(\.copy,\.pull-count,time\) \{ flex: none; \}/);
  assert.doesNotMatch(css, /cardGroup|card-name|\.pick\b/);
});

function journeyView(t, owner) {
  const state = [];
  let index = 0;
  t.mock.method(React, 'useState', initial => {
    const slot = index++;
    if (!(slot in state)) state[slot] = initial;
    return [state[slot], next => { state[slot] = typeof next === 'function' ? next(state[slot]) : next; }];
  });
  t.mock.method(React, 'useMemo', fn => fn());
  t.mock.method(React, 'useEffect', () => {});
  t.mock.method(React, 'useLayoutEffect', () => {});
  t.mock.method(React, 'useRef', current => ({ current }));
  const dashboard = Dashboard({ accounts: [owner], initialAccount: { game: owner.game } });
  const journey = React.Children.toArray(dashboard.props.children).at(-1);
  const journeyStart = index;
  return function view() {
    index = journeyStart;
    const labels = new Map();
    function visit(node) {
      if (!React.isValidElement(node)) return;
      if (node.props['aria-label']) labels.set(node.props['aria-label'], node);
      React.Children.forEach(node.props.children, visit);
    }
    const tree = journey.type(journey.props);
    visit(tree);
    const trail = labels.get('최고 등급 획득 내역');
    return { tree, labels, trail, stops: React.Children.toArray(trail.props.children) };
  };
}

test('태양을 가져온 자는 내장 LD가 없어도 첫 카드와 그리드·라인 팝업에 도감 원본을 우선한다', t => {
  const source = {
    ...account('zzz', [
      pull('1601', { rank: '4', banner_type: '2' }),
      pull('14145', { rank: '4', banner_type: '3' }),
    ]),
    catalog: { 1601: { name: '태양을 가져온 자', kind: 'character', rank: '4', hero: true } },
  };
  const cards = cardsIn(render([source]));
  assert.match(cards[0], /gacha-art\/zzz\/1601\/hero/);
  assert.match(cards[0], /loading="eager".*fetchpriority="high"/);
  assert.match(cards[1], /loading="lazy"/);
  const view = journeyView(t, source);
  view().stops[0].props.onClick();
  for (const line of [false, true]) {
    if (line) view().labels.get('획득 보기').props.children[1].props.onClick();
    const detail = renderToStaticMarkup(view().labels.get('선택한 획득 구간'));
    assert.match(detail, /태양을 가져온 자/);
    assert.match(detail, /gacha-art\/zzz\/1601\/hero/);
    assert.match(detail, /loading="eager".*fetchpriority="high"/);
  }
});

test('등록 LD 실패 시 내장 그림으로 대체하고 한 번 재시도하며 장기 장애 뒤 첫 카드 재선택으로 복구한다', async t => {
  const tab = catalogTab(t, () => assert.fail('별도 원격 조회'));
  const view = journeyView(t, {
    ...account('zzz', [pull('1601', { rank: '4', banner_type: '2' })]),
    catalog: { 1601: { name: '태양을 가져온 자', kind: 'character', rank: '4', hero: true } },
  });
  const card = () => view().labels.get('배너 선택').props.children[0];
  const image = () => {
    const art = card().props.children[0];
    const frame = art.type(art.props);
    // 그림 컴포넌트가 예약한 타이머만 실행한다.
    React.useEffect.mock.mockImplementation(effect => effect());
    const result = frame.type(frame.props).props.children.props;
    React.useEffect.mock.mockImplementation(() => {});
    return result;
  };
  const ld = '/api/dashboard/gacha-art/zzz/1601/hero';
  assert.equal(image().src, ld);
  image().onError();
  assert.equal(image().src, itemArt('zzz', '1601'));
  assert.equal(await tab.next(), 1_000);
  const retry = image();
  assert.equal(retry.src, ld);
  retry.onError();
  assert.equal(image().src, itemArt('zzz', '1601'));
  assert.equal(tab.timers.size, 0);
  assert.equal(image().src, itemArt('zzz', '1601'));
  card().props.onClick({ currentTarget: {} });
  image();
  assert.equal(image().src, ld);
});

test('배너 키보드 이동은 가로 가운데로만 이동하고 포인터 초점은 선택 전까지 움직이지 않는다', t => {
  const view = journeyView(t, account('zzz', [pull('1601', { rank: '4', banner_type: '2' })]));
  const group = view().labels.get('배너 선택');
  const card = group.props.children[0].props;
  const scrollTo = t.mock.fn();
  group.ref.current = { clientWidth: 900, scrollTo };
  const target = { offsetLeft: 650, offsetWidth: 300, matches: () => false };
  card.onFocus({ currentTarget: target });
  assert.equal(scrollTo.mock.callCount(), 0);
  card.onFocus({ currentTarget: { ...target, matches: query => query === ':focus-visible' } });
  assert.deepEqual(scrollTo.mock.calls.map(call => call.arguments), [[{ left: 350 }]]);
  globalThis.HTMLButtonElement = class {};
  t.after(() => { delete globalThis.HTMLButtonElement; });
  for (const [key, sibling] of [['ArrowRight', 'nextElementSibling'], ['ArrowLeft', 'previousElementSibling']]) {
    const next = new HTMLButtonElement();
    next.focus = t.mock.fn();
    const preventDefault = t.mock.fn();
    card.onKeyDown({ currentTarget: { [sibling]: next }, key, preventDefault });
    assert.equal(preventDefault.mock.callCount(), 1);
    assert.deepEqual(next.focus.mock.calls[0].arguments, [{ preventScroll: true }]);
    card.onKeyDown({ currentTarget: {}, key, preventDefault });
    assert.equal(preventDefault.mock.callCount(), 1);
  }
});

test('명조 캐릭터 레귤러 튜닝 선택을 해제하면 두 평균과 합산 비용을 표시하고 반천 제외를 한 번만 안내한다', t => {
  const view = journeyView(t, account('wuwa', [
    pull('1301', { banner_type: '3', rank: '5', time: '2026-01-03T12:00:00Z' }),
    pull('21010016', { banner_type: '4', rank: '5', time: '2026-01-02T12:00:00Z' }),
    pull('21010013', { banner_type: '4', time: '2026-01-01T12:00:00Z' }),
  ]));
  const stats = () => textIn(statsIn(renderToStaticMarkup(view().tree)));
  const toggle = () => view().labels.get('배너 선택').props.children[0].props.onClick({ currentTarget: {} });
  toggle();
  assert.match(stats(), /캐릭터 레귤러 튜닝 · 전체 기간.*평균 스택 1\.0회.*누적 원화 환산 2,356원/);
  toggle();
  const combined = stats();
  assert.match(combined, /레귤러 전체 · 전체 기간 · 반천 성공률·픽업 획득 평균 해당 없음/);
  assert.equal(combined.match(/반천 성공률/g).length, 1);
  assert.match(combined, /캐릭터 레귤러 튜닝 평균 스택 1\.0회.*무기 레귤러 튜닝 평균 스택 2\.0회.*누적 원화 환산 7,069원/);
});

test('그리드와 라인이 선택한 획득 정보와 원본 안내를 공유하고 닫으면 스크롤 없이 복귀한다', t => {
  // 최신순. 직전 S급부터 센 뽑기 횟수는 엘렌 3회, 미야비 2회, 상시 에이전트 1회다.
  const records = ['1191', '12001', '12001', '1091', '12001', '1211'].map((id, index) => pull(id, {
    rank: id === '12001' ? '2' : '4', banner_type: '2', time: `2026-01-0${6 - index}T12:34:56Z`,
  }));
  records.push(pull('14145', { rank: '4', banner_type: '3', time: '2025-12-31T01:02:03Z' }));
  const view = journeyView(t, account('zzz', records));
  const initial = view();
  assert.equal(initial.trail.props.className, 'trail grid');
  const keys = initial.stops.map(stop => stop.key);
  assert.equal(keys.length, 3);
  for (const [selected, name, expected, day, pulls, result] of [
    [0, '엘렌', itemArt('zzz', '1191', 'hero'), '06', 3, '반천'],
    [1, '미야비', itemArt('zzz', '1091', 'hero'), '03', 2, '확천'],
    [2, '리나', itemArt('zzz', '1211'), '01', 1, '픽뚫'],
  ]) {
    view().stops[selected].props.onClick();
    const { labels, stops } = view();
    const detail = renderToStaticMarkup(labels.get('선택한 획득 구간'));
    assert.ok(expected && detail.includes(expected));
    assert.equal(textIn(detail), `${name} ${pulls}회 · 비틱 ${result} 독점 채널 2026.01.${day} 12:34:56`);
    const jump = labels.get('전체 기간에서 획득 위치 보기').props;
    assert.match(jump['aria-description'], new RegExp('저장 ' + pulls + '건.*S급 1건'));
    assert.ok(jump.title.includes(jump['aria-description']));
    if (selected === 0) assert.match(jump.title, /2026\.01\.03 12:34:56 획득 직후부터.*B급 2건/);
    assert.deepEqual(stops.map(stop => stop.key), keys);
    assert.deepEqual(stops.map(stop => stop.props['aria-pressed']), keys.map((_, i) => selected === i));
  }
  const grid = view().labels;
  grid.get('획득 보기').props.children[1].props.onClick();
  const { labels, trail } = view();
  assert.equal(trail.props.className, 'trail');
  assert.equal(textIn(renderToStaticMarkup(labels.get('선택한 획득 구간'))),
    textIn(renderToStaticMarkup(grid.get('선택한 획득 구간'))));
  assert.match(labels.get('전체 기간에서 획득 위치 보기').props.title, /첫 저장 기록부터.*저장 1건.*S급 1건/);
  const focus = t.mock.fn();
  trail.ref.current = { querySelector: () => ({ focus }) };
  labels.get('선택 해제').props.onClick();
  assert.deepEqual(focus.mock.calls.map(call => call.arguments), [[{ preventScroll: true }]]);
  assert.ok(!view().labels.has('선택한 획득 구간'));
  view().labels.get('배너 유형').props.onChange({ target: { value: 'game:3' } });
  view().stops[0].props.onClick();
  const engine = renderToStaticMarkup(view().labels.get('선택한 획득 구간'));
  assert.equal(textIn(engine), '꿈을 빚는 용광로의 노래 1회 · 비틱 반천 W-엔진 채널 2025.12.31 01:02:03');
});

test('타임라인의 초상화와 횟수는 같은 구간을 표시하고 배너명은 하단 내역에 남긴다', () => {
  const source = account('wuwa', Array.from({ length: 140 }, (_, i) => {
    const hit = [0, 1, 67, 138].includes(i);
    return pull(hit ? '1404' : '1211', {
      time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(), rank: hit ? '5' : i === 139 ? null : '4',
    });
  }));
  const html = render([source]);
  const stops = [...html.matchAll(/<button class="stop .*?<\/button>/gs)].map(m => m[0]);
  const toggle = html.match(/<div [^>]*aria-label="획득 보기".*?<\/div>/s)[0];
  assert.match(toggle, /aria-pressed="true".*?그리드.*?aria-pressed="false".*?라인/s);
  assert.match(html, /class="trail grid"[^>]*aria-label="최고 등급 획득 내역"/);
  assert.equal(stops.length, 4);
  ['early', 'middle', 'late', 'partial'].forEach((tone, i) => {
    assert.ok(stops[i].match(/class="([^"]+)"/)[1].split(' ').includes(tone));
    assert.match(stops[i], /class="portrait"/);
    assert.ok(stops[i].includes('class="pity ' + tone + '"'));
    assert.doesNotMatch(stops[i].replace(/<[^>]*>/g, ''), /캐릭터 이벤트 튜닝/);
    assert.match(stops[i], /기염.*<time /s);
  });
  assert.match(html.match(/<tbody>.*?<\/tbody>/s)[0], /캐릭터 이벤트 튜닝/);
});

test('콜라보 첫 루시는 74회 천장급과 명함, 금색 이름, 반천 성공 왕관을 표시한다', () => {
  const html = render([account('wuwa', Array.from({ length: 74 }, (_, i) =>
    pull(i ? '21050076' : '1511', {
      banner_type: '10', rank: i ? '3' : '5', time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
    })))]);
  const hit = html.match(/<button class="stop .*?<\/button>/s)[0];
  assert.match(hit, /item-name character-win">루시/);
  assert.match(hit, /class="copy">명함/);
  assert.match(hit, /class="pity late">74회/);
  assert.match(hit, /74회 · 천장급/);
  assert.match(hit, /aria-label="반천장 성공"/);
  assert.doesNotMatch(hit, /최소|미확인/);
  assert.match(textIn(statsIn(html)), /평균 스택 74\.0회.*반천 성공률 100\.0%/);
});

test('표시된 평균 52.3회와 기대 55.6회의 차이를 3.3회로 표시한다', () => {
  const records = Array.from({ length: 157 }, (_, i) => {
    const hit = [0, 52, 104].includes(i);
    return pull(hit ? '1404' : '21050076', {
      rank: hit ? '5' : '3', time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
    });
  });
  const stats = statsIn(render([account('wuwa', records)]));
  assert.match(textIn(stats), /평균 스택 52\.3회 기대 55\.6회 3\.3회 적게 · 운 좋음/);
  assert.doesNotMatch(stats, /획득률/);
});

test('네 칸은 실측 옆에 기댓값과 차이를 표시하고 완결 구간이 하나뿐이면 운 평가를 생략하며 근거를 싣지 않는다', () => {
  // 74회마다 픽업을 얻는다. 저장 첫 구간은 픽업 획득 평균에서만 빠진다.
  const panels = hits => {
    const stats = statsIn(render([account('wuwa', Array.from({ length: 74 * hits }, (_, i) =>
      pull(i % 74 ? '21050076' : '1404', {
        rank: i % 74 ? '3' : '5', time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
      })))]));
    assert.doesNotMatch(stats, /완결 구간|성공 \d|환산 \d+회|별의 소리|기대보다|title=|<details|<dl/);
    return stats.split(/<div class="stat-panel(?=[ "])/).slice(1);
  };
  const [stack, rate, pickup, cost] = panels(3);
  assert.match(stack, /luck-delta negative/);
  assert.match(textIn('<' + stack), /^최고 등급 평균 스택 74\.0회 기대 55\.6회 18\.4회 더 · 운 나쁨$/);
  assert.match(rate, /luck-delta positive/);
  assert.match(textIn('<' + rate), /^반천 성공률 100\.0% 기대 50\.0% \+50\.00%p · 운 좋음$/);
  assert.match(pickup, /luck-delta positive/);
  assert.match(textIn('<' + pickup), /^픽업 획득 평균 최악 160회 74\.0회 기대 83\.3회 9\.3회 적게 · 운 좋음$/);
  assert.match(textIn('<' + cost), /^누적 원화 환산 [\d,]+원 무료 재화 포함$/);
  const [first, chance, none] = panels(1);
  assert.match(textIn('<' + first), /^최고 등급 평균 스택 74\.0회 기대 55\.6회$/);
  assert.match(textIn('<' + chance), /^반천 성공률 100\.0% 기대 50\.0%$/);
  assert.match(textIn('<' + none), /^픽업 획득 평균 최악 160회 —$/);
  // 초보자 첫 보장 뒤의 추가 획득까지 섞인 평균은 첫 보장의 기댓값과 나란히 두지 않는다.
  const beginner = hits => textIn(statsIn(render([account('hsr', Array.from({ length: hits }, (_, i) =>
    pull('1003', { banner_type: '2', rank: '5', time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString() })))])));
  assert.match(beginner(1), /평균 스택 1\.0회 기대 43\.3회 반천 성공률/);
  assert.match(beginner(2), /평균 스택 1\.0회 반천 성공률/);
});

test('젠존제 무기만 획득했다면 캐릭터 기록이 있어도 무기 75%와 그 비용을 먼저 보여 준다', () => {
  const html = render([account('zzz', [
    pull('1191', { banner_type: '2', rank: '3' }),
    pull('14119', { banner_type: '3', rank: '4' }),
  ])]);
  const stats = textIn(statsIn(html));
  assert.match(stats, /W-엔진 전체 · 전체 기간.*평균 스택 1\.0회 기대 50\.0회/);
  assert.match(stats, /반천 성공률 100\.0% 기대 75\.0% 픽업 획득 평균/);
  assert.match(stats, /누적 원화 환산 2,356원/);
  assert.doesNotMatch(html, /<details\b|<summary\b|계산 기준|확률 및 천장 기준/);
});

test('표시된 평균과 기대가 같으면 차이 방향을 생략하고 비경쟁 무기에는 반천 평가를 생략한다', () => {
  // 278회 중 5회 획득하면 평균과 기대 모두 55.6회로 표시된다.
  const records = Array.from({ length: 278 }, (_, i) => {
    const hit = [0, 55, 110, 166, 222].includes(i);
    return pull(hit ? '21020015' : '21050076', {
      banner_type: '2', rank: hit ? '5' : '3', time: new Date(Date.UTC(2026, 0, 1, 0, 0, -i)).toISOString(),
    });
  });
  const html = render([account('wuwa', records)]);
  assert.equal(statsIn(html).match(/class="luck-delta /g).length, 1);
  assert.match(html, /luck-delta neutral.*기대와 같음/s);
  assert.match(textIn(statsIn(html)), /반천 성공률 해당 없음/);
  assert.doesNotMatch(html, /NaN|Infinity|획득률|%p/);
});

test('새 품목의 도감과 픽업 근거를 구분해 카드·왕관과 반천 분모를 함께 갱신한다', () => {
  const source = {
    ...account('wuwa', [pull('1699', { rank: '5' })]),
    catalog: { 1699: { name: '신규 대상', kind: 'character', rank: '5', hero: false } },
  };
  const display = featured => render([{ ...source, records: [{ ...source.records[0], featured }] }]);
  const pending = display(null);
  assert.match(textIn(cardsIn(pending)[0]), /신규 대상.*픽업 보장 미확인/);
  assert.doesNotMatch(cardsIn(pending)[0], /character-win|aria-label="반천장 성공"/);
  assert.match(textIn(statsIn(pending)), /반천 성공률 —/);
  const confirmed = display(true);
  assert.match(cardsIn(confirmed)[0], /character-win">신규 대상/);
  assert.match(cardsIn(confirmed)[0], /aria-label="반천장 성공"/);
  assert.match(textIn(statsIn(confirmed)), /반천 성공률 100\.0%/);
});

test('카드·타임라인·목록의 횟수가 일치하며 반천장 성공에만 아이콘을 붙인다', () => {
  const html = render([account('wuwa', ['1404', '1603', '1104', '1404'].map((id, i) =>
    pull(id, { rank: '5', time: '2026-01-0' + (4 - i) + 'T00:00:00Z' })))]);
  const [card] = cardsIn(html);
  assert.match(card, /class="pity early">1회/);
  assert.match(card, /aria-label="반천장 성공"/);
  const stops = [...html.matchAll(/<button class="stop .*?<\/button>/gs)].map(m => m[0]);
  const table = html.match(/<tbody>.*?<\/tbody>/s)[0];
  for (const area of [stops.join(''), table]) {
    assert.equal(area.match(/class="pity early">1회/g).length, 4);
    assert.equal(area.match(/aria-label="반천장 성공"/g).length, 2);
    assert.doesNotMatch(area, /최소 1회/);
  }
  assert.match(stops[0], /aria-label="반천장 성공"/);
  assert.match(stops[0], /item-name character-win">기염/);
  assert.match(stops[0], /class="copy">1돌/);
  assert.match(stops[3], /class="copy">명함/);
  assert.match(stops[3], /item-name character-win">기염/);
  assert.doesNotMatch(stops.slice(1, 3).join(''), /character-win/);
  assert.match(stops[1], /class="guarantee">확천</);
  assert.match(table, /class="guarantee">확천</);
  assert.match(stops[2], /픽뚫/);
  const stats = textIn(statsIn(html));
  assert.match(stats, /최고 등급 평균 스택 1\.0회 기대 55\.6회 54\.6회 적게/);
  assert.match(stats, /반천 성공률 66\.7% 기대 50\.0% \+16\.67%p · 운 좋음/);
  assert.match(stats, /누적 원화 환산 9,426원 무료 재화 포함$/);
});

test('다른 배너에서 동시 획득한 캐릭터는 돌파 순번이 불명이어도 각 반천 성공을 강조한다', () => {
  const featured = (id, banner_type, day) => pull(id, { rank: '5', banner_type, time: day + 'T00:00:00Z' });
  const html = render([account('wuwa', [
    featured('1404', '1', '2026-01-03'), featured('1404', '12', '2026-01-03'),
    featured('1603', '1', '2026-01-02'), featured('1105', '12', '2026-01-01'),
  ])]);
  const stops = [...html.matchAll(/<button class="stop .*?<\/button>/gs)].map(m => m[0]);
  const wins = stops.filter(stop => stop.includes('기염'));
  assert.equal(wins.length, 2);
  for (const win of wins) {
    assert.match(win, /item-name character-win">기염/);
    assert.match(win, /aria-label="반천장 성공"/);
    assert.doesNotMatch(win, /class="copy"/);
  }
});

test('한정 무기의 반천 성공은 왕관으로 표시하지만 캐릭터 금색 이름과 돌파 표기를 붙이지 않는다', () => {
  const html = render([account('zzz', ['2026-01-02', '2026-01-01'].map(day =>
    pull('14119', { banner_type: '3', rank: '4', time: day + 'T00:00:00Z' })))]);
  assert.match(cardsIn(html)[0], /aria-label="반천장 성공"/);
  assert.doesNotMatch(html, /character-win|class="copy"/);
});
