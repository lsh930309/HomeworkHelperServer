export type GachaRecord = {
  time: string;
  banner_scheme: 'game' | 'rng.moe';
  banner_type: string;
  banner_id: string | null;
  item_id: string | null;
  name: string | null;
  rank: string | null;
};
export type GachaAccount = {
  game: 'wuwa' | 'zzz' | 'hsr';
  server: string;
  uid_masked: string;
  collection_enabled: boolean;
  records: GachaRecord[];
};
export type GachaHistory = { accounts: GachaAccount[] };
export type GachaPeriod = '7d' | '30d' | 'month' | 'all';
export type GachaFilters = { period: GachaPeriod; pool: string; rank: string; search: string };

export type Pull = GachaRecord & {
  index: number;
  pool: string;
  poolLabel: string;
  rankLabel: string;
  top: boolean;
  position: number | null;
  batchSize: number;
};
export type Banner = {
  key: string;
  label: string;
  total: number;
  latest: Pull | null;
  after: number | null;
  reason: string;
};
export type Milestone = {
  row: Pull;
  offset: number;
  previous: Pull | null;
  segment: Pull[] | null;
  reason: string;
};

export const gameNames: Record<string, string> = {
  wuwa: '명조', zzz: '젠레스 존 제로', hsr: '붕괴: 스타레일',
};

// 게임 배너 번호만 해석한다. rng.moe는 같은 번호라도 별도의 분류다.
const bannerNames: Record<GachaAccount['game'], Record<string, string>> = {
  wuwa: {
    1: '공명자 이벤트', 2: '무기 이벤트', 3: '상시 공명자', 4: '상시 무기', 5: '초보자', 6: '초보자 선택',
    10: '콜라보 공명자', 11: '콜라보 무기', 12: '복각 공명자', 13: '복각 무기',
  },
  zzz: {
    1: '상시 채널', 2: '독점 채널', 3: 'W-엔진 채널', 5: '방부 채널',
    102: '복각 에이전트', 103: '복각 W-엔진',
  },
  hsr: {
    1: '상시 워프', 2: '초보자 워프', 11: '캐릭터 이벤트', 12: '광추 이벤트',
    21: '콜라보 캐릭터', 22: '콜라보 광추',
  },
};

// 젠레스 존 제로는 SignalSearch.from_chronicle_data의 등급 코드를 사용한다.
const stars: Record<string, string> = { 5: '5성', 4: '4성', 3: '3성' };
const signals: Record<string, string> = { 4: 'S급', 3: 'A급', 2: 'B급' };

export function buildHistory(account: GachaAccount) {
  const { game, records } = account;
  const labels = game === 'zzz' ? signals : stars;
  const groups = new Map<string, Pull[]>();
  const rows = records.map((record, index) => {
    const { banner_scheme, banner_type, rank } = record;
    const pool = `${banner_scheme}:${banner_type}`;
    const backup = banner_scheme === 'rng.moe';
    const poolLabel = backup ? `rng.moe 유형 ${banner_type}` : bannerNames[game][banner_type] ?? `유형 ${banner_type}`;
    const rankLabel = rank === null ? '미상'
      : backup ? `rng.moe 등급 ${rank}` : labels[rank] ?? `등급 ${rank}`;
    const row: Pull = {
      ...record, index, pool, poolLabel, rankLabel,
      top: !backup && rank === (game === 'zzz' ? '4' : '5'),
      position: null, batchSize: 1,
    };
    const group = groups.get(pool);
    if (group) group.push(row);
    else groups.set(pool, [row]);
    return row;
  });

  const banners: Banner[] = [];
  const milestones: Milestone[] = [];
  const unknown = (row: Pull) => row.rank === null || !labels[row.rank];
  for (const [key, pulls] of groups) {
    // API의 최신순과 같은 시각의 원본 순번을 보존한다. 순번은 실제 선후를 보장하지 않는다.
    for (let start = 0; start < pulls.length;) {
      let end = start + 1;
      while (end < pulls.length && pulls[end].time === pulls[start].time) end++;
      for (let i = start; i < end; i++) {
        pulls[i].batchSize = end - start;
        if (game === 'wuwa' && end - start > 1) pulls[i].position = i - start + 1;
      }
      start = end;
    }

    const hits = pulls.flatMap((row, i) => row.top ? [i] : []);
    const latest = pulls[hits[0]] ?? null;
    const reason = pulls[0].banner_scheme === 'rng.moe' ? '등급 코드 기준 미확인'
      : pulls.slice(0, hits[0]).some(unknown) ? '등급 미상 기록 포함'
      : !latest ? '최고 등급 기록 없음'
      : latest.batchSize > 1 ? '동시각 획득 순서 미확인' : '';
    banners.push({
      key, label: pulls[0].poolLabel, total: pulls.length, latest,
      after: reason ? null : hits[0], reason,
    });

    hits.forEach((offset, i) => {
      const row = pulls[offset];
      const previous = pulls[hits[i + 1]];
      // 이전 최고 등급은 제외하고 선택한 최고 등급은 포함한다.
      const segment = pulls.slice(offset, hits[i + 1]);
      const reason = !previous ? '이전 최고 등급 기록 없음'
        : row.batchSize > 1 || previous.batchSize > 1 ? '동시각 획득 순서 미확인'
        : segment.some(unknown) ? '등급 미상 기록 포함' : '';
      milestones.push({
        row, offset, previous: reason ? null : previous, segment: reason ? null : segment, reason,
      });
    });
  }

  // 새 획득이 추가되어도 기존 배너 간의 카드 순서는 유지한다.
  banners.sort((a, b) => a.key.localeCompare(b.key, 'en', { numeric: true }) || a.key.localeCompare(b.key));
  milestones.sort((a, b) => a.row.index - b.row.index);
  const present = new Set(rows.map(row => row.rankLabel));
  const order = new Set([...Object.values(labels).reverse(), ...present]);
  const ranks = [...order].filter(label => present.has(label));
  return { rows, banners, ranks, milestones };
}

function localDay() {
  const now = new Date();
  return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
}

export function periodRange(period: GachaPeriod, today = localDay()) {
  if (period === 'all') return null;
  if (period === 'month') return { start: today.slice(0, 8) + '01', end: today };
  const start = new Date(today);
  start.setUTCDate(start.getUTCDate() - (period === '7d' ? 6 : 29));
  return { start: start.toISOString().slice(0, 10), end: today };
}

export function filterHistory(rows: Pull[], filters: GachaFilters, today?: string) {
  const { pool, rank, period, search } = filters;
  const range = periodRange(period, today);
  const term = search.trim().toLowerCase();
  return rows.filter(row => {
    const day = row.time.slice(0, 10); // API에서 이미 호스트 현지 시각으로 변환했다.
    return (!pool || row.pool === pool) && (!rank || row.rankLabel === rank)
      && (!range || (day >= range.start && day <= range.end))
      && (!term || row.name?.toLowerCase().includes(term) || row.item_id?.toLowerCase().includes(term));
  });
}

export function summarize(rows: Pull[]) {
  const counts: Record<string, number> = {};
  for (const { rankLabel } of rows) counts[rankLabel] = (counts[rankLabel] ?? 0) + 1;
  return counts;
}
