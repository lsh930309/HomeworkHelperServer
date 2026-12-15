import React from 'react';
import { gameLogo, itemArt, withItemNames } from './gachaArt';
import {
  buildHistory, charge, comparisonSpread, filterHistory, gameNames, matchesPool, periodRange, summarize,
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

function Portrait({ game, row, children }: { game: string; row: Pull; children?: React.ReactNode }) {
  const src = itemArt(game, row.item_id);
  return src ? <img key={src} className="portrait" src={src} alt="" loading="lazy" decoding="async"/> : children;
}

const tones = { early: '비틱', middle: '확률업', late: '천장급 · 천장' };
const outcomes = { win: '반천장 성공', loss: '픽뚫', guaranteed: '확천', unknown: '픽업 판정 미확인' };

function WinIcon() {
  return <svg className="pity-win" viewBox="0 0 24 24" role="img" aria-label={outcomes.win} fill="currentColor">
    <path d="M2 6.5 8 11l4-8 4 8 6-4.5-2.2 10h-15.6Z"/>
    <path d="M5 18.5h14V21H5z"/>
  </svg>;
}

function ItemName({ row }: { row: Pull }) {
  const win = row.group === 'character' && row.pity?.result === 'win';
  return <span>
    <b className={win ? 'item-name character-win' : 'item-name'}>{item(row)}</b>
    {row.copy && <span className="copy">{row.copy}</span>}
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

function BannerArt({ game, row, index }: { game: string; row: Pull; index: number }) {
  const hero = itemArt(game, row.item_id, 'hero');
  const src = hero ?? itemArt(game, row.item_id);
  if (src) return <span className={'vista artwork ' + (hero ? 'illustration' : 'icon')} aria-hidden="true">
    <img key={src} src={src} alt="" decoding="async"/>
  </span>;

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

type DashboardProps = { accounts: GachaAccount[]; initialGame: string; refresh: (game: string) => void };

export default function GachaDashboard({ accounts, initialGame, refresh }: DashboardProps) {
  const games = Object.keys(gameNames).filter(game => accounts.some(a => a.game === game));
  const preferred = (game: string) => {
    const choices = accounts.filter(a => a.game === game);
    return choices.find(a => a.collection_enabled && a.records.length)
      ?? choices.find(a => a.records.length) ?? choices[0];
  };
  const [account, select] = React.useState(() => {
    const first = games.find(game => accounts.some(a => a.game === game && a.records.length));
    return preferred(initialGame) ?? preferred(first ?? games[0]);
  });
  const refreshButton = <button className="reload" onClick={() => refresh(account?.game ?? '')} title="호스트에 저장된 기록 다시 읽기">
    <svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6">
      <path d="M3 3V8H8 M3 8A7 7 0 1 1 4 14"/>
    </svg>새로고침
  </button>;

  if (!account) return <main className="app">
    <div className="empty"><h2>아직 가챠 기록이 없습니다.</h2>
      <p>호스트에서 자동 수집 대상을 설정하거나 백업 기록을 가져오면 이곳에 표시됩니다.</p>
      {refreshButton}
    </div>
  </main>;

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
          {games.map(game => {
            const logo = gameLogo(game);
            return <button key={game} aria-pressed={account.game === game}
              onClick={() => { if (game !== account.game) select(preferred(game)); }}>
              {logo && <img className={'game-logo ' + game} src={logo} alt=""/>}{gameNames[game]}
            </button>;
          })}
        </div>
        <div className="owner">
          <label>계정 <select value={accounts.indexOf(account)} onChange={e => select(accounts[Number(e.target.value)])}>
            {accounts.map((a, i) => a.game === account.game &&
              <option key={i} value={i}>{a.server} · {a.uid_masked}</option>)}
          </select></label>
          <span className={account.collection_enabled ? 'status live' : 'status'}>
            {account.game === 'hsr' ? '백업 보관' : account.collection_enabled ? '자동 수집 켜짐' : '자동 수집 꺼짐'}
          </span>
        </div>
        {refreshButton}
      </div>
    </header>
    <Journey key={accounts.indexOf(account)} account={account}/>
  </main>;
}

const currencyNames = {
  wuwa: ['별의 소리', '달빛'], zzz: ['폴리크롬', '모노크롬'], hsr: ['성옥', '오래된 꿈'],
};

type Stats = ReturnType<typeof buildHistory>['stats'];
const comparisons: [string, number | null][] = [
  ['미지정', null], ['1천 명', 1000], ['10만 명', 100000], ['1천만 명', 10000000], ['1억 명', 100000000], ['무한대', Infinity],
];

function luckPosition(q: number) {
  const tail = Math.min(q, 100 - q);
  if (tail >= 49.95) return '이론 중앙';
  const share = tail < 0.01 ? '0.01% 미만' : tail.toFixed(tail < 1 ? 2 : 1) + '%';
  return (q > 50 ? '이론 상위 ' : '이론 하위 ') + share;
}

function luckValue(total: number, n: number, pickup: boolean) {
  return pickup ? (100 * total / n).toFixed(1) + '%' : (total / n).toFixed(1) + '회';
}

function LuckSummary({ luck, pickup = false }: { luck: Luck | null; pickup?: boolean }) {
  if (!luck) return null;
  return <dd className="luck-summary">
    <span>기대 {luckValue(luck.expected, luck.n, pickup)}</span>
    <b className={luck.percentile >= 50 ? 'above' : 'below'}>{luckPosition(luck.percentile)}</b>
  </dd>;
}

function LuckScale({ luck, pickup = false }: { luck: Luck; pickup?: boolean }) {
  const { n, z, percentile } = luck;
  return <div className="luck-scale">
    <div>
      <b>{pickup ? '반천 운' : '획득 운'} · {luckPosition(percentile)}</b>
      <span>z {Math.abs(z) < .005 ? '≈ 0' : (z > 0 ? '+' : '') + z.toFixed(2)}</span>
    </div>
    <svg aria-hidden="true" width="100%" height="16">
      <rect y="6" width="100%" height="4" rx="2" fill="#3b4859"/>
      <rect x="50%" y="2" width="1" height="12" fill="#b7c1cf"/>
      <circle cx={percentile + '%'} cy="8" r="5" fill="currentColor" stroke="#101822" strokeWidth="1.5"/>
    </svg>
    <span>관측 {luckValue(luck.observed, n, pickup)} · 기대 {luckValue(luck.expected, n, pickup)}
      {' · '}n = {count(n)}{pickup ? '회' : '구간'}</span>
    {pickup && <div>실제 {count(luck.observed)}승 · 기대 {count(luck.expected)}승</div>}
  </div>;
}

function spreadText(luck: Luck | null, peers: number | null) {
  if (!luck || peers === null) return '—';
  const spread = comparisonSpread(luck.percentile, peers);
  if (peers === Infinity) return '±0%p';
  return spread < .0001 ? '0.0001%p 미만' : '±' + spread.toFixed(4) + '%p';
}

function LuckComparison({ stats: { stackLuck, pickupLuck, intervals } }: { stats: Stats }) {
  if (!stackLuck && !pickupLuck) return null;
  return <details className="luck-comparison">
    <summary>비교 인원과 운</summary>
    <div className="luck-columns">
      <div>
        {stackLuck && <LuckScale luck={stackLuck}/>}
        {pickupLuck && <LuckScale luck={pickupLuck} pickup/>}
        <p>내 기록 수 n과 배너 구성이 같은 경우를 가정합니다. 평균 스택은 낮을수록, 반천 성공률은 높을수록 유리합니다. z는 기대값에서 몇 표준편차만큼 벗어났는지를 나타냅니다. 두 지표 모두 중앙선은 기대값이며, 오른쪽일수록 z가 높고 운이 좋습니다.</p>
        {stackLuck && stackLuck.n < intervals && <p>평균에 포함된 {count(intervals - stackLuck.n)}개 구간은 확률 모형을 적용할 수 없어 운 비교에서 제외했습니다.</p>}
      </div>
      <div>
        <table className="luck-spread">
          <caption>비교 인원별 관측 비율의 1표준편차</caption>
          <thead><tr><th scope="col">비교자 N</th><th scope="col">획득 운</th><th scope="col">반천 운</th></tr></thead>
          <tbody className="luck-values">
            {comparisons.map(([label, peers]) => <tr key={label}>
              <th scope="row">{label}</th><td>{spreadText(stackLuck, peers)}</td><td>{spreadText(pickupLuck, peers)}</td>
            </tr>)}
          </tbody>
        </table>
        <p>N은 나를 제외한 가상 비교자 수입니다. 상위라면 나보다 운이 좋은 사람, 하위라면 운이 나쁜 사람의 비율을 관측합니다. 이론 비율을 q(0~1)로 놓으면 관측 비율의 표준편차는 100√(q(1−q)/N) %p입니다. N이 100배가 되면 표준편차는 10분의 1로 줄어들고 내 이론 위치는 그대로입니다.</p>
      </div>
    </div>
    <p>획득 운은 공개 종합 확률과 확률 상승 구간을 바탕으로 추정하고, 첫 50회 보장은 따로 계산합니다. 반천 운은 배너별 픽업 확률을 적용합니다. 독립 시행과 정규근사를 가정하므로 기록 수가 적거나 동률이 많으면 오차가 커집니다. 실제 이용자 순위나 다음 뽑기 확률을 나타내지 않습니다.</p>
  </details>;
}

function AccountStats({ stats, game }: { stats: Stats; game: GachaAccount['game'] }) {
  const [unit, paid] = currencyNames[game];
  const excluded = game === 'zzz' ? '방부 및 미확인 배너' : game === 'wuwa' ? '선택권 및 미확인 배너' : '미확인 배너';
  return <section className="account-stats" aria-label="계정 전체 통계">
    <h3>계정 전체 통계</h3>
    <dl>
      <div>
        <dt>최고 등급 평균 스택</dt>
        <dd>{stats.average === null ? '—' : stats.average.toFixed(1) + '회'}</dd>
        <dd>완결 구간 {count(stats.intervals)}개</dd>
        <LuckSummary luck={stats.stackLuck}/>
      </div>
      <div>
        <dt>통합 반천 성공률</dt>
        <dd>{stats.winRate === null ? '—' : stats.winRate.toFixed(1) + '%'}</dd>
        <dd>성공 {count(stats.wins)} / {count(stats.attempts)}회</dd>
        <LuckSummary luck={stats.pickupLuck} pickup/>
      </div>
      <div>
        <dt>누적 원화 환산</dt>
        <dd>{stats.won === null ? '—' : count(stats.won) + '원'}</dd>
        <dd>{count(stats.pricedPulls)}회 환산 · 실결제액과 다름</dd>
      </div>
    </dl>
    <LuckComparison stats={stats}/>
    <details>
      <summary>계산 기준</summary>
      <p>이 계정의 모든 기간을 합산합니다. 배너 유형별로 가장 오래된 기록 직전을 0스택으로 보고 첫 최고 등급 획득까지의 구간도 평균에 포함합니다. 선택권과 유형·횟수를 확인할 수 없는 구간은 제외합니다.</p>
      <p>픽뚫이 있는 배너는 반천에서 시작합니다. 반천 성공률은 캐릭터와 무기의 첫 획득부터 집계한 성공 수를 성공과 픽뚫의 합으로 나눕니다. 확천, 판정 미상, 픽업 경쟁이 없는 획득은 제외합니다. 누락된 기록이 있으면 실제 스택과 승패가 다를 수 있습니다.</p>
      <p>명함과 돌파 표시는 저장된 캐릭터 획득 순서 기준이며 실제 보유·육성 상태와 다를 수 있습니다.</p>
      <p>뽑기 1회당 {unit} {charge.perPull}개를 적용합니다. {paid} 1개를 {unit} 1개로 바꿀 때 한국 일반 충전 묶음인 {paid} {count(charge.currency)}개의 가격은 {count(charge.won)}원입니다. 무료로 얻은 재화와 뽑기권도 포함한 환산액입니다.</p>
      <p>{game === 'zzz' ? '상시 채널의 첫 10연 할인 여부는 확인할 수 없어 일반 단가를 적용합니다.'
        : '초보자 할인 배너 ' + count(stats.discountedPulls) + '회는 1회당 ' + charge.discounted + '개로 계산합니다.'}
        {' '}{excluded} {count(stats.excludedPulls)}회를 제외한 {unit} {count(stats.currency)}개 기준입니다.</p>
    </details>
  </section>;
}

function Journey({ account }: { account: GachaAccount }) {
  const { rows, groups, banners, ranks, milestones, stats } = React.useMemo(() => buildHistory(withItemNames(account)), [account]);
  const visible = banners.filter((b): b is BannerCard => b.latest !== null);
  const [filters, setFilters] = React.useState<GachaFilters>({ ...all, pool: visible[0]?.group ?? '' });
  const [page, setPage] = React.useState(0);
  const [selected, setSelected] = React.useState<Milestone | null>(null);
  const [grid, setGrid] = React.useState(false);
  const trail = React.useRef<HTMLDivElement>(null);
  const destination = React.useRef<number | null>(null);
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
  const hits = milestones.filter(hit => matchesPool(hit.row, filters.pool));
  const segmentCounts = selected?.segment ? summarize(selected.segment) : {};
  const theme = (key: string) => {
    const index = visible.findIndex(b => b.key === key);
    return 'c' + ((index < 0 ? banners.findIndex(b => b.key === key) : index) % 3);
  };
  const moveCards = (direction: number) => {
    const row = cards.current;
    if (!row) return;
    const [first, second] = row.querySelectorAll('button');
    if (second) row.scrollBy({ left: direction * (second.offsetLeft - first.offsetLeft) });
  };
  const revealCard = (target: HTMLButtonElement) => {
    const row = cards.current;
    if (!row) return;
    const left = target.offsetLeft - row.scrollLeft;
    if (left < 0 || left + target.offsetWidth > row.clientWidth) {
      row.scrollLeft = target.offsetLeft - (row.clientWidth - target.offsetWidth) / 2;
    }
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
    // 하단 선택 목록·획득 위치에서 변경해도 페이지의 세로 위치는 유지한다.
    const row = cards.current;
    if (!row) return;
    const target = row.querySelector<HTMLButtonElement>('[aria-pressed=true], [data-in-group=true]:focus')
      ?? row.querySelector<HTMLButtonElement>('[data-in-group=true]');
    if (target) revealCard(target);
    else row.scrollLeft = 0;
  }, [filters.pool]);
  const update = (fields: Partial<GachaFilters>) => {
    if ('pool' in fields) setSelected(null);
    setFilters({ ...filters, ...fields });
    setPage(0);
  };
  const jump = (hit: Milestone) => {
    destination.current = hit.row.index;
    setFilters({ ...all, pool: hit.row.pool });
    setPage(Math.floor(hit.offset / pageSize));
    setSelected(null);
  };
  React.useLayoutEffect(() => {
    // 긴 그리드에서 라인으로 접을 때만 위로 벗어난 라인을 다시 보여 준다.
    const row = trail.current;
    if (!grid && row && row.getBoundingClientRect().top < 0) row.scrollIntoView({ block: 'center' });
  }, [grid]);
  React.useLayoutEffect(() => {
    const row = trail.current;
    const target = row?.querySelector<HTMLButtonElement>('.stop[aria-pressed=true]');
    if (!row || !target) return;
    if (grid) {
      row.querySelector('.detail')?.scrollIntoView({ block: 'nearest' });
    } else {
      // 양 끝에서는 브라우저의 실제 스크롤 범위까지만 이동한다.
      row.scrollTo({ left: target.offsetLeft + (target.offsetWidth - row.clientWidth) / 2 });
    }
  }, [grid, selected]);
  React.useLayoutEffect(() => {
    if (destination.current === null) return;
    const target = document.getElementById('gacha-row-' + destination.current);
    destination.current = null;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'center' });
  }, [results]);

  if (!rows.length) return <div className="wrap blank" role="status">
    <h2>아직 저장된 기록이 없습니다.</h2>
    <p>선택한 계정의 첫 기록이 저장되면 새로고침으로 확인할 수 있습니다.</p>
  </div>;

  const detail = selected && <div className="detail">
    <Portrait game={account.game} row={selected.row}/>
    <div role="status">
      <div className="detail-hit">
        <ItemName row={selected.row}/><PullCount row={selected.row} detail/>
      </div>
      <p>{selected.previous ? stamp(selected.previous.time) + ' 획득 직후부터 '
        : selected.segment && selected.row.group !== 'ticket' && '첫 저장 기록부터 '}{stamp(selected.row.time)}</p>
      <p>{selected.row.poolLabel} · {selected.segment
        ? '저장 ' + count(selected.segment.length) + '건' + ranks.filter(label => segmentCounts[label])
          .map(label => ' · ' + label + ' ' + count(segmentCounts[label]) + '건').join('')
        : '구간 확인 불가 · ' + selected.reason}</p>
    </div>
    <button className="jump" onClick={() => jump(selected)}>전체 기간에서 획득 위치 보기 ↓</button>
  </div>;

  return <div className="wrap journey">
    <AccountStats stats={stats} game={account.game}/>
    <section aria-label="배너별 기록">
      <div className="sectiontitle card-heading">
        <h2>배너별 여정</h2>
        <span className="pool-scope" role="status">
          {banner?.label ?? (group ? group.label + ' 전체' : '계정 전체')} · {count(banner?.total ?? group?.total ?? rows.length)}건
        </span>
        <span className="sub">계정 최근 획득 {stamp(rows[0].time)}</span>
        {visible.length > 1 && <div className="card-nav">
          <button aria-label="이전 배너" onClick={() => moveCards(-1)}>‹</button>
          <button aria-label="다음 배너" onClick={() => moveCards(1)}>›</button>
        </div>}
      </div>
      {!!visible.length && <div className="cards" role="group" aria-label="배너 선택" ref={cards}>
        {visible.map((b, index) => {
          const active = b === banner;
          const shown = b.latest;
          return <button key={b.key} className={'pool-card c' + index % 3}
            aria-pressed={active} data-in-group={filters.pool === b.group} onKeyDown={focusCard}
            onFocus={event => {
              // 방향키·Tab은 포커스가 옮겨질 때, 포인터는 클릭이 끝난 뒤 선택 변경 시 이동한다.
              if (event.currentTarget.matches(':focus-visible')) revealCard(event.currentTarget);
            }}
            onClick={() => update({ pool: active ? b.group : b.key })}>
            <BannerArt game={account.game} row={shown} index={index}/>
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
      {!!visible.length && <div className="footnotes">
        <span className="pity-key">
          <span className="early">{tones.early}</span>
          <span className="middle">{tones.middle}</span>
          <span className="late">{tones.late}</span>
          <span><WinIcon/> {outcomes.win}</span>
        </span>
        <details><summary>횟수와 천장 기준</summary>
          <p>카드의 큰 숫자는 배너별 전체 건수입니다. 배너 유형별로 첫 저장 기록 직전을 0스택으로 보고 회차가 바뀌어도 이어서 셉니다. 최고 등급을 획득한 뽑기까지 횟수에 포함하고 다음 뽑기부터 스택을 다시 쌓습니다.</p>
          <p>픽뚫이 있는 배너는 반천에서 시작합니다. 반천에서 픽업에 성공하면 왕관이 표시됩니다. 픽뚫 뒤에는 다음 최고 등급이 픽업으로 확정되는 확천이 적용됩니다.</p>
          {account.game === 'wuwa' && <p>명조 무기는 픽뚫이 없습니다. 선택권은 스택과 천장을 계산하지 않습니다. 콜라보는 캠페인을 구분하지 않아 실제 이월 스택과 다를 수 있습니다.</p>}
          {account.game === 'zzz' && <p>상시 채널은 첫 S급까지 50회, 이후 90회 보장을 적용합니다. 복각은 일반 한정과 별도로 누적합니다. 회차별 비정기 보장은 구분하지 않고 일반 반천·확천 기준으로 계산합니다.</p>}
          <p>커뮤니티 통계를 참고해 확률이 오르기 전은 비틱, 상승 초반은 확률업, 후반은 천장급으로 표시합니다. 최고 등급 보장 상한에 정확히 도달하면 천장입니다. 저장 기록이 누락되면 실제 스택과 다를 수 있습니다.</p>
          {banners.map(b => b.soft && b.late && b.cap && <p className="ranges" key={b.key}>{b.label}
            <span className="early">1~{b.soft - 1}회</span>
            <span className="middle">{b.soft}~{b.late - 1}회</span>
            <span className="late">{b.late}~{b.cap}회</span>
          </p>)}
        </details>
      </div>}
      <div className="milestones">
        <div className="sectiontitle trail-heading">
          <h3>최고 등급 획득 · {banner?.label ?? group?.label ?? '전체 배너'}</h3>
          {!!hits.length && <>
            <span className="sub">최신순 · 선택하면 구간을 볼 수 있습니다.</span>
            <div className="view-switch" role="group" aria-label="획득 보기">
              <button aria-pressed={!grid} onClick={() => setGrid(false)}>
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
          {hits.map(hit => <React.Fragment key={hit.row.index}>
            <button className={'stop ' + theme(hit.row.pool) + ' ' + (hit.row.pity?.tone ?? 'partial')}
              aria-pressed={selected === hit} onClick={() => setSelected(selected === hit ? null : hit)}>
              <Portrait game={account.game} row={hit.row}><span className="gem" aria-hidden="true">✦</span></Portrait>
              <PullCount row={hit.row}/>
              <span className="stamp"><ItemName row={hit.row}/><time dateTime={hit.row.time}>{day(hit.row)}</time></span>
            </button>
            {grid && selected === hit && detail}
          </React.Fragment>)}
        </div> : <p className="blank">저장된 기록에서 확인할 수 있는 최고 등급 획득이 없습니다.</p>}
        {!grid && detail}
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
