import React from 'react';
import { gameLogo, itemArt, withItemNames } from './gachaArt';
import {
  buildHistory, filterHistory, gameNames, matchesPool, periodRange, summarize,
  type GachaAccount, type GachaFilters, type GachaPeriod, type Milestone, type Pull,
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

function BannerArt({ game, row, index }: { game: string; row?: Pull; index: number }) {
  const hero = row && itemArt(game, row.item_id, 'hero');
  const src = hero ?? (row && itemArt(game, row.item_id));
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

function Journey({ account }: { account: GachaAccount }) {
  const { rows, groups, banners, ranks, milestones } = React.useMemo(() => buildHistory(withItemNames(account)), [account]);
  const [filters, setFilters] = React.useState<GachaFilters>({ ...all, pool: groups[0]?.key ?? '' });
  const [page, setPage] = React.useState(0);
  const [selected, setSelected] = React.useState<Milestone | null>(null);
  const destination = React.useRef<number | null>(null);
  const cards = React.useRef<HTMLDivElement>(null);

  // 배너 카드는 항상 전부 표시하고, 기간·등급·검색은 하단 내역에만 적용한다.
  const { range, results, counts } = React.useMemo(() => {
    const range = periodRange(filters.period);
    const results = filterHistory(rows, filters, range?.end);
    return { range, results, counts: summarize(results) };
  }, [rows, filters]);
  const pages = Math.ceil(results.length / pageSize);
  const grouped = groups.map(g => ({ ...g, banners: banners.filter(b => b.group === g.key) }));
  const banner = banners.find(b => b.key === filters.pool);
  const group = groups.find(g => g.key === (banner?.group ?? filters.pool));
  const hits = milestones.filter(hit => matchesPool(hit.row, filters.pool));
  const segmentCounts = selected?.segment ? summarize(selected.segment) : {};
  const theme = (key: string) => 'c' + (banners.findIndex(b => b.key === key) % 3);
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

  return <div className="wrap journey">
    <section aria-label="배너별 기록">
      <div className="sectiontitle card-heading">
        <h2>배너별 여정</h2>
        <span className="pool-scope" role="status">
          {banner?.label ?? (group ? group.label + ' 전체' : '계정 전체')} · {count(banner?.total ?? group?.total ?? rows.length)}건
        </span>
        <span className="sub">계정 최근 획득 {stamp(rows[0].time)}</span>
        {banners.length > 1 && <div className="card-nav">
          <button aria-label="이전 배너" onClick={() => moveCards(-1)}>‹</button>
          <button aria-label="다음 배너" onClick={() => moveCards(1)}>›</button>
        </div>}
      </div>
      <div className="cards" role="group" aria-label="배너 선택" ref={cards}>
        {grouped.flatMap(g => g.banners.map(b => {
          const active = b === banner;
          const shown = b.latest ?? rows.find(row => row.pool === b.key);
          const index = banners.indexOf(b);
          return <button key={b.key} className={'pool-card c' + index % 3}
            aria-pressed={active} data-in-group={filters.pool === b.group} onKeyDown={focusCard}
            onFocus={event => {
              // 방향키·Tab은 포커스가 옮겨질 때, 포인터는 클릭이 끝난 뒤 선택 변경 시 이동한다.
              if (event.currentTarget.matches(':focus-visible')) revealCard(event.currentTarget);
            }}
            onClick={() => update({ pool: active ? b.group : b.key })}>
            <BannerArt game={account.game} row={shown} index={index}/>
            <span className="card-name">
              <span className="cardGroup">{g.label}</span>
              <span className="cardTitle">{b.label}</span>
            </span>
            <span className="after">
              <strong>{count(b.total)}<em>건</em></strong>
              {shown && <span>{b.latest ? '최근 ' + b.latest.rankLabel : '최근 획득'} · {item(shown)} · <time dateTime={shown.time}>{day(shown)}</time></span>}
            </span>
            <span className="bottom">
              <span className="interval">{b.after === null || !b.latest ? b.reason : b.latest.rankLabel + ' 이후 ' + count(b.after) + '건'}</span>
              <span className="pick">{active ? '선택 해제' : '유형 선택'}</span>
            </span>
          </button>;
        }))}
      </div>
      <div className="footnotes">
        <span>큰 숫자는 배너별 전체 건수입니다. 하단에는 마지막 최고 등급 획득 이후의 건수나 집계할 수 없는 이유가 표시됩니다.</span>
        <details><summary>천장 · 픽업 <b>확인 불가</b></summary>
          <p>저장된 이력만으로는 천장 규칙과 픽업 대상, 기록의 누락 여부를 확인할 수 없습니다.</p>
        </details>
      </div>
      <div className="milestones">
        <div className="sectiontitle">
          <h3>최고 등급 획득 · {banner?.label ?? group?.label ?? '전체 배너'}</h3>
          {!!hits.length && <span className="sub">최신순 · 선택하면 구간을 볼 수 있습니다.</span>}
        </div>
        {hits.length ? <div className="trail" key={filters.pool} role="group" aria-label="최고 등급 획득 내역">
          {hits.map(hit => <button className={'stop ' + theme(hit.row.pool)} key={hit.row.index}
            aria-pressed={selected === hit} onClick={() => setSelected(selected === hit ? null : hit)}>
            <Portrait game={account.game} row={hit.row}><span className="gem" aria-hidden="true">✦</span></Portrait>
            <span className="stamp"><b>{item(hit.row)}</b><time dateTime={hit.row.time}>{day(hit.row)}</time></span>
            <small>{hit.row.poolLabel}</small>
          </button>)}
        </div> : <p className="blank">저장된 기록에서 확인할 수 있는 최고 등급 획득이 없습니다.</p>}
        {selected && <div className="detail">
          <Portrait game={account.game} row={selected.row}/>
          <div role="status">
            <b>{selected.previous && day(selected.previous) + ' 획득 직후부터 '}
              {stamp(selected.row.time)} · {item(selected.row)}</b>
            <p>{selected.row.poolLabel} · {selected.segment
              ? '저장 ' + count(selected.segment.length) + '건' + ranks.filter(label => segmentCounts[label])
                .map(label => ' · ' + label + ' ' + count(segmentCounts[label]) + '건').join('')
              : '구간 확인 불가 · ' + selected.reason}</p>
          </div>
          <button className="jump" onClick={() => jump(selected)}>전체 기간에서 획득 위치 보기 ↓</button>
        </div>}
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
          {grouped.map(g => <optgroup key={g.key} label={g.label}>
            <option value={g.key}>{g.label} 전체 · {count(g.total)}건</option>
            {g.banners.map(b => <option key={b.key} value={b.key}>{b.label}</option>)}
          </optgroup>)}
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
              <span><Portrait game={account.game} row={r}><i aria-hidden="true"/></Portrait>{item(r)}</span>
            </td>
            <td className={'badge ' + grade(r.rankLabel)}>{r.rankLabel}</td>
            <td className={'banner ' + theme(r.pool)}>{r.poolLabel}</td>
            <td className="id">{r.item_id ?? '—'}</td>
            <td><time dateTime={r.time}>{stamp(r.time)}</time></td>
            <td className="seq">{r.position ? '원본 ' + r.position + ' / ' + r.batchSize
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
