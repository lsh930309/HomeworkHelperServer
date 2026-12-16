import React from 'react';
import { connectSite, syncSite, type Receipt, type ZzzSite } from './gachaSync';
import type { GachaAccount } from './gachaHistory';

const actions = [
  { direction: 'export', gfl2: '호스트 기록을 EXILIUM에 반영하기', wuwa: 'WuWa Tracker 복원 파일 만들기', arrow: 'M12 15V3 M7 8l5-5 5 5' },
  { direction: 'import', gfl2: 'EXILIUM 발주 기록을 호스트에 가져오기', wuwa: 'WuWa Tracker 백업을 호스트에 가져오기', arrow: 'M12 3v12 M7 10l5 5 5-5' },
] as const;
const sites = ['rngmoe', 'stardb'] as const;
const siteNames = { rngmoe: 'rng.moe', stardb: 'StarDB' };
type Direction = typeof actions[number]['direction'];
type Props = { account: GachaAccount; onImported: () => void };
type Summary = { total: number; held: number; reasons: string[]; time_shifted?: number; renumbered?: number };
type ImportSummary = Summary & { new: number; duplicates: number };
type ExportSummary = Summary & { ready: number; matched: number };
type Result =
  | { stage: 'checking' | 'saving' }
  | { stage: 'error'; message: string }
  | { stage: 'saved'; inserted: number }
  | { stage: 'preview'; source: string; confirmed: boolean; summary: ImportSummary }
  | { stage: 'export'; source: string; confirmed: boolean; summary: ExportSummary; backup: string | null };

const reasons: Record<string, string> = {
  conflict: '같은 기록의 내용이나 순서가 달라요.',
  incomplete_group: '일부만 남은 뽑기 묶음이 있어요.',
  missing_timezone: '획득 시각의 시간대가 없어요.',
  missing_item: '품목 ID가 없는 기록이 있어요.',
  invalid_id: '기록 또는 품목 번호를 확인할 수 없어요.',
  invalid_count: '획득 수량을 확인할 수 없어요.',
  unknown_banner: '배너 종류를 확인할 수 없어요.',
  unknown_item: '품목 정보나 등급을 확인할 수 없어요.',
  precision_loss: '획득 시각을 초 단위로 보존할 수 없어요.',
  wuwa_order: '뽑기 순서나 파일 정렬 순서를 확인할 수 없어요.',
  manual: '수동으로 입력한 기록이 있어요.',
  rng_precision_loss: '획득 시각을 밀리초 단위로 보존할 수 없어요.',
  rng_schedule: '공개 배너 설정에서 회차를 확인할 수 없어요.',
  rng_store: '전체 백업에서 기록 저장소를 확인할 수 없어요.',
  rng_region: '지원하지 않는 서버 시간대예요.',
};

export async function postTransfer(action: 'preview' | 'import' | 'export', account: GachaAccount,
  backup: string, confirmServer: boolean, signal: AbortSignal, expected?: ImportSummary, site?: ZzzSite) {
  const path = account.game === 'zzz' ? 'zzz' : 'wuwatracker';
  const response = await fetch('/api/gacha-history/' + path + '/' + action, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal, cache: 'no-store',
    redirect: 'error',
    body: JSON.stringify({ site, server: account.server, uid_masked: account.uid_masked,
      backup, confirm_server: confirmServer, expected }),
  });
  if (!response.ok) throw response.status;
  return response.json();
}

function downloadBackup(backup: string, site?: ZzzSite) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([backup], { type: 'application/json' }));
  link.download = site === 'stardb' ? 'stardb-zzz-rng.json'
    : site === 'rngmoe' ? 'restored-zzz-rngmoe.json' : 'restored-wuwatracker-pulls.json';
  try {
    link.click();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
}

function TransferButtons({ account, start, busy = false, site = 'rngmoe' }: {
  account?: GachaAccount; start: (direction: Direction) => void; busy?: boolean; site?: ZzzSite;
}) {
  const game = account?.game ?? 'gfl2';
  if (game === 'hsr') return null;
  return <>
    {actions.map(({ direction, arrow, ...labels }) => {
      const label = game !== 'zzz' ? labels[game] : direction === 'import'
        ? siteNames[site] + ' 기록을 호스트에 가져오기'
        : site === 'rngmoe' ? '전용 Firefox의 rng.moe 전체 백업 복원하기 · 연결된 Google Drive에 영향을 줄 수 있어요'
          : 'StarDB에 기록 제출하기 · 계정 ID와 기록이 공개될 수 있어요';
      return <button className="transfer-open" key={direction} title={label} aria-label={label}
        disabled={busy || (direction === 'export' && game === 'gfl2' && !account?.records.length)}
        aria-haspopup="dialog" onClick={() => start(direction)}>
        <svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true" fill="none"
          stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d={arrow}/><path d="M3 15v4a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-4"/>
        </svg>
      </button>;
    })}
  </>;
}

type OnSynced = (receipt: Receipt, signal: AbortSignal) => Promise<void>;
type SyncResult = { direction?: Direction; site?: ZzzSite } & (
  | { stage: 'choose' | 'syncing' | 'refreshing' | 'connecting' | 'connected' }
  | { stage: 'file'; direction: Direction; site: ZzzSite }
  | { stage: 'done'; receipt: Receipt }
  | { stage: 'error'; message: string }
);

function useBrowserSync(account: GachaAccount | undefined, onSynced: OnSynced) {
  const dialog = React.useRef<HTMLDialogElement>(null);
  const pending = React.useRef<AbortController | null>(null);
  const [result, setResult] = React.useState<SyncResult | null>(null);
  const open = !!result && result.stage !== 'file';
  const busy = result?.stage === 'syncing' || result?.stage === 'refreshing' || result?.stage === 'connecting';

  React.useEffect(() => () => pending.current?.abort(), []);
  React.useLayoutEffect(() => {
    const modal = dialog.current;
    if (!modal) return;
    modal.showModal();
    return () => modal.close();
  }, [open]);

  // 외부 쓰기는 클릭에서만 한 번 시작한다. 재렌더링과 재조회에서 다시 실행하지 않는다.
  async function start(action: Direction | 'connect', site?: ZzzSite) {
    if (pending.current || (account?.game === 'zzz') !== !!site) return;
    if (action === 'connect' ? !result || !['choose', 'connected', 'error'].includes(result.stage) : !!result) return;
    if (!account && action === 'export') return;
    const target = { direction: action === 'connect' ? result?.direction : action, site };
    const operation = pending.current = new AbortController();
    try {
      if (action === 'connect') {
        setResult({ ...target, stage: 'connecting' });
        await connectSite(site);
        if (!operation.signal.aborted) setResult({ ...target, stage: 'connected' });
        return;
      }
      setResult({ ...target, stage: 'syncing' });
      const receipt = await syncSite(action, account, site);
      if (operation.signal.aborted) return;
      if (account && (receipt.server !== account.server || receipt.uid_masked !== account.uid_masked)) {
        throw new Error('선택한 계정의 반영 결과를 확인하지 못했어요. 두 곳의 기록을 확인하세요.');
      }
      if (action === 'import') {
        setResult({ ...target, stage: 'refreshing' });
        await onSynced(receipt, operation.signal);
        if (operation.signal.aborted) return;
      }
      setResult({ ...target, stage: 'done', receipt });
    } catch (error) {
      if (!operation.signal.aborted) setResult({ ...target, stage: 'error',
        message: error instanceof Error ? error.message : '반영 결과를 확인하지 못했어요. 양쪽 기록을 확인하세요.' });
    } finally {
      pending.current = null;
    }
  }

  return { dialog, busy, result, setResult, start };
}

export function ExiliumTransfer({ account, onSynced }: { account?: GachaAccount; onSynced: OnSynced }) {
  const { dialog, busy, result, setResult, start } = useBrowserSync(account, onSynced);
  const importing = result?.direction === 'import';
  return <>
    <TransferButtons account={account} start={start} busy={busy}/>
    {result && <dialog className="gacha-transfer" ref={dialog} aria-labelledby="sync-title"
      onCancel={event => { event.preventDefault(); if (!busy) setResult(null); }}>
      <div className="transfer-heading">
        <small>소녀전선2 · {importing ? 'EXILIUM → 호스트' : '호스트 → EXILIUM'}</small>
        <h2 id="sync-title">{result.stage === 'connecting' ? 'Windows 호스트에서 Firefox를 확인하세요'
          : result.stage === 'connected' ? '연결 창을 닫았어요'
          : result.stage === 'error' ? account ? '발주 기록을 확인해 주세요' : 'EXILIUM 연결을 확인해 주세요'
          : result.stage !== 'done' ? '발주 기록 동기화 중'
          : !result.receipt.changed ? '이미 최신 기록이에요'
          : importing ? '호스트에 저장했어요' : 'EXILIUM 반영을 확인했어요'}</h2>
      </div>
      <div className="transfer-feedback" role="status">
        {result.stage === 'syncing' && <p>EXILIUM과 호스트의 발주 기록을 대조하고 있어요.</p>}
        {result.stage === 'refreshing' && <p>호스트에 저장된 기록을 다시 확인하고 있어요.</p>}
        {result.stage === 'connecting' && <p>전용 Firefox 창에서 EXILIUM에 로그인하고 기존 기록을 동기화한 뒤 창을 닫으세요.</p>}
        {result.stage === 'connected' && <p>창을 닫은 뒤 {importing ? '↓' : '↑'} 버튼을 눌러 발주 기록을 동기화하세요.</p>}
        {result.stage === 'error' && <>
          <p className={account ? 'transfer-warning' : undefined}>{result.message}</p>
          <p>처음 연결하거나 로그인이 만료됐다면 ‘Firefox 연결’을 누르세요. Windows 호스트의 전용 창에서
            EXILIUM에 로그인하고 기존 기록을 동기화한 뒤 창을 닫으세요.</p>
        </>}
        {result.stage === 'done' && <>
          <p>{result.receipt.server} · {result.receipt.uid_masked}</p>
          <dl className="sync-counts">
            <div><dt>추가</dt><dd>{result.receipt.changed.toLocaleString('ko-KR')}건</dd></div>
            <div><dt>이미 일치</dt><dd>{result.receipt.matched.toLocaleString('ko-KR')}건</dd></div>
          </dl>
        </>}
      </div>
      {!busy && <div className="transfer-actions">
        {result.stage === 'error' && <button onClick={() => start('connect')}>Firefox 연결</button>}
        <button className="primary" onClick={() => setResult(null)}>닫기</button>
      </div>}
    </dialog>}
  </>;
}

export function ZzzTransfer({ account, onSynced, onImported }: Props & { onSynced: OnSynced }) {
  const { dialog, busy, result, setResult, start } = useBrowserSync(account, onSynced);
  // 사이트 탭을 둘러보거나 연결 창을 열어도 기존 화살표의 목적지는 바뀌지 않는다.
  const [selected, select] = React.useState<ZzzSite>('rngmoe');
  const site = result?.site ?? selected;
  const name = siteNames[site];
  const direction = result?.direction;
  const importing = direction === 'import';
  const choosing = result?.stage === 'choose' || result?.stage === 'connected';
  const done = result?.stage === 'done' ? result.receipt : null;
  const dismiss = () => { if (!busy) setResult(null); };

  const connectHelp = site === 'rngmoe'
    ? 'Windows 호스트의 전용 Firefox에서 rng.moe에 로그인해 기록을 동기화하거나 기존 전체 백업을 직접 복원한 뒤 창을 닫으세요.'
    : 'Windows 호스트의 전용 Firefox에서 StarDB에 로그인하고 같은 계정의 기록을 확인한 뒤 창을 닫으세요.';

  return <>
    <button className="transfer-target" disabled={busy} aria-haspopup="dialog"
      aria-label={siteNames[selected] + ' 동기화 대상 변경 및 파일 작업'}
      onClick={() => { if (!result) setResult({ stage: 'choose', site: selected }); }}>
      {siteNames[selected]} <span aria-hidden="true">▾</span>
    </button>
    <TransferButtons account={account} busy={busy} site={selected} start={action => start(action, selected)}/>
    {result?.stage === 'file' ? <TransferDialog account={account} direction={result.direction}
      initialSite={result.site} onDismiss={dismiss} onImported={onImported}/>
      : result && <dialog className="gacha-transfer" ref={dialog} aria-labelledby="sync-title"
        onCancel={event => { event.preventDefault(); dismiss(); }}>
        <div className="transfer-heading">
          <small>젠레스 존 제로 · {account.server} · {account.uid_masked}</small>
          <h2 id="sync-title">{choosing || !direction ? '동기화 대상 설정'
            : importing ? name + ' → 호스트' : '호스트 → ' + name}</h2>
        </div>
        {choosing && <>
          <div className="transfer-sites" role="group" aria-label="기록 사이트">
            {sites.map(id => <button key={id} aria-pressed={site === id}
              onClick={() => { if (site !== id) setResult({ stage: 'choose', site: id }); }}>{siteNames[id]}</button>)}
          </div>
          <div className="transfer-notice">
            {site === 'stardb' ? <>
              <strong>↑ 제출한 계정 ID와 기록이 StarDB에 공개될 수 있습니다.</strong>
              <p>StarDB에 서버 표시가 없으면 선택한 {account.server} 서버를 사용합니다.</p>
            </> : <>
              <strong>↑ 전용 Firefox에서 rng.moe의 모든 프로필과 설정을 포함한 전체 백업을 복원합니다.</strong>
              <p>연결된 Google Drive에도 영향을 줄 수 있습니다. Drive나 다른 기기의 반영 여부는 확인하지 않습니다.</p>
            </>}
            <p>↓ 선택한 계정의 새 기록만 호스트에 저장합니다.</p>
          </div>
          <p>{connectHelp}</p>
          <div className="transfer-tools">
            <button onClick={() => start('connect', site)}>Firefox 연결</button>
            <button onClick={() => setResult({ stage: 'file', site, direction: 'export' })}>↑ 파일 만들기</button>
            <button onClick={() => setResult({ stage: 'file', site, direction: 'import' })}>↓ 파일 가져오기</button>
          </div>
          <small>{account.server} 서버의 {account.uid_masked} 계정이 맞으면 ‘이 사이트 사용’을 누르세요. 이후 이 화면에서 ↑↓를 누르면 바로 동기화합니다.</small>
        </>}
        <div className="transfer-feedback" role="status">
          {result.stage === 'connecting' && <p>{connectHelp}</p>}
          {result.stage === 'connected' && <p>{name} 연결 창을 닫았어요. 사이트 기록은 ↑↓를 눌렀을 때 확인합니다.</p>}
          {result.stage === 'syncing' && <p>호스트와 {name}의 기록을 대조하고 있어요.</p>}
          {result.stage === 'refreshing' && <p>호스트에 저장된 기록을 다시 확인하고 있어요.</p>}
          {result.stage === 'error' && <>
            <p className="transfer-warning">{result.message}</p>
            <p>처음 연결할 때는 ‘Firefox 연결’을 누르세요. {connectHelp}</p>
          </>}
          {done && <>
            <dl>
              <div><dt>추가</dt><dd>{done.changed.toLocaleString('ko-KR')}건</dd></div>
              <div><dt>{importing ? '중복' : '일치'}</dt><dd>{done.matched.toLocaleString('ko-KR')}건</dd></div>
              <div><dt>보류</dt><dd>{done.held?.toLocaleString('ko-KR')}건</dd></div>
            </dl>
            <p>{!done.changed ? '추가한 기록이 없어요.' : importing ? '호스트에 저장했어요.'
              : site === 'stardb' ? 'StarDB 반영을 확인했어요.' : '전용 Firefox의 rng.moe 기록에 반영됐어요.'}</p>
            {!!done.held && <p className="transfer-warning">보류한 기록은 제출하지 않았어요.</p>}
          </>}
        </div>
        {!busy && <div className="transfer-actions">
          {result.stage === 'error' && <button onClick={() => start('connect', site)}>Firefox 연결</button>}
          <button onClick={dismiss}>{choosing ? '취소' : '닫기'}</button>
          {choosing && <button className="primary" onClick={() => { select(site); dismiss(); }}>이 사이트 사용</button>}
        </div>}
      </dialog>}
  </>;
}

export default function GachaTransfer({ account, onImported }: Props) {
  const [direction, setDirection] = React.useState<Direction | null>(null);
  const game = account.game;
  if (game !== 'wuwa') return null;
  return <>
    <TransferButtons account={account} start={setDirection}/>
    {direction && <TransferDialog account={account} direction={direction}
      onDismiss={() => setDirection(null)} onImported={onImported}/>}
  </>;
}

export function TransferDialog({ account, direction, onDismiss, onImported, initialSite }: Props & {
  direction: Direction; onDismiss: () => void; initialSite?: ZzzSite;
}) {
  const dialog = React.useRef<HTMLDialogElement>(null);
  const input = React.useRef<HTMLInputElement>(null);
  const pending = React.useRef<AbortController | null>(null);
  const [site, setSite] = React.useState<ZzzSite | undefined>(account.game === 'zzz' ? initialSite ?? 'rngmoe' : undefined);
  const [result, setResult] = React.useState<Result | null>(null);
  const exporting = direction === 'export';
  const submission = exporting && site === 'stardb';
  const saving = result?.stage === 'saving';
  const saved = result?.stage === 'saved';
  const preview = result?.stage === 'preview' || result?.stage === 'export' ? result : null;
  const summary = preview?.summary;
  const additions = summary && ('new' in summary ? summary.new : summary.ready);
  const needsServer = summary?.reasons.includes('server_unconfirmed');
  const held = summary && (summary.reasons.length > 0 || summary.held > 0);
  const ready = additions && !needsServer && (!held || submission)
    && (preview?.stage === 'preview' || !!preview?.backup);

  function cancelPending() {
    pending.current?.abort();
    pending.current = null;
  }

  React.useEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => {
      cancelPending();
      modal.close();
    };
  }, []);

  function dismiss() {
    if (saving) return;
    cancelPending();
    dialog.current?.close();
    if (saved) onImported();
    else onDismiss();
  }

  function apply() {
    if (!ready) return;
    if (preview?.stage === 'preview') {
      void compare(preview.source, preview.confirmed, preview.summary);
    } else if (preview?.backup) {
      try {
        downloadBackup(preview.backup, site);
      } catch {
        setResult({ stage: 'error', message: '다운로드를 시작하지 못했어요. 브라우저 설정을 확인하세요.' });
      }
    }
  }

  async function compare(file: File | string, confirmed = false, expected?: ImportSummary) {
    if (saving) return;
    pending.current?.abort();
    const request = new AbortController();
    pending.current = request;
    const timeout = window.setTimeout(() => request.abort(), 30_000);
    setResult({ stage: expected ? 'saving' : 'checking' });
    try {
      if (typeof file !== 'string' && file.size > 16 * 1024 * 1024) {
        setResult({ stage: 'error', message: '16 MiB 이하의 백업 JSON을 선택하세요.' });
        return;
      }
      const source = typeof file === 'string' ? file
        : new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      request.signal.throwIfAborted();
      const action = expected ? 'import' : exporting ? 'export' : 'preview';
      const body = await postTransfer(action, account, source, confirmed, request.signal, expected, site);
      request.signal.throwIfAborted();
      if (expected) {
        if (body.inserted !== expected.new) throw new Error();
        setResult({ stage: 'saved', inserted: body.inserted });
      } else if (exporting) {
        setResult({ stage: 'export', source, confirmed, summary: body.summary, backup: body.backup });
      } else {
        setResult({ stage: 'preview', source, confirmed, summary: body });
      }
    } catch (status) {
      if (pending.current !== request) return;
      const message = status === 409 ? '기록이 변경됐어요. 새로고침 후 다시 비교하세요.'
        : status === 422 ? '선택한 계정과 서버, 사이트의 백업 파일 형식을 확인하세요.'
        : status === 502 && exporting && site === 'rngmoe' ? 'rng.moe 공개 배너 설정을 불러오지 못했어요. 잠시 후 다시 시도하세요.'
        : expected ? '저장 결과를 확인할 수 없어요. 새로고침 후 기록을 먼저 확인하세요.'
        : request.signal.aborted ? '비교 시간이 초과됐어요. 호스트 연결을 확인하고 다시 시도하세요.'
        : '파일을 대조하지 못했어요. UTF-8 JSON과 호스트 연결을 확인하세요.';
      setResult({ stage: 'error', message });
    } finally {
      window.clearTimeout(timeout);
      if (pending.current === request) pending.current = null;
    }
  }

  const title = !exporting ? '호스트로 기록 가져오기' : submission ? 'StarDB 제출 파일 만들기'
    : site === 'rngmoe' ? '전체 복원 파일 만들기' : '복원 파일 만들기';
  return <dialog className="gacha-transfer" ref={dialog} aria-labelledby="transfer-title"
    onCancel={event => { event.preventDefault(); dismiss(); }}>
    <div className="transfer-heading">
      <small>{site ? '젠레스 존 제로' : 'WuWa Tracker'} · {account.server} · {account.uid_masked}</small>
      <h2 id="transfer-title">{title}</h2>
    </div>
    {!saved && <>
      {site && <div className="transfer-sites" role="group" aria-label="기록 사이트">
        {sites.map(id =>
          <button key={id} aria-pressed={site === id} disabled={saving} onClick={() => {
            if (site === id || saving) return;
            cancelPending();
            setResult(null);
            setSite(id);
          }}>{siteNames[id]}</button>
        )}
      </div>}
      {site === 'stardb' && <p>
        <a href="https://stardb.gg/ko/account" target="_blank" rel="noopener noreferrer"
          referrerPolicy="no-referrer" aria-label="StarDB 계정 (새 탭)">StarDB 계정 ↗</a>의
        ‘UIGF Export (pulls only)’로 받은 최신 UIGF 4.1 JSON을 선택하세요.
      </p>}
      {site === 'rngmoe' && <p>
        <a href="https://zzz.rng.moe/en/settings" target="_blank" rel="noopener noreferrer"
          referrerPolicy="no-referrer" aria-label="rng.moe 설정 (새 탭)">rng.moe 설정 ↗</a>에서 받은 최신 전체 백업 JSON을 선택하세요.
        {' '}{exporting ? '추가할 기록이 있으면 공개 배너 설정을 조회합니다.' : '선택한 계정의 신호 기록만 가져옵니다.'}
      </p>}
      {!site && <p>WuWa Tracker의 <a href="https://wuwatracker.com/ko/settings?category=data" target="_blank"
        rel="noopener noreferrer" referrerPolicy="no-referrer" aria-label="데이터 설정 (새 탭)">데이터 설정 ↗</a>에서
        ‘튜닝 기록 내보내기’로 받은 최신 JSON을 선택하세요.</p>}
      <input key={site} type="file" hidden ref={input} accept=".json,application/json" onChange={event => {
        const file = event.target.files?.[0];
        event.target.value = '';
        if (file) void compare(file);
      }}/>
      <button className="transfer-file" disabled={saving} onClick={() => input.current?.click()}>
        {result ? '다른 JSON 선택' : 'JSON 선택'} <small>최대 16 MiB</small>
      </button>
    </>}
    <div className="transfer-feedback" role="status">
      {result?.stage === 'checking' && '기록을 비교하고 있어요…'}
      {saving && '호스트에 저장하고 있어요…'}
      {saved && <b>새 기록 {result.inserted.toLocaleString('ko-KR')}건을 호스트에 저장했어요.</b>}
      {result?.stage === 'error' && <p className="transfer-warning">{result.message}</p>}
      {needsServer && <p>파일에 서버 정보가 없어요. <strong>{account.server}</strong> 서버에서 뽑은 기록인가요?</p>}
      {summary && !needsServer && <>
        <dl>
          <div><dt>{submission ? '제출 후보' : '신규'}</dt><dd>{additions?.toLocaleString('ko-KR')}</dd></div>
          <div><dt>중복</dt><dd>{('duplicates' in summary ? summary.duplicates : summary.matched).toLocaleString('ko-KR')}</dd></div>
          <div><dt>보류</dt><dd>{summary.held.toLocaleString('ko-KR')}</dd></div>
        </dl>
        {!!summary.time_shifted && <p>중복 중 {summary.time_shifted.toLocaleString('ko-KR')}건은 시각이 8시간 달라
          {' '}{exporting ? '백업' : '호스트'}의 기존 시각을 유지합니다.</p>}
        {!!summary.renumbered && <p>복원 파일에서 배너 회차를 대조해 기존 기록 {summary.renumbered.toLocaleString('ko-KR')}건의 순번을 조정했습니다.</p>}
        {held
          ? <p className="transfer-warning">{summary.reasons.map(key => reasons[key]).join(' ') || '기록을 확인할 수 없어요.'}
            {' '}{submission && ready ? '보류분을 제외한 후보만 담습니다.' : '전체 작업을 보류합니다.'}</p>
          : !additions && <p>{submission ? 'StarDB에 제출할 새 기록이 없어요.'
            : exporting ? '백업에 보충할 기록이 없어요.' : '호스트에 추가할 기록이 없어요.'}</p>}
      </>}
    </div>
    {submission && <div className="transfer-notice">
      <strong>제출한 계정 ID와 기록이 공개될 수 있습니다.</strong>
      <p>StarDB에 같은 계정을 연결한 뒤 <a href="https://stardb.gg/ko/zzz/rngmoe-import"
        target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer"
        aria-label="StarDB 제출 화면 (새 탭)">제출 화면 ↗</a>에서
        {' '}<b>HomeworkHelperServer</b> 프로필을 선택하세요. 이 파일은 rng.moe 복원에는 사용할 수 없습니다.</p>
    </div>}
    {exporting && site === 'rngmoe' && <div className="transfer-notice">
      <strong>복원 시 모든 프로필과 설정이 교체됩니다.</strong>
      <p>백업 이후 추가한 기록이 사라질 수 있습니다. 원본 백업은 따로 보관하세요.</p>
    </div>}
    {exporting && !site && <small>다운로드한 파일은 데이터 설정의 ‘튜닝 기록 가져오기’에서 직접 적용하세요.
      {' '}<a href="https://wuwatracker.com/ko/import" target="_blank" rel="noopener noreferrer"
        referrerPolicy="no-referrer" aria-label="게임 기록 등록 (새 탭)">게임 기록 등록 ↗</a></small>}
    <div className="transfer-actions">
      <button disabled={saving} onClick={dismiss}>{saved ? '기록 보기' : exporting ? '닫기' : '취소'}</button>
      {needsServer && preview
        ? <button className="primary" onClick={() => compare(preview.source, true)}>네, {account.server} 서버입니다</button>
        : !saved && <button className="primary" disabled={!ready} onClick={apply}>
          {submission ? 'RNG 제출 파일 다운로드' : exporting ? '복원 파일 다운로드' : '호스트에 저장'}
        </button>}
    </div>
  </dialog>;
}
