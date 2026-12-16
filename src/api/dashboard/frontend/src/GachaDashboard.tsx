import React from 'react';
import GachaTransfer, { ExiliumTransfer, ZzzTransfer } from './GachaTransfer';
import { catalogArt, gameLogo, itemArt, watchCatalog, withItemNames } from './gachaArt';
import {
  autoCollectStatus, buildHistory, currencyNames, filterHistory, gachaTargetPayload, gachaTargetServers, gameNames, isGachaTargetGame,
  matchesPool, periodRange, selectionStats, summarize, type GachaTargetGame,
  type Banner, type GachaAccount, type GachaFilters, type GachaPeriod, type Luck, type Milestone, type Pull,
} from './gachaHistory';
import './gacha.css';

const periods: [GachaPeriod, string][] = [
  ['7d', '최근 7일'], ['30d', '최근 30일'], ['month', '이번 달'], ['all', '전체 기간'],
];
const all: GachaFilters = { period: 'all', pool: '', rank: '', search: '' };
const pageSize = 10;
const count = (n: number) => n.toLocaleString('ko-KR');
const item = (r: Pull) => r.name || r.item_id || '품목 미상';
const stamp = (time: string) => time.slice(0, 19).replace('T', ' ').replace(/-/g, '.');
const day = (r: Pull) => stamp(r.time).slice(0, 10);
const grade = (label: string) => {
  if (label === '5성' || label === 'S급') return 'rare';
  if (label === '4성' || label === 'A급') return 'epic';
  if (label === '3성' || label === 'B급') return 'common';
  return 'unknown';
};

// 이력을 읽은 뒤 등록 그림이 사라졌거나 손상됐으면 번들 그림을 사용한다.
function imageFallback(primary: string, fallback?: string) {
  if (!fallback || fallback === primary) return;
  return ({ currentTarget }: React.SyntheticEvent<HTMLImageElement>) => {
    if (currentTarget.getAttribute('src') === primary) currentTarget.src = fallback;
  };
}

function catalogIcon(game: string, row: Pull) {
  if (row.catalogItem && row.catalogItem.icon !== false) return catalogArt(game, row.item_id);
}

function Portrait({ game, row, children }: { game: string; row: Pull; children?: React.ReactNode }) {
  const bundled = itemArt(game, row.item_id);
  const src = catalogIcon(game, row) ?? bundled;
  return src ? <img key={src} className="portrait" src={src} alt="" loading="lazy" decoding="async"
    onError={imageFallback(src, bundled)}/> : children;
}

const tones = { early: '비틱', middle: '확률업', late: '천장급 · 천장' };
const outcomes = { win: '반천장 성공', loss: '픽뚫', guaranteed: '확천', unknown: '픽업 판정 미확인' };

function WinIcon() {
  return <svg className="pity-win" viewBox="0 0 24 24" role="img" aria-label={outcomes.win} fill="currentColor">
    <path d="M2 6.5 8 11l4-8 4 8 6-4.5-2.2 10h-15.6Z"/>
    <path d="M5 18.5h14V21H5z"/>
  </svg>;
}

function ItemName({ row, showCopy = true }: { row: Pull; showCopy?: boolean }) {
  const win = row.pity?.result === 'win'
    && (row.group === 'character' || (row.group === 'standard' && row.catalogItem?.kind === 'character'));
  return <span>
    <b className={win ? 'item-name character-win' : 'item-name'}>{item(row)}</b>
    {showCopy && row.copy && <span className="copy">{row.copy}</span>}
  </span>;
}

function PullCount({ row, detail }: { row: Pull; detail?: boolean }) {
  if (!row.pity) return null;
  const { count: pulls, tone, result } = row.pity;
  const label = pulls === null ? '횟수 미상' : count(pulls) + '회';
  const hint = [label, row.pity.label, result && outcomes[result]].filter(Boolean).join(' · ');
  if (detail) return <>
    <span className={'stack-badge ' + (tone ?? 'partial')}>
      {label}{row.pity.label && ' · ' + row.pity.label}
    </span>
    <span className={'outcome-badge ' + (result ?? 'none')}>
      {result === 'win' ? <><WinIcon/>반천</> : result ? outcomes[result] : '픽업 경쟁 없음'}
    </span>
  </>;
  return <span className="pull-count" title={hint}>
    <span className={'pity ' + (tone ?? 'partial')}>{label}</span>
    {result === 'win' && <WinIcon/>}
    {result === 'loss' && <span className="miss">{outcomes.loss}</span>}
    {result === 'guaranteed' && <span className="guarantee">{outcomes.guaranteed}</span>}
  </span>;
}

type BannerCard = Banner & { latest: Pull };

function Stack({ banner: b, active }: { banner: BannerCard; active: boolean }) {
  return <span className="bottom">
    {b.after === null || !b.cap ? <span className="interval">{b.reason}</span> : <>
      <span className="stack">
        <span>스택 <b>{count(b.after)}</b> / {b.cap}</span>
        <span>{b.latest.rankLabel}까지 최대 {b.cap - b.after}회</span>
      </span>
      <progress aria-hidden="true" value={b.after} max={b.cap}/>
    </>}
    <span className="next">{b.next}</span>
    <span className="pick">{active ? '선택 해제' : '유형 선택'}</span>
  </span>;
}

// 화면 밖 배너의 대형 원본은 카드가 보이기 시작할 때 한 번만 요청한다.
function Artwork({ src, fallback, hero, first, active }: {
  src: string; fallback?: string; hero: boolean; first: boolean; active: boolean;
}) {
  const priority = first || active;
  const frame = React.useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = React.useState(priority || typeof IntersectionObserver === 'undefined');
  const [phase, setPhase] = React.useState<'initial' | 'waiting' | 'retry' | 'failed'>('initial');
  React.useEffect(() => {
    if (visible || !frame.current) return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) setVisible(true);
    });
    observer.observe(frame.current);
    return () => observer.disconnect();
  }, [visible]);
  // 오류 동안 대체 그림을 표시하고 동일 품목이 남아 있을 때만 원본을 한 번 더 시도한다.
  React.useEffect(() => {
    if (phase !== 'waiting') return;
    const timer = window.setTimeout(() => setPhase('retry'), 1000);
    return () => window.clearTimeout(timer);
  }, [phase]);
  // 장기 장애가 끝난 뒤 카드를 다시 선택한 경우에도 원본으로 복귀할 기회를 준다.
  React.useEffect(() => {
    if (active) setPhase(current => current === 'failed' ? 'initial' : current);
  }, [active]);
  const primary = phase === 'initial' || phase === 'retry';
  const url = primary ? src : fallback;
  return <span ref={frame} className={'vista artwork ' + (hero ? 'illustration' : 'icon')} aria-hidden="true">
    {(priority || visible) && url && <img key={url} src={url} alt="" decoding="async" loading={priority ? 'eager' : 'lazy'}
      {...{ fetchpriority: priority ? 'high' : 'auto' }}
      onError={primary ? () => setPhase(phase === 'initial' ? 'waiting' : 'failed') : undefined}/>}
  </span>;
}

function BannerArt({ game, row, index, active = true }: { game: string; row: Pull; index: number; active?: boolean }) {
  const bundledHero = itemArt(game, row.item_id, 'hero');
  const bundledIcon = itemArt(game, row.item_id);
  const hero = (row.catalogItem?.hero ? catalogArt(game, row.item_id, 'hero') : undefined) ?? bundledHero;
  const icon = catalogIcon(game, row) ?? bundledIcon;
  const src = hero ?? icon;
  const fallback = [bundledHero, bundledIcon, icon].find(url => url && url !== src);
  if (src) return <Artwork key={src} src={src} fallback={fallback} hero={!!hero} first={index === 0} active={active}/>;

  const color = 'gacha-color-' + index;
  const fog = 'gacha-fog-' + index;
  const fill = 'url(#' + color + ')';
  const motif = index % 3;
  return <svg aria-hidden="true" viewBox="0 0 220 190" className="vista">
    <defs>
      <linearGradient id={color} x2=".7" y2="1">
        <stop stopColor="#fff1b7"/><stop offset=".43" stopColor="currentColor"/><stop offset="1" stopColor="#13202a"/>
      </linearGradient>
      <linearGradient id={fog}>
        <stop stopColor="currentColor" stopOpacity="0"/><stop offset="1" stopColor="currentColor" stopOpacity=".54"/>
      </linearGradient>
    </defs>
    <g fill="#ffe8b3" opacity=".8">
      {Array.from({ length: 36 }, (_, i) => <circle key={i} cx={(i * 53 + 11 + index * 17) % 206}
        cy={(i * i * 47 + 7 * i + 3 * index) % 183} r={i % 4 ? .52 : 1}/>)}
    </g>
    <g transform="translate(118 90)" stroke="#ffebbc" strokeWidth=".75" fill="none">
      <circle r="96" opacity=".32"/><circle r="75" strokeDasharray="1 4"/><circle r="67" opacity=".5"/>
      <path d="M-90 0H90 M0-90V90" opacity=".38"/>
      <g transform={'rotate(' + (index * 37 + 13) + ')'}>
        <rect x="-44" y="-44" width="88" height="88" transform="rotate(45)" opacity=".5"/>
        <circle r="55" strokeDasharray="62 5 3 5 3 5"/>
        {Array.from({ length: 12 }, (_, i) => <path key={i} d="M0-57V-61 M0-65L2-68 0-71-2-68Z"
          transform={'rotate(' + i * 30 + ')'} fill="#fff2bd"/>)}
      </g>
      <circle r="50" fill="#0c121b" fillOpacity=".36"/>
      {motif === 0 && <>
        {Array.from({ length: 8 }, (_, i) => <g key={i} transform={'rotate(' + i * 45 + ')'}>
          <path d="M0-40Q22-12 0-1Q-22-12 0-40" fill={fill}/><path d="M0-30L0-5 M10-24L5-12"/>
        </g>)}
        <circle r="10" fill="#12373b"/><path d="M0-9 2-2 9 0 2 2 0 9-2 2-9 0-2-2Z" fill="#ffedbe"/>
      </>}
      {motif === 1 && <g transform="rotate(-23)">
        <circle r="28" fill={fill}/><ellipse rx="28" ry="12"/><ellipse rx="12" ry="28"/>
        <ellipse rx="47" ry="8" fill="#251726" fillOpacity=".55"/><path d="M0-39 11 0 0 39-11 0Z" fill={fill}/>
        <path d="M0-39V0H11ZM0 39V0H-11Z" fill="#ffe8b7"/><rect x="-4" y="-4" width="8" height="8" transform="rotate(45)" fill="#fff2d8"/>
      </g>}
      {motif === 2 && <>
        <g transform="rotate(-22)"><path d="M0-35A35 35 0 1 0 26 23A33 33 0 0 1 0-35" fill={fill}/><path d="M0-35Q-38-5 26 23"/></g>
        <path d="M8-24 Q8-4 27-4 Q8-4 8 16 Q8-4-11-4 Q8-4 8-24" fill="#ffedbe"/><circle cx="31" cy="-23" r="4" fill={fill}/>
      </>}
    </g>
    <path d="M0 173 33 149 49 158 65 151 110 166 135 149 143 151 168 126 180 131 204 107 220 114V190H0Z" fill={'url(#' + fog + ')'}/>
    <path d="M10 190 72 165 107 179 135 164 149 169 191 142 201 145 220 136V190Z" fill="#090f18" opacity=".44"/>
    <path d="M0 183 Q95 184 177 153T240 130 M0 186 Q128 187 220 142" fill="none" stroke={'url(#' + fog + ')'}/>
  </svg>;
}

export type GachaSelection = Partial<Pick<GachaAccount, 'game' | 'server' | 'uid_masked'>>;
type DashboardProps = {
  accounts: GachaAccount[];
  initialAccount: GachaSelection;
  refresh: (account?: GachaSelection) => void;
  reload: (signal: AbortSignal, accept: (updated: GachaAccount[]) => void) => Promise<void>;
};

// 소녀전선2 자동 수집은 호스트에 전용 CA를 신뢰 등록해야 동작한다. 사용자가 버튼을 눌러 확인 대화상자에서
// 확정할 때만 호스트가 ensure_trusted를 실행한다. 자동 경로(스케줄러·시작)에서는 호출하지 않는다.
type TrustStage = 'confirm' | 'working' | 'declined' | 'unsupported' | 'error';

function ShieldCheckIcon() {
  return <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 3 5 6v5c0 4.5 3 7.5 7 9 4-1.5 7-4.5 7-9V6l-7-3Z"/><path d="m9 12 2 2 4-4"/>
  </svg>;
}

function Gfl2TrustButton({ account, onTrusted }: { account: GachaAccount; onTrusted: () => void }) {
  const dialog = React.useRef<HTMLDialogElement>(null);
  const pending = React.useRef<AbortController | null>(null);
  const [stage, setStage] = React.useState<TrustStage | null>(null);
  const open = stage !== null;
  const busy = stage === 'working';

  React.useEffect(() => () => pending.current?.abort(), []);
  // 계정을 바꾸면 열린 대화상자를 정리한다.
  React.useEffect(() => () => { pending.current?.abort(); pending.current = null; setStage(null); },
    [account.server, account.uid_masked]);
  React.useLayoutEffect(() => {
    const modal = dialog.current;
    if (!modal) return;
    modal.showModal();
    return () => modal.close();
  }, [open]);

  // 외부 쓰기(CA 신뢰 등록)는 사용자가 '등록하고 켜기'를 눌렀을 때만 한 번 시작한다.
  async function confirm() {
    if (pending.current) return;
    const operation = pending.current = new AbortController();
    setStage('working');
    try {
      const response = await fetch('/api/gacha-history/gfl2/trust-capture', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: '{}', cache: 'no-store', redirect: 'error', signal: operation.signal,
      });
      if (!response.ok) throw new Error();
      const body = await response.json();
      if (operation.signal.aborted) return;
      if (body.trusted) {
        setStage(null);
        onTrusted();
      } else {
        setStage(body.supported === false ? 'unsupported' : 'declined');
      }
    } catch {
      if (!operation.signal.aborted) setStage('error');
    } finally {
      if (pending.current === operation) pending.current = null;
    }
  }

  const dismiss = () => { if (!busy) setStage(null); };
  const heading = stage === 'confirm' ? '보안 인증서를 등록할까요'
    : stage === 'working' ? '인증서를 등록하고 있습니다'
    : stage === 'unsupported' ? '이 호스트에서는 사용할 수 없습니다'
    : stage === 'declined' ? '등록을 완료하지 못했습니다'
    : '등록 요청을 보내지 못했습니다';

  return <>
    <button className="trust-enable" aria-haspopup="dialog" onClick={() => setStage('confirm')}>
      <ShieldCheckIcon/>자동 수집 켜기
    </button>
    {stage && <dialog className="gacha-transfer" ref={dialog} aria-labelledby="trust-title"
      onCancel={event => { event.preventDefault(); dismiss(); }}>
      <div className="transfer-heading">
        <small>소녀전선2 · {account.server} · {account.uid_masked}</small>
        <h2 id="trust-title">{heading}</h2>
      </div>
      <div className="transfer-feedback" role="status">
        {stage === 'confirm' && <p>소녀전선2 발주 기록을 읽으려면 이 PC에 전용 인증서를 등록해야 합니다.
          {' '}등록하면 Windows 확인창이 한 번 뜹니다.</p>}
        {stage === 'working' && <p>Windows 확인창에서 인증서 등록을 허용해 주세요.</p>}
        {stage === 'unsupported' && <p className="transfer-warning">전용 인증서 등록은 Windows 호스트에서만 사용할 수 있습니다.</p>}
        {stage === 'declined' && <p className="transfer-warning">Windows 확인창에서 등록을 취소했거나 완료하지 못했습니다.
          {' '}다시 등록할 수 있습니다.</p>}
        {stage === 'error' && <p className="transfer-warning">호스트 연결을 확인한 뒤 다시 시도해 주세요.</p>}
      </div>
      {!busy && <div className="transfer-actions">
        <button onClick={dismiss}>{stage === 'confirm' ? '취소' : '닫기'}</button>
        {stage === 'confirm' && <button className="primary" onClick={() => void confirm()}>등록하고 켜기</button>}
        {(stage === 'declined' || stage === 'error') &&
          <button className="primary" onClick={() => void confirm()}>다시 시도</button>}
      </div>}
    </dialog>}
  </>;
}

type TargetStage = 'edit' | 'saving' | 'confirm-off' | 'error';

function TargetIcon() {
  return <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 11-7.4"/><path d="M19 15v6M16 18h6"/>
  </svg>;
}

// 게임별 자동 수집 대상(서버·UID)을 호스트 설정에 등록·변경·해제한다. 호스트가 대상의 유일한 권위이며,
// 화면은 저장이 끝난 뒤 다시 읽은 목록으로만 결과를 보여 준다.
function GachaTargetButton({ game, current, onChanged }: {
  game: GachaTargetGame;
  current: GachaAccount | undefined;
  onChanged: (server: string | null, signal: AbortSignal) => Promise<void>;
}) {
  const dialog = React.useRef<HTMLDialogElement>(null);
  const pending = React.useRef<AbortController | null>(null);
  const choices = gachaTargetServers[game];
  const initialServer = current?.server ?? choices?.[0][0] ?? 'haoplay-kr';
  const [stage, setStage] = React.useState<TargetStage | null>(null);
  const [server, setServer] = React.useState(initialServer);
  const [uid, setUid] = React.useState('');
  const [error, setError] = React.useState('');
  const open = stage !== null;
  const busy = stage === 'saving';
  const payload = gachaTargetPayload(game, server, uid);

  React.useEffect(() => () => pending.current?.abort(), []);
  React.useLayoutEffect(() => {
    const modal = dialog.current;
    if (!modal) return;
    modal.showModal();
    return () => modal.close();
  }, [open]);

  function start() {
    setServer(initialServer);
    setUid('');
    setError('');
    setStage('edit');
  }

  // 등록은 {game, server, uid}, 해제는 {game}만 보낸다. 응답의 enabled가 요청과 같아야 성공이다.
  async function save(body: { game: string; server?: string; uid?: string }, back: TargetStage) {
    if (pending.current) return;
    const operation = pending.current = new AbortController();
    setStage('saving');
    try {
      const response = await fetch('/api/gacha-history/target', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body), cache: 'no-store', redirect: 'error', signal: operation.signal,
      });
      const result = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(response.status === 422 && typeof result?.detail === 'string'
          ? result.detail : '호스트 연결을 확인한 뒤 다시 시도해 주세요.');
      }
      if (result?.enabled !== (body.uid !== undefined)) throw new Error('호스트가 변경을 확인하지 않았습니다.');
      await onChanged(body.server ?? null, operation.signal);
      if (!operation.signal.aborted) setStage(null);
    } catch (e) {
      if (operation.signal.aborted) return;
      setError(e instanceof Error && e.message ? e.message : '호스트 연결을 확인한 뒤 다시 시도해 주세요.');
      setStage(back === 'confirm-off' ? 'error' : 'edit');
    } finally {
      if (pending.current === operation) pending.current = null;
    }
  }

  const dismiss = () => { if (!busy) setStage(null); };
  const heading = stage === 'confirm-off' || stage === 'error' ? '자동 수집을 해제할까요'
    : current ? '수집 대상 변경' : '수집 대상 등록';

  return <>
    <button className="transfer-target" aria-haspopup="dialog" onClick={start}>
      <TargetIcon/>{current ? '수집 대상' : '수집 대상 등록'}
    </button>
    {stage && <dialog className="gacha-transfer" ref={dialog} aria-labelledby="target-title"
      onCancel={event => { event.preventDefault(); dismiss(); }}>
      <div className="transfer-heading">
        <small>{gameNames[game]}{current && <> · 현재 {current.server} · {current.uid_masked}</>}</small>
        <h2 id="target-title">{heading}</h2>
      </div>
      {stage === 'edit' && <form id="target-form" className="target-form"
        onSubmit={event => { event.preventDefault(); if (payload) void save(payload, 'edit'); }}>
        <label>서버
          {choices
            ? <select value={server} disabled={busy} onChange={e => setServer(e.target.value)}>
                {choices.map(([code, label]) => <option key={code} value={code}>{label} ({code})</option>)}
              </select>
            : <input value={server} disabled={busy} required pattern="[A-Za-z0-9_\-]+" autoComplete="off"
                spellCheck={false} placeholder="haoplay-kr" onChange={e => setServer(e.target.value)}/>}
        </label>
        <label>UID
          <input value={uid} disabled={busy} required inputMode="numeric" pattern="[0-9]*" autoComplete="off"
            placeholder="게임 안에 표시된 숫자 UID" onChange={e => setUid(e.target.value)}/>
        </label>
      </form>}
      <div className="transfer-feedback" role="status">
        {stage === 'edit' && <p>게임을 실행하면 호스트가 이 계정의 기록을 자동으로 모읍니다.
          {current && ' 새로 등록하면 기존 대상을 대신합니다.'}</p>}
        {stage === 'saving' && <p>호스트에 저장하고 있습니다.</p>}
        {stage === 'confirm-off' && <p>이 게임의 자동 수집을 멈춥니다. 지금까지 모은 기록은 그대로 보존됩니다.</p>}
        {error && stage !== 'saving' && stage !== 'confirm-off' && <p className="transfer-warning">{error}</p>}
      </div>
      {!busy && <div className="transfer-actions">
        {stage === 'edit' && current && <button className="target-off" onClick={() => { setError(''); setStage('confirm-off'); }}>
          수집 해제</button>}
        <button onClick={stage === 'error' ? () => { setError(''); setStage('edit'); } : dismiss}>
          {stage === 'error' ? '돌아가기' : '취소'}</button>
        {stage === 'edit' && <button className="primary" type="submit" form="target-form" disabled={!payload}>
          {current ? '변경' : '등록'}</button>}
        {(stage === 'confirm-off' || stage === 'error') &&
          <button className="primary" onClick={() => void save({ game }, 'confirm-off')}>
            {stage === 'error' ? '다시 시도' : '해제'}</button>}
      </div>}
    </dialog>}
  </>;
}

export default function GachaDashboard({ accounts, initialAccount, refresh, reload }: DashboardProps) {
  // 자동 수집을 등록할 수 있는 게임은 기록이 없어도 탭을 보여 첫 등록을 시작할 수 있게 한다.
  const games = (Object.keys(gameNames) as GachaAccount['game'][])
    .filter(game => isGachaTargetGame(game) || accounts.some(a => a.game === game));
  // 처음 열 계정의 우선순위는 유지하고 탭만 메인 창처럼 표시 이름 순으로 나열한다.
  const tabs = [...games].sort((a, b) => gameNames[a].localeCompare(gameNames[b], 'ko') || a.localeCompare(b));
  const preferred = (game: string) => {
    const choices = accounts.filter(a => a.game === game);
    return choices.find(a => a.collection_enabled && a.records.length)
      ?? choices.find(a => a.records.length) ?? choices[0];
  };
  const [selection, select] = React.useState<GachaSelection>(initialAccount);
  const { game, server, uid_masked } = selection;
  const first = games.find(key => accounts.some(a => a.game === key && a.records.length));
  const activeGame = game && games.includes(game) ? game : first ?? accounts[0]?.game ?? 'gfl2';
  const account = accounts.find(a => a.game === activeGame && a.server === server && a.uid_masked === uid_masked)
    ?? preferred(activeGame);
  const accountIndex = account ? accounts.indexOf(account) : -1;
  const onSynced: React.ComponentProps<typeof ExiliumTransfer>['onSynced'] = async (receipt, signal) => {
    try {
      await reload(signal, updated => {
        const stored = updated.find(a => a.game === activeGame && a.server === receipt.server
          && a.uid_masked === receipt.uid_masked);
        // 젠존제 중복 건수에는 같은 입력의 반복 행도 포함된다.
        const existing = account?.game === 'zzz' ? account.records.length : receipt.matched;
        if (!stored || stored.records.length < receipt.changed + existing) throw new Error();
        select({ game: activeGame, server: stored.server, uid_masked: stored.uid_masked });
      });
    } catch {
      throw new Error('저장 결과를 다시 확인하지 못했어요. 새로고침으로 호스트 기록을 먼저 확인하세요.');
    }
  };
  // 등록이면 다시 읽은 목록에서 새 대상을 선택하고, 해제면 보던 계정을 유지한다.
  const onTargetChanged = (target: string | null, signal: AbortSignal) => reload(signal, updated => {
    const stored = updated.find(a => a.game === activeGame && a.collection_enabled);
    if (target === null) {
      if (stored) throw new Error('해제 결과를 다시 확인하지 못했어요. 새로고침으로 확인하세요.');
      return;
    }
    if (stored?.server !== target) throw new Error('등록 결과를 다시 확인하지 못했어요. 새로고침으로 확인하세요.');
    select({ game: activeGame, server: stored.server, uid_masked: stored.uid_masked });
  });
  const refreshButton = <button className="reload" onClick={() => refresh(account ?? { game: activeGame })} title="호스트에 저장된 기록 다시 읽기">
    <svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6">
      <path d="M3 3V8H8 M3 8A7 7 0 1 1 4 14"/>
    </svg>새로고침
  </button>;

  return <main className="gacha">
    <header className="top">
      <div className="wrap bar">
        <h1>
          <svg aria-hidden="true" viewBox="0 0 42 42" width="38" height="38" fill="none" stroke="currentColor">
            <circle cx="21" cy="21" r="15"/><path d="M21 1 36 21 21 41 6 21Z M1 21H41 M21 5V37"/>
            <path d="M21 9Q21 21 32 21Q21 21 21 33Q21 21 10 21Q21 21 21 9" fill="currentColor"/>
          </svg>가챠 기록
        </h1>
        <div className="games" role="group" aria-label="게임">
          {tabs.map(game => {
            const logo = gameLogo(game);
            // 로고가 있는 게임은 아이콘만 보이고 이름은 접근 가능한 이름과 툴팁으로 남긴다.
            return <button key={game} aria-pressed={activeGame === game} aria-label={gameNames[game]} title={gameNames[game]}
              onClick={() => { if (game !== activeGame) select({ game }); }}>
              {logo ? <img className={'game-logo ' + game} src={logo} alt=""/> : gameNames[game]}
            </button>;
          })}
        </div>
        <div className="owner">
          <label>계정 <select disabled={!account} value={accountIndex} onChange={e => {
            const { game, server, uid_masked } = accounts[Number(e.target.value)];
            select({ game, server, uid_masked });
          }}>
            {!account && <option value={-1}>등록된 계정 없음</option>}
            {accounts.map((a, i) => a.game === activeGame &&
              <option key={i} value={i}>{a.server} · {a.uid_masked}</option>)}
          </select></label>
          {isGachaTargetGame(activeGame) && <GachaTargetButton key={activeGame} game={activeGame}
            current={accounts.find(a => a.game === activeGame && a.collection_enabled)} onChanged={onTargetChanged}/>}
          {account && (autoCollectStatus(account) === 'enable'
            ? <Gfl2TrustButton account={account} onTrusted={() => refresh(account)}/>
            : <span className={account.collection_enabled ? 'status live' : 'status'}>
                {autoCollectStatus(account) === 'off' ? '자동 수집 꺼짐'
                  : autoCollectStatus(account) === 'backup' ? '백업 보관' : '자동 수집 켜짐'}
              </span>)}
        </div>
        <div className="record-actions">
          {refreshButton}
          {activeGame === 'gfl2' ? <ExiliumTransfer account={account} onSynced={onSynced}/>
            : account?.game === 'zzz' ? <ZzzTransfer key={JSON.stringify([account.server, account.uid_masked])}
              account={account} onSynced={onSynced} onImported={() => refresh(account)}/>
            : account && <GachaTransfer key={accountIndex} account={account} onImported={() => refresh(account)}/>}
        </div>
      </div>
    </header>
    {account ? <Journey key={JSON.stringify([accountIndex, account.game, account.server, account.uid_masked, account.records.length])}
      account={account}/> : <div className="wrap blank" role="status">
      <h2>아직 {gameNames[activeGame]} 기록이 없습니다.</h2>
      <p>위의 ‘수집 대상 등록’에서 서버와 UID를 등록하면 게임을 실행할 때 기록을 자동으로 모읍니다.</p>
      {activeGame === 'gfl2' && <p>EXILIUM에 저장한 발주 기록이 있다면 오른쪽 위의 ↓ 버튼으로 가져올 수 있습니다.</p>}
    </div>}
  </main>;
}

function LuckBadge({ luck }: { luck: Luck | null }) {
  if (!luck) return null;
  if ('deltaPulls' in luck) {
    const diff = luck.deltaPulls;
    if (!diff) return <span className="luck-delta neutral"><b>기대와 같음</b></span>;
    return <span className={'luck-delta ' + (diff < 0 ? 'positive' : 'negative')}>
      <span>기대보다</span> <b>{Math.abs(diff).toFixed(1)}회 {diff < 0 ? '적게 · 운 좋음' : '더 · 운 나쁨'}</b>
    </span>;
  }
  const magnitude = Math.abs(luck.deltaPp).toFixed(2);
  const [tone, sign, assessment] = magnitude === '0.00' ? ['neutral', '', '기대 수준']
    : luck.deltaPp > 0 ? ['positive', '+', '운 좋음'] : ['negative', '−', '운 나쁨'];
  return <span className={'luck-delta ' + tone}>
    <b>{sign}{magnitude}%p · {assessment}</b>
  </span>;
}

function BannerStats({ stats, game, scope }: {
  stats: ReturnType<typeof selectionStats>; game: GachaAccount['game']; scope: string;
}) {
  const { models, pricedPulls, currency, won } = stats;
  const currencyName = currencyNames[game];
  const paired = models.length === 2 && models.every(model => !model.competing);
  return <section className="account-stats" aria-label={scope + ' 통계'}>
    <h3>{scope} <span>· 전체 기간{paired && ' · 반천 성공률 해당 없음'}</span></h3>
    <div className={'stat-panels' + (paired ? ' paired' : models.length > 1 ? ' combined' : '')}>
      {models.map(({ key, label, average, intervals, stackLuck, competing, winRate, wins, attempts, pickupLuck }) =>
        <div className="stat-model" key={key}>
          {models.length > 1 && !paired && <h4>{label}</h4>}
          <div className="stat-panel stack-stat">
            <div className="stat-main">
              <span>{paired ? label : '최고 등급'} 평균 스택</span>
              <strong>{average === null ? '—' : average.toFixed(1) + '회'}</strong>
              <LuckBadge luck={stackLuck}/>
            </div>
            <dl>
              <div><dt>완결 구간</dt><dd>{count(intervals)}개</dd></div>
              {stackLuck && stackLuck.n !== intervals && <div>
                <dt>{count(stackLuck.n)}개 구간 기준</dt><dd>{(stackLuck.observed / stackLuck.n).toFixed(1)}회</dd>
              </div>}
              <div><dt>기대</dt><dd>{stackLuck ? (stackLuck.expected / stackLuck.n).toFixed(1) + '회' : '—'}</dd></div>
            </dl>
          </div>
          {!paired && <div className="stat-panel pickup-stat">
            <div className="stat-main">
              <span>반천 성공률</span>
              {competing ? <>
                <strong>{winRate === null ? '—' : winRate.toFixed(1) + '%'}</strong>
                <LuckBadge luck={pickupLuck}/>
              </> : <strong className="no-contest">해당 없음</strong>}
            </div>
            {competing && (game === 'gfl2' && !attempts ? <small>반천 판정 자료 없음</small> : <dl>
              <div><dt>성공</dt><dd>{count(wins)} / {count(attempts)}회</dd></div>
              <div><dt>기대</dt><dd>{pickupLuck ? (100 * pickupLuck.expected / pickupLuck.n).toFixed(1) + '%' : '—'}</dd></div>
            </dl>)}
          </div>}
        </div>
      )}
      {!models.length && <p>스택·반천 집계 대상 없음</p>}
      <div className="stat-panel cost-stat">
        <div className="stat-main">
          <span>누적 원화 환산</span>
          <strong>{won === null ? '—' : count(won) + '원'}</strong>
          {won !== null && <small>{game === 'gfl2' ? '추정액 · ' : ''}무료 재화 포함</small>}
        </div>
        <dl>
          <div><dt>환산</dt><dd>{count(pricedPulls)}회</dd></div>
          <div><dt>{currencyName}</dt><dd>{count(currency)}개</dd></div>
        </dl>
      </div>
    </div>
  </section>;
}

function segmentDescription({ previous, row, segment, reason }: Milestone, ranks: string[]) {
  const start = previous ? stamp(previous.time) + ' 획득 직후부터 '
    : segment && row.group !== 'ticket' ? '첫 저장 기록부터 ' : '';
  const period = start + stamp(row.time);
  if (!segment) return period + ' · 구간 확인 불가 · ' + reason;
  const totals = summarize(segment);
  return [period, '저장 ' + count(segment.length) + '건', ...ranks.filter(label => totals[label])
    .map(label => label + ' ' + count(totals[label]) + '건')].join(' · ');
}

// 카드와 초상화 모두 가로축만 이동하고 양 끝은 실제 스크롤 범위에서 멈춘다.
function centerInRow(row: HTMLDivElement, target: HTMLButtonElement) {
  row.scrollTo({ left: target.offsetLeft + (target.offsetWidth - row.clientWidth) / 2 });
}

function Journey({ account }: { account: GachaAccount }) {
  const [catalog, setCatalog] = React.useState(account.catalog);
  React.useEffect(() => {
    // 동기화 후 이력 건수가 같아도 품목 표나 등록 그림이 바뀔 수 있다.
    setCatalog(account.catalog);
    return watchCatalog(account, items => {
      setCatalog(previous => ({ ...previous, ...items }));
    });
  }, [account]);
  const { rows, groups, banners, ranks, milestones } = React.useMemo(
    () => buildHistory(withItemNames({ ...account, catalog })), [account, catalog]);
  const visible = banners.filter((b): b is BannerCard => b.latest !== null);
  const [filters, setFilters] = React.useState<GachaFilters>({ ...all, pool: visible[0]?.group ?? '' });
  const [page, setPage] = React.useState(0);
  const [selectedIndex, setSelected] = React.useState<number | null>(null);
  const selected = selectedIndex === null ? null : milestones.find(hit => hit.row.index === selectedIndex);
  const [grid, setGrid] = React.useState(false);
  const trail = React.useRef<HTMLDivElement>(null);
  const floatingPanel = React.useRef<HTMLDivElement>(null);
  const destination = React.useRef<{ row: number } | { card: HTMLButtonElement } | null>(null);
  const cards = React.useRef<HTMLDivElement>(null);

  // 카드 표시 여부와 무관하게 하단 목록은 전체 기록에서 필터링한다.
  const { range, results, counts } = React.useMemo(() => {
    const range = periodRange(filters.period);
    const results = filterHistory(rows, filters, range?.end);
    return { range, results, counts: summarize(results) };
  }, [rows, filters]);
  const pages = Math.ceil(results.length / pageSize);
  const banner = banners.find(b => b.key === filters.pool);
  const group = groups.find(g => g.key === (banner?.group ?? filters.pool));
  const scope = banner?.label ?? (group ? group.label + ' 전체' : '계정 전체');
  const stats = React.useMemo(() => selectionStats(account.game, banners, milestones, filters.pool),
    [account.game, banners, milestones, filters.pool]);
  const hits = milestones.filter(hit => matchesPool(hit.row, filters.pool));
  const theme = (key: string) => {
    const index = visible.findIndex(b => b.key === key);
    return 'c' + ((index < 0 ? banners.findIndex(b => b.key === key) : index) % 3);
  };
  const focusCard = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    const card = event.currentTarget;
    const next = event.key === 'ArrowLeft' ? card.previousElementSibling
      : event.key === 'ArrowRight' ? card.nextElementSibling : null;
    if (next instanceof HTMLButtonElement) {
      event.preventDefault();
      next.focus({ preventScroll: true });
    }
  };
  React.useLayoutEffect(() => {
    // 카드를 해제해도 같은 분류의 첫 카드로 되돌아가지 않는다.
    const row = cards.current;
    if (!row) return;
    const pending = destination.current;
    if (pending && 'card' in pending) {
      destination.current = null;
      centerInRow(row, pending.card);
      return;
    }
    const target = row.querySelector<HTMLButtonElement>('[aria-pressed=true], [data-in-group=true]');
    if (target) centerInRow(row, target);
    else row.scrollLeft = 0;
  }, [filters.pool]);
  const update = (fields: Partial<GachaFilters>) => {
    if ('pool' in fields) setSelected(null);
    setFilters({ ...filters, ...fields });
    setPage(0);
  };
  const jump = (hit: Milestone) => {
    destination.current = { row: hit.row.index };
    setFilters({ ...all, pool: hit.row.pool });
    setPage(Math.floor(hit.offset / pageSize));
    setSelected(null);
  };
  const showLine = () => {
    const row = trail.current;
    if (grid && row && row.getBoundingClientRect().top < 0) {
      row.parentElement?.scrollIntoView({ block: 'start' });
    }
    setGrid(false);
  };
  const closeDetail = () => {
    trail.current?.querySelector<HTMLButtonElement>('.stop[aria-pressed=true]')?.focus({ preventScroll: true });
    setSelected(null);
  };
  React.useLayoutEffect(() => {
    const row = trail.current;
    const panel = floatingPanel.current;
    if (!row || !panel || !selected) return;
    const target = row.querySelector<HTMLButtonElement>('.stop[aria-pressed=true]');
    if (!target) return;
    const place = () => {
      const card = target.getBoundingClientRect();
      const { clientWidth, clientHeight } = document.documentElement;
      const bounds = row.getBoundingClientRect();
      const heading = row.previousElementSibling;
      panel.hidden = card.bottom <= Math.max(0, heading?.getBoundingClientRect().bottom ?? 0)
        || card.top >= clientHeight || card.right <= bounds.left || card.left >= bounds.right;
      if (panel.hidden) return;

      // 같은 줄의 다른 초상화는 가리지 않고, 아래 공간이 부족하면 위쪽을 쓴다.
      const edge = 12, gap = 6;
      const above = card.top - gap - edge;
      const below = clientHeight - card.bottom - gap - edge;
      const upward = below < panel.scrollHeight + 2 && above > below;
      const left = card.left + (card.width - panel.offsetWidth) / 2;
      panel.style.left = Math.max(edge, Math.min(left, clientWidth - panel.offsetWidth - edge)) + 'px';
      panel.style.maxHeight = Math.max(0, upward ? above : below) + 'px';
      panel.style.top = (upward ? card.top - panel.offsetHeight - gap : card.bottom + gap) + 'px';
    };
    place();
    // 라인의 부드러운 중앙 이동과 수동 가로 스크롤에도 선택한 초상화를 따라간다.
    row.addEventListener('scroll', place, { passive: true });
    window.addEventListener('scroll', place, { passive: true });
    window.addEventListener('resize', place);
    return () => {
      row.removeEventListener('scroll', place);
      window.removeEventListener('scroll', place);
      window.removeEventListener('resize', place);
    };
  }, [grid, selected]);
  React.useLayoutEffect(() => {
    if (grid) return;
    const row = trail.current;
    const target = row?.querySelector<HTMLButtonElement>('.stop[aria-pressed=true]');
    if (!row || !target) return;
    centerInRow(row, target);
  }, [grid, selectedIndex]);
  React.useLayoutEffect(() => {
    const pending = destination.current;
    if (!pending || !('row' in pending)) return;
    const target = document.getElementById('gacha-row-' + pending.row);
    destination.current = null;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'center' });
  }, [results]);

  if (!rows.length) return <div className="wrap blank" role="status">
    <h2>아직 저장된 기록이 없습니다.</h2>
    {account.game === 'gfl2' && account.collection_enabled && <p>이 계정은 소녀전선2 발주 기록 수집 대상으로 등록되어 있습니다.</p>}
    <p>선택한 계정의 첫 기록이 저장되면 새로고침으로 확인할 수 있습니다.</p>
  </div>;

  const summary = selected ? segmentDescription(selected, ranks) : undefined;
  const jumpLabel = '전체 기간에서 획득 위치 보기';
  const detail = selected && <div ref={floatingPanel} className="detail floating"
    role="region" aria-label="선택한 획득 구간">
    <BannerArt game={account.game} row={selected.row} index={visible.length}/>
    <div role="status">
      <ItemName row={selected.row} showCopy={false}/>
      <div className="detail-hit"><PullCount row={selected.row} detail/></div>
      <div className="detail-meta">
        <span>{selected.row.poolLabel}</span>
        <time dateTime={selected.row.time}>{stamp(selected.row.time)}</time>
      </div>
    </div>
    <button className="jump" onClick={() => jump(selected)} aria-label={jumpLabel}
      title={jumpLabel + '\n' + summary} aria-description={summary}>
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" fill="none"
        stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 2v9m-4-4 4 4 4-4M2 14h12"/>
      </svg>
    </button>
    <button className="detail-close" aria-label="선택 해제" onClick={closeDetail}>
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
        <path d="M3 3l10 10M13 3L3 13"/>
      </svg>
    </button>
  </div>;

  return <div className="wrap journey">
    <BannerStats stats={stats} game={account.game} scope={scope}/>
    <section aria-label="배너별 기록">
      <div className="sectiontitle card-heading">
        <h2>배너별 여정</h2>
        <span className="pool-scope" role="status">
          {scope} · {count(banner?.total ?? group?.total ?? rows.length)}건
        </span>
        <span className="sub">계정 최근 획득 {stamp(rows[0].time)}</span>
      </div>
      {!!visible.length && <div className="cards" role="group" aria-label="배너 선택" ref={cards}>
        {visible.map((b, index) => {
          const active = b === banner;
          const shown = b.latest;
          return <button key={b.key} className={'pool-card c' + index % 3}
            aria-pressed={active} data-in-group={filters.pool === b.group} onKeyDown={focusCard}
            onFocus={event => {
              // 방향키·Tab은 포커스가 옮겨질 때, 포인터는 클릭이 끝난 뒤 선택 변경 시 이동한다.
              if (cards.current && event.currentTarget.matches(':focus-visible')) centerInRow(cards.current, event.currentTarget);
            }}
            onClick={({ currentTarget: card }) => {
              destination.current = { card };
              update({ pool: active ? b.group : b.key });
            }}>
            <BannerArt game={account.game} row={shown} index={index} active={active}/>
            <span className="card-name">
              <span className="cardGroup">{groups.find(g => g.key === b.group)?.label}</span>
              <span className="cardTitle">{b.label}</span>
            </span>
            <span className="after">
              <strong>{count(b.total)}<em>건</em></strong>
              <time dateTime={shown.time}>{day(shown)}</time>
            </span>
            <span className="recent">
              <span>최근 {shown.rankLabel} · <ItemName row={shown}/></span>
              <PullCount row={shown}/>
            </span>
            <Stack banner={b} active={active}/>
          </button>;
        })}
      </div>}
      {!!visible.length && <div className="pity-key">
        <span className="early">{tones.early}</span>
        <span className="middle">{tones.middle}</span>
        <span className="late">{tones.late}</span>
        <span><WinIcon/> {outcomes.win}</span>
      </div>}
      <div className="milestones" onKeyDown={event => {
        if (selected && event.key === 'Escape') closeDetail();
      }}>
        <div className="sectiontitle trail-heading">
          <h3>최고 등급 획득<span><span aria-hidden="true"> · </span>{banner?.label ?? group?.label ?? '전체 배너'}</span></h3>
          {!!hits.length && <>
            <span className="sub">최신순 · 선택하면 구간을 볼 수 있습니다.</span>
            <div className="view-switch" role="group" aria-label="획득 보기">
              <button aria-pressed={!grid} onClick={showLine}>
                <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                  <path d="M2 7.4h12v1.2H2z"/><circle cx="2" cy="8" r="2"/><circle cx="8" cy="8" r="2"/><circle cx="14" cy="8" r="2"/>
                </svg>라인
              </button>
              <button aria-pressed={grid} onClick={() => setGrid(true)}>
                <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                  <path d="M1 1h6v6H1zm8 0h6v6H9zM1 9h6v6H1zm8 0h6v6H9z"/>
                </svg>그리드
              </button>
            </div>
          </>}
        </div>
        {hits.length ? <div className={grid ? 'trail grid' : 'trail'} key={filters.pool} ref={trail} role="group" aria-label="최고 등급 획득 내역">
          {hits.map(hit => <button key={hit.row.index}
            className={'stop ' + theme(hit.row.pool) + ' ' + (hit.row.pity?.tone ?? 'partial')}
            aria-pressed={selected === hit} onClick={() => setSelected(selected === hit ? null : hit.row.index)}>
            <Portrait game={account.game} row={hit.row}><span className="gem" aria-hidden="true">✦</span></Portrait>
            <PullCount row={hit.row}/>
            <span className="stamp"><ItemName row={hit.row}/><time dateTime={hit.row.time}>{day(hit.row)}</time></span>
          </button>)}
        </div> : <p className="blank">저장된 기록에서 확인할 수 있는 최고 등급 획득이 없습니다.</p>}
        {detail}
      </div>
    </section>
    <section className="history" aria-label="획득 내역">
      <div className="sectiontitle">
        <h2>획득 내역 <span className="match" role="status">{count(results.length)}건</span></h2>
        <div className="period" role="group" aria-label="조회 기간">
          {periods.map(([period, name]) => <button key={period} aria-pressed={filters.period === period}
            onClick={() => update({ period })}>{name}</button>)}
        </div>
      </div>
      <div className="search-filters">
        <label className="search">
          <svg viewBox="0 0 22 22" aria-hidden="true" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6">
            <circle cx="9" cy="9" r="6.5"/><path d="m14 14 6 6"/>
          </svg>
          <input type="search" aria-label="품목명 또는 품목 ID 검색" placeholder="품목명 또는 ID 검색"
            value={filters.search} onChange={e => update({ search: e.target.value })}/>
        </label>
        <select aria-label="배너 유형" value={filters.pool} onChange={e => update({ pool: e.target.value })}>
          <option value="">전체 배너 · {count(rows.length)}건</option>
          <optgroup label="배너별">
            {banners.map(b => <option key={b.key} value={b.key}>{b.label}</option>)}
          </optgroup>
          <optgroup label="분류별">
            {groups.map(g => <option key={g.key} value={g.key}>{g.label} 전체 · {count(g.total)}건</option>)}
          </optgroup>
        </select>
        <select aria-label="등급" value={filters.rank} onChange={e => update({ rank: e.target.value })}>
          <option value="">전체 등급</option>
          {ranks.map(label => <option key={label}>{label}</option>)}
        </select>
        <button className="reset" onClick={() => update(all)}>필터 초기화</button>
      </div>
      <div className="breakdown">
        <span>{range ? range.start + ' – ' + range.end : '전체 기간'} · 호스트 현지 시각</span>
        <div className="counts">{ranks.map(label => <span className={grade(label)} key={label}>
          <i aria-hidden="true"/>{label} <b>{count(counts[label] ?? 0)}</b>
        </span>)}</div>
      </div>
      {results.length ? <table aria-label="획득 내역 최신순">
        <thead><tr><th>품목</th><th>등급</th><th>배너 유형</th><th>품목 ID</th><th>획득 시각 ↓</th><th>묶음 순번</th></tr></thead>
        <tbody>{results.slice(page * pageSize, (page + 1) * pageSize).map(r =>
          <tr key={r.index} tabIndex={-1} id={'gacha-row-' + r.index}>
            <td className={'piece ' + grade(r.rankLabel)}>
              <span><Portrait game={account.game} row={r}><i aria-hidden="true"/></Portrait>
                <span className="piece-name"><ItemName row={r}/><PullCount row={r}/></span>
              </span>
            </td>
            <td className={'badge ' + grade(r.rankLabel)}>{r.rankLabel}</td>
            <td className={'banner ' + theme(r.pool)}>{r.poolLabel}</td>
            <td className="id">{r.item_id ?? '—'}</td>
            <td><time dateTime={r.time}>{stamp(r.time)}</time></td>
            <td className="seq">{r.position ? '획득 ' + r.position + ' / ' + r.batchSize
              : r.batchSize > 1 ? '동시각 ' + r.batchSize + '건' : '—'}</td>
          </tr>)}</tbody>
      </table> : <p className="blank">조건에 맞는 기록이 없습니다. 기간이나 검색 조건을 변경해 보세요.</p>}
      {pages > 1 && <div className="pager">
        <button disabled={!page} onClick={() => setPage(page - 1)}>이전</button>
        <span role="status">{page + 1} / {pages}</span>
        <button disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>다음</button>
      </div>}
    </section>
  </div>;
}
