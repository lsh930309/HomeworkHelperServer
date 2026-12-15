import React from 'react';
import type { GachaAccount } from './gachaHistory';

const actions = [
  { direction: 'export', label: 'WuWa Tracker 복원 파일 만들기', arrow: 'M12 15V3 M7 8l5-5 5 5' },
  { direction: 'import', label: 'WuWa Tracker 백업을 호스트에 가져오기', arrow: 'M12 3v12 M7 10l5 5 5-5' },
] as const;
type Direction = typeof actions[number]['direction'];
type Props = { account: GachaAccount; onImported: () => void };
type Summary = { total: number; held: number; reasons: string[] };
type ImportSummary = Summary & { new: number; duplicates: number };
type ExportSummary = Summary & { ready: number; matched: number };
type Result =
  | { stage: 'checking' | 'saving' }
  | { stage: 'error'; message: string }
  | { stage: 'saved'; inserted: number }
  | { stage: 'preview'; source: string; confirmed: boolean; summary: ImportSummary }
  | { stage: 'export'; source: string; confirmed: boolean; summary: ExportSummary; backup: string | null };

const reasons: Record<string, string> = {
  conflict: '같은 시각의 뽑기 기록이 서로 달라요.',
  incomplete_group: '일부만 남은 뽑기 묶음이 있어요.',
  missing_timezone: '획득 시각의 시간대가 없어요.',
  missing_item: '품목 ID가 없는 기록이 있어요.',
  invalid_id: '품목 번호를 확인할 수 없어요.',
  invalid_count: '획득 수량을 확인할 수 없어요.',
  unknown_banner: '배너 종류를 확인할 수 없어요.',
  unknown_item: '품목 이름이나 등급을 확인할 수 없어요.',
  precision_loss: '획득 시각을 초 단위로 보존할 수 없어요.',
  wuwa_order: '뽑기 순서나 파일 정렬 순서를 확인할 수 없어요.',
};

export async function postTransfer(action: 'preview' | 'import' | 'export', account: GachaAccount,
  backup: string, confirmServer: boolean, signal: AbortSignal, expected?: ImportSummary) {
  const response = await fetch('/api/gacha-history/wuwatracker/' + action, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal, cache: 'no-store',
    redirect: 'error',
    body: JSON.stringify({ server: account.server, uid_masked: account.uid_masked,
      backup, confirm_server: confirmServer, expected }),
  });
  if (!response.ok) throw response.status;
  return response.json();
}

function downloadBackup(backup: string) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([backup], { type: 'application/json' }));
  link.download = 'restored-wuwatracker-pulls.json';
  try {
    link.click();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
}

export default function WuWaTransfer({ account, onImported }: Props) {
  const [direction, setDirection] = React.useState<Direction | null>(null);
  return <>
    {actions.map(({ direction, label, arrow }) =>
      <button className="transfer-open" key={direction} title={label} aria-label={label}
        aria-haspopup="dialog" onClick={() => setDirection(direction)}>
        <svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true" fill="none"
          stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d={arrow}/><path d="M3 15v4a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-4"/>
        </svg>
      </button>
    )}
    {direction && <TransferDialog account={account} direction={direction}
      onDismiss={() => setDirection(null)} onImported={onImported}/>}
  </>;
}

export function TransferDialog({ account, direction, onDismiss, onImported }: Props & {
  direction: Direction; onDismiss: () => void;
}) {
  const dialog = React.useRef<HTMLDialogElement>(null);
  const input = React.useRef<HTMLInputElement>(null);
  const pending = React.useRef<AbortController | null>(null);
  const [result, setResult] = React.useState<Result | null>(null);
  const exporting = direction === 'export';
  const saving = result?.stage === 'saving';
  const saved = result?.stage === 'saved';
  const preview = result?.stage === 'preview' || result?.stage === 'export' ? result : null;
  const summary = preview?.summary;
  const additions = summary && ('new' in summary ? summary.new : summary.ready);
  const needsServer = summary?.reasons.includes('server_unconfirmed');
  const ready = summary && !summary.reasons.length && !summary.held && additions
    && (preview?.stage === 'preview' || !!preview?.backup);

  React.useEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => {
      pending.current?.abort();
      pending.current = null;
      modal.close();
    };
  }, []);

  function dismiss() {
    if (saving) return;
    pending.current?.abort();
    pending.current = null;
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
        downloadBackup(preview.backup);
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
        setResult({ stage: 'error', message: '16 MiB 이하의 튜닝 기록 JSON을 선택하세요.' });
        return;
      }
      const source = typeof file === 'string' ? file
        : new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      request.signal.throwIfAborted();
      const action = expected ? 'import' : exporting ? 'export' : 'preview';
      const body = await postTransfer(action, account, source, confirmed, request.signal, expected);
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
        : status === 422 ? '선택한 계정과 서버, 튜닝 기록 파일 형식을 확인하세요.'
        : expected ? '저장 결과를 확인할 수 없어요. 새로고침 후 기록을 먼저 확인하세요.'
        : request.signal.aborted ? '비교 시간이 초과됐어요. 호스트 연결을 확인하고 다시 시도하세요.'
        : '파일을 대조하지 못했어요. UTF-8 JSON과 호스트 연결을 확인하세요.';
      setResult({ stage: 'error', message });
    } finally {
      window.clearTimeout(timeout);
      if (pending.current === request) pending.current = null;
    }
  }

  return <dialog className="wuwa-transfer" ref={dialog} aria-labelledby="transfer-title"
    onCancel={event => { event.preventDefault(); dismiss(); }}>
    <div className="transfer-heading">
      <small>WuWa Tracker · {account.server} · {account.uid_masked}</small>
      <h2 id="transfer-title">{exporting ? '복원 파일 만들기' : '호스트로 기록 가져오기'}</h2>
    </div>
    {!saved && <>
      <p>WuWa Tracker의 <a href="https://wuwatracker.com/ko/settings?category=data" target="_blank"
        rel="noopener noreferrer" referrerPolicy="no-referrer" aria-label="데이터 설정 (새 탭)">데이터 설정 ↗</a>에서
        ‘튜닝 기록 내보내기’로 받은 최신 JSON을 선택하세요.</p>
      <input type="file" hidden ref={input} accept=".json,application/json" onChange={event => {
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
          <div><dt>신규</dt><dd>{additions?.toLocaleString('ko-KR')}</dd></div>
          <div><dt>중복</dt><dd>{('duplicates' in summary ? summary.duplicates : summary.matched).toLocaleString('ko-KR')}</dd></div>
          <div><dt>보류</dt><dd>{summary.held.toLocaleString('ko-KR')}</dd></div>
        </dl>
        {summary.reasons.length > 0 || summary.held > 0
          ? <p className="transfer-warning">{summary.reasons.map(key => reasons[key]).join(' ') || '기록을 확인할 수 없어요.'} 전체 작업을 보류합니다.</p>
          : !additions && <p>{exporting ? '백업에 보충할 기록이 없어요.' : '호스트에 추가할 기록이 없어요.'}</p>}
      </>}
    </div>
    {exporting && <small>다운로드한 파일은 데이터 설정의 ‘튜닝 기록 가져오기’에서 직접 적용하세요.
      {' '}<a href="https://wuwatracker.com/ko/import" target="_blank" rel="noopener noreferrer"
        referrerPolicy="no-referrer" aria-label="게임 기록 등록 (새 탭)">게임 기록 등록 ↗</a></small>}
    <div className="transfer-actions">
      <button disabled={saving} onClick={dismiss}>{saved ? '기록 보기' : exporting ? '닫기' : '취소'}</button>
      {needsServer && preview
        ? <button className="primary" onClick={() => compare(preview.source, true)}>네, {account.server} 서버입니다</button>
        : !saved && <button className="primary" disabled={!ready} onClick={apply}>
          {exporting ? '복원 파일 다운로드' : '호스트에 저장'}
        </button>}
    </div>
  </dialog>;
}
