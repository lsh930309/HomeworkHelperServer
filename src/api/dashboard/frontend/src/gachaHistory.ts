export type GachaRecord = {
  time: string;
  order_known?: true;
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

export type NamedRecord = GachaRecord & { originalName?: string | null };
type Pity = {
  count: number | null;
  tone: 'early' | 'middle' | 'late' | null;
  label: '비틱' | '확률업' | '천장급' | '천장' | null;
  result: 'win' | 'loss' | 'guaranteed' | 'unknown' | null;
};
export type Pull = NamedRecord & {
  index: number;
  group: string;
  pool: string;
  poolLabel: string;
  rankLabel: string;
  top: boolean;
  position: number | null;
  batchSize: number;
  copy: string | null;
  pity: Pity | null;
};
export type Banner = {
  key: string;
  group: string;
  label: string;
  total: number;
  latest: Pull | null;
  after: number | null;
  cap: number | null;
  next: string;
  soft: number | null;
  late: number | null;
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

const groupNames = {
  character: '캐릭터', weapon: '무기', standard: '상시', bangboo: '방부', beginner: '초보자', ticket: '선택권', other: '기타',
};

// 선언 순서가 카드와 선택 목록의 순서다. 같은 분류에서도 서로 다른 유형은 독립 스택이다.
type BannerType = [group: keyof typeof groupNames, label: string, cap: number, pickup?: 50 | 75 | 100];
const bannerTypes: Record<GachaAccount['game'], Record<string, BannerType>> = {
  wuwa: {
    'game:1': ['character', '한정 캐릭터 배너', 80, 50],
    'game:2': ['weapon', '한정 무기 배너', 80, 100],
    'game:12': ['character', '복각 캐릭터 배너', 80, 50],
    'game:13': ['weapon', '복각 무기 배너', 80, 100],
    'game:3': ['standard', '상시 공명자', 80],
    'game:4': ['standard', '상시 무기', 80, 100],
    'game:10': ['character', '콜라보 공명자', 80, 50],
    'game:11': ['weapon', '콜라보 무기', 80, 100],
    'game:8': ['character', '새 여정 공명자', 80, 50],
    'game:9': ['weapon', '새 여정 무기', 80, 100],
    'game:5': ['beginner', '초보자', 50],
    'game:6': ['beginner', '초보자 선택', 80, 100],
    'game:7': ['ticket', '감사 이벤트 선택권', 1],
  },
  zzz: {
    'game:2': ['character', '한정 캐릭터 배너', 90, 50],
    'game:3': ['weapon', '한정 무기 배너', 80, 75],
    'game:102': ['character', '복각 캐릭터 배너', 90, 50],
    'game:103': ['weapon', '복각 무기 배너', 80, 75],
    'game:1': ['standard', '상시 채널', 90],
    'game:5': ['bangboo', '방부 채널', 80, 100],
  },
  hsr: {
    'game:11': ['character', '한정 캐릭터 배너', 90, 50],
    'game:12': ['weapon', '한정 무기 배너', 80, 75],
    'game:1': ['standard', '상시 워프', 90],
    'game:21': ['character', '콜라보 캐릭터', 90, 50],
    'game:22': ['weapon', '콜라보 광추', 80, 75],
    'game:2': ['beginner', '초보자 워프', 50],
  },
};
const zzzBackup: Record<string, string> = {
  1001: 'game:1', 2001: 'game:2', 3001: 'game:3', 5001: 'game:5', 12001: 'game:102', 13001: 'game:103',
};

// 젠레스 존 제로는 SignalSearch.from_chronicle_data의 등급 코드를 사용한다.
const stars: Record<string, string> = { 5: '5성', 4: '4성', 3: '3성' };
const signals: Record<string, string> = { 4: 'S급', 3: 'A급', 2: 'B급' };

// 명조 Encore.moe·WuWa Tracker, 젠존제 Starward·공개 배너표의 5성/S급 ID만 대조한다.
// 상시, 맞춤 변조, 한정 대상은 구분하며 미등록 품목을 자동으로 픽업 성공으로 처리하지 않는다.
const standardResonators = new Set(['1104', '1203', '1301', '1405', '1503']);
const eventResonators = new Set([
  '1105', '1107', '1108', '1109', '1110', '1205', '1206', '1207', '1208', '1209', '1210', '1211', '1212',
  '1302', '1304', '1305', '1306', '1307', '1308', '1311', '1312', '1404', '1407', '1409', '1410', '1411',
  '1412', '1413', '1505', '1506', '1507', '1508', '1509', '1510', '1511', '1512', '1603', '1606', '1607', '1608', '1610',
]);
const standardAgents = new Set(['1021', '1041', '1101', '1141', '1181', '1211']);
const customAgents = new Set(['1071', '1221', '1241']);
const eventAgents = new Set([
  '1051', '1091', '1161', '1171', '1191', '1201', '1251', '1261', '1291', '1301', '1311', '1321', '1331',
  '1341', '1361', '1371', '1381', '1391', '1401', '1411', '1431', '1451', '1461', '1471', '1481', '1491',
  '1501', '1511', '1521', '1531', '1541', '1551', '1561', '1571', '1581', '1591', '1601', '1611', '1621',
  '1631', '1641', '1651', '1661',
]);
// 스타레일은 일반 이벤트의 기본 상시 목록과 확인한 한정 품목만 쓴다. 맞춤 후보와 콜라보는 제외한다.
const standardCharacters = new Set(['1003', '1004', '1101', '1104', '1107', '1209', '1211']);
const standardCones = new Set(['23000', '23002', '23003', '23004', '23005', '23012', '23013']);
const eventCharacters = new Set(['1005', '1308', '1310']);

function featured(game: GachaAccount['game'], row: Pull): boolean | null {
  const { item_id: id, banner_id: banner, group } = row;
  if (!id) return null;
  if (game === 'hsr') {
    if (row.pool === 'game:11') return standardCharacters.has(id) ? false : eventCharacters.has(id) ? true : null;
    if (row.pool === 'game:12') return standardCones.has(id) ? false : id === '23001' ? true : null;
    return null;
  }
  if (game === 'wuwa') {
    if (standardResonators.has(id)) return false;
    return eventResonators.has(id) ? true : null;
  }
  // 전용 W-엔진 14xxx와 에이전트 xxx1은 픽업/상시 구분이 같다.
  const agent = group === 'weapon' && /^14\d{3}$/.test(id) ? id.slice(2) + '1' : id;
  if (group === 'weapon' && agent === id) return null;
  if (standardAgents.has(agent)) return false;
  if (customAgents.has(agent)) {
    // 3.1 맞춤 변조 이전의 실제 픽업과, 이후 해당 대상이 픽업이 아니었던 회차를 분리한다.
    const phase = Number(banner) - (group === 'weapon' ? 3001000 : 2001000);
    return phase >= 1 && phase <= 73 ? phase < 61 : null;
  }
  return eventAgents.has(agent) ? true : null;
}

function resultFor(game: GachaAccount['game'], row: Pull, previous: Pull | null,
                   pickup: BannerType[3], knownInterval: boolean): Pity['result'] {
  if (!pickup || pickup === 100) return null;
  if (!knownInterval) return 'unknown';
  const target = featured(game, row);
  if (target === null) return 'unknown';
  if (!target) return 'loss';
  // 유형별 저장 시작점은 반천으로 가정한다. 개별 회차 변경으로 보장을 재설정하지 않는다.
  if (!previous) return 'win';
  const prior = featured(game, previous);
  return prior === null ? 'unknown' : prior ? 'win' : 'guaranteed';
}

// 배너와 무관하게 품목 번호로 구분한다. 같은 상시 배너에도 캐릭터와 무기가 섞인다.
const characterIds = { wuwa: /^1[1-6]\d{2}$/, zzz: /^1\d{2}1$/, hsr: /^1\d{3}$/ };

function markCharacterCopies(game: GachaAccount['game'], rows: Pull[]) {
  const characters = new Map<string, Pull[]>();
  for (let i = rows.length - 1; i >= 0; i--) {
    const row = rows[i];
    const id = row.item_id;
    if (!id || row.group === 'bangboo' || row.group === 'other' || !characterIds[game].test(id)) continue;
    if (!row.top && row.rank !== (game === 'zzz' ? '3' : '4')) continue;
    const copies = characters.get(id);
    if (copies) copies.push(row);
    else characters.set(id, [row]);
  }
  for (const copies of characters.values()) {
    for (let start = 0; start < copies.length;) {
      let end = start + 1;
      while (end < copies.length && copies[end].time === copies[start].time) end++;
      // 한 시각에 같은 캐릭터가 여러 번 나온 경우만 순번 근거가 필요하다.
      // 명조 순번은 같은 배너 안에서만 유효하다. 순서가 모호해도 다음 획득 차수에는 모두 센다.
      if (end - start === 1 || copies.slice(start, end).every(row =>
        row.order_known && (game !== 'wuwa' || row.pool === copies[start].pool))) {
        for (let i = start; i < end; i++) {
          copies[i].copy = i === 0 ? '명함' : i <= 6 ? `${i}돌` : `${i + 1}번째 획득`;
        }
      }
      start = end;
    }
  }
}

// 한국 일반 충전 묶음 기준의 재화 가치다. 실제 결제 금액이나 최초 충전 보너스를 추정하지 않는다.
export const charge = { perPull: 160, discounted: 128, won: 119000, currency: 8080 };

export type Luck = { n: number; observed: number; expected: number; z: number; percentile: number };

// 확률 상승 기울기를 종합 확률의 역수인 평균에 맞춘다. 50회 초회 보장은 기본 확률만 쓴다.
function stackDistribution(base: number, cap: number, soft: number | null, overall?: number) {
  function moments(slope: number) {
    let remaining = 1, mean = 0, second = 0;
    for (let k = 1; k <= cap; k++) {
      const rise = soft && k >= soft ? slope * (k - soft + 1) : 0;
      const mass = remaining * (k === cap ? 1 : Math.min(1, base + rise));
      remaining -= mass;
      mean += mass * k;
      second += mass * k * k;
    }
    return { soft, mean, variance: second - mean * mean };
  }
  if (!overall) return moments(0);
  let low = 0, high = 1;
  for (let i = 0; i < 52; i++) {
    const mid = (low + high) / 2;
    if (moments(mid).mean > 1 / overall) low = mid;
    else high = mid;
  }
  return moments((low + high) / 2);
}

// 계정과 무관한 여섯 분포는 모듈을 읽을 때 한 번만 계산한다.
const hoyo90 = stackDistribution(0.006, 90, 74, 0.016);
const hoyo50 = stackDistribution(0.006, 50, null);
type Distributions = Partial<Record<number, ReturnType<typeof stackDistribution>>>;
const distributions: Record<GachaAccount['game'], Distributions> = {
  wuwa: { 50: stackDistribution(0.008, 50, null), 80: stackDistribution(0.008, 80, 66, 0.018) },
  zzz: { 50: hoyo50, 80: stackDistribution(0.01, 80, 65, 0.02), 90: hoyo90 },
  hsr: { 50: hoyo50, 80: stackDistribution(0.008, 80, 66, 0.0187), 90: hoyo90 },
};

function stackLimit(game: GachaAccount['game'], group: string, cap: number | null, first: boolean) {
  if (first && game === 'zzz' && group === 'standard') return 50;
  return !first && group === 'beginner' ? null : cap;
}

// 표준정규 누적확률의 급수 전개. 양쪽 8σ 밖의 꼬리는 표시 정밀도보다 작다.
function percentile(z: number) {
  if (Math.abs(z) >= 8) return z > 0 ? 100 : 0;
  let sum = 0, term = z;
  for (let i = 3; i < 255 && sum + term !== sum; i += 2) {
    sum += term;
    term *= z * z / i;
  }
  const probability = 0.5 + sum * Math.exp(-z * z / 2) / Math.sqrt(2 * Math.PI);
  return 100 * Math.max(0, Math.min(1, probability));
}

function luck(kind: 'stack' | 'pickup', n: number, observed: number, expected: number, variance: number): Luck | null {
  if (!n) return null;
  const z = (kind === 'stack' ? expected - observed : observed - expected) / Math.sqrt(variance);
  return { n, observed, expected, z, percentile: percentile(z) };
}

export function comparisonSpread(percentile: number, peers: number) {
  const q = percentile / 100;
  return 100 * Math.sqrt(q * (1 - q) / peers);
}

function accountStats(game: GachaAccount['game'], banners: Banner[], milestones: Milestone[]) {
  let intervals = 0, total = 0, wins = 0, attempts = 0;
  let stackCount = 0, stackTotal = 0, stackExpected = 0, stackVariance = 0;
  let pickupExpected = 0, pickupVariance = 0;
  for (const { row, segment, previous } of milestones) {
    const type = bannerTypes[game][row.pool];
    if (segment && row.group !== 'other' && row.group !== 'ticket') {
      intervals++;
      total += segment.length;
      const limit = stackLimit(game, row.group, type[2], !previous);
      // 첫 보장이 끝난 초보자 배너의 추가 획득은 실제 평균에는 포함하고 이론 비교에서는 뺀다.
      const model = limit && distributions[game][limit];
      if (model) {
        stackCount++;
        stackTotal += segment.length;
        stackExpected += model.mean;
        stackVariance += model.variance;
      }
    }
    const result = row.pity?.result;
    if (type?.[3] && (result === 'win' || result === 'loss')) {
      if (result === 'win') wins++;
      attempts++;
      const p = type[3] / 100;
      pickupExpected += p;
      pickupVariance += p * (1 - p);
    }
  }
  let pricedPulls = 0, excludedPulls = 0, discountedPulls = 0;
  for (const { key, group, total } of banners) {
    if (group === 'bangboo' || group === 'ticket' || group === 'other') excludedPulls += total;
    else pricedPulls += total;
    // 초보자 전용 10회 뽑기만 8회분으로 계산한다. 젠존제 상시의 할인 사용 여부는 알 수 없다.
    if ((game === 'wuwa' && key === 'game:5') || (game === 'hsr' && key === 'game:2')) discountedPulls += total;
  }
  const currency = (pricedPulls - discountedPulls) * charge.perPull + discountedPulls * charge.discounted;
  return {
    intervals, average: intervals ? total / intervals : null,
    wins, attempts, winRate: attempts ? wins * 100 / attempts : null,
    stackLuck: luck('stack', stackCount, stackTotal, stackExpected, stackVariance),
    pickupLuck: luck('pickup', attempts, wins, pickupExpected, pickupVariance),
    pricedPulls, excludedPulls, discountedPulls, currency,
    won: pricedPulls ? Math.round(currency * charge.won / charge.currency) : null,
  };
}

export function buildHistory(account: GachaAccount) {
  const { game, records } = account;
  const labels = game === 'zzz' ? signals : stars;
  const pools = new Map<string, { group: string; label: string; knownRanks: boolean; pulls: Pull[] }>();
  const rows = records.map((record, index) => {
    const { banner_scheme, banner_type, rank } = record;
    const backup = banner_scheme === 'rng.moe';
    const pool = !backup ? `game:${banner_type}`
      : (game === 'zzz' && zzzBackup[banner_type]) || `backup:${banner_type}`;
    let banner = pools.get(pool);
    if (!banner) {
      const type = bannerTypes[game][pool];
      const [group, label] = type ?? ['other', backup ? `백업 유형 ${banner_type}` : `유형 ${banner_type}`];
      banner = { group, label, knownRanks: !backup || !!type, pulls: [] };
      pools.set(pool, banner);
    }
    const rankLabel = rank === null ? '미상'
      : banner.knownRanks && labels[rank] ? labels[rank]
      : `등급 ${rank}`;
    const row: Pull = {
      ...record, index, group: banner.group, pool, poolLabel: banner.label, rankLabel,
      top: banner.knownRanks && rank === (game === 'zzz' ? '4' : '5'),
      position: null, batchSize: 1, copy: null, pity: null,
    };
    banner.pulls.push(row);
    return row;
  });

  markCharacterCopies(game, rows);
  const banners: Banner[] = [];
  const milestones: Milestone[] = [];
  const unknown = (row: Pull) => row.rank === null || !labels[row.rank];
  const unordered = (row: Pull) => row.batchSize > 1 && row.position === null;
  for (const [key, { group, label, knownRanks, pulls }] of pools) {
    const type = bannerTypes[game][key];
    const cap = type?.[2] ?? null;
    const pickup = type?.[3];
    const firstCap = stackLimit(game, group, cap, true);
    // 커뮤니티의 확률 상승 추정 시점부터 5회는 주황, 그 이후는 빨강으로 표시한다.
    const soft = cap ? distributions[game][cap]?.soft ?? null : null;
    const late = soft === null ? null : soft + 5;
    // GET은 최신순이다. 원본 순번이 확인된 묶음에서만 첫 획득을 1로 표시한다.
    for (let start = 0; start < pulls.length;) {
      let end = start + 1;
      while (end < pulls.length && pulls[end].time === pulls[start].time) end++;
      const ordered = end - start > 1 && pulls.slice(start, end).every(r => r.order_known);
      for (let i = start; i < end; i++) {
        pulls[i].batchSize = end - start;
        if (ordered) pulls[i].position = end - i;
      }
      start = end;
    }

    const hits = pulls.flatMap((row, i) => row.top ? [i] : []);
    const latest = pulls[hits[0]] ?? null;
    const currentCap = latest ? cap : firstCap;
    const after = hits[0] ?? pulls.length;
    const target = latest && pickup && pickup !== 100 ? featured(game, latest) : null;
    // 초행길 워프는 5성 보장을 소진해도 총 50회까지 이용할 수 있다.
    const departure = game === 'hsr' && group === 'beginner';
    const ended = departure ? pulls.length >= 50
      : !!latest && (group === 'beginner' || group === 'ticket'
        || (game === 'wuwa' && (key === 'game:9' || (key === 'game:8' && target))));
    const spent = departure && !!latest;
    const reason = ended ? '배너 종료'
      : spent ? '첫 5성 보장 사용'
      : !knownRanks ? '등급 코드 기준 미확인'
      : !currentCap ? '보장 기준 미확인'
      : pulls.slice(0, after).some(unknown) ? '등급 미상 기록 포함'
      : after >= currentCap ? '보장 횟수 초과'
      : latest && unordered(latest) ? '동시각 획득 순서 미확인' : '';
    const next = ended ? ''
      : spent ? '추가 보장 없음'
      : pickup === 100 ? (group === 'bangboo' || group === 'standard' ? '선택 대상 확정' : '픽업 확정')
      : !pickup ? (game === 'zzz' && group === 'standard' && !latest ? '최초 50회 내 S급' : '')
      : reason || (latest && target === null) ? (game === 'hsr' ? `기본 ${pickup}/${100 - pickup} · 보장 미상` : '픽업 보장 미확인')
      : target === false ? '확천 · 픽업 확정' : `반천장 · ${pickup}/${100 - pickup}`;
    banners.push({
      key, group, label, total: pulls.length, latest,
      after: reason ? null : after, reason, cap: ended || spent ? null : currentCap,
      soft: currentCap === 50 ? null : soft, late: currentCap === 50 ? null : late, next,
    });

    hits.forEach((offset, i) => {
      const row = pulls[offset];
      const previous = pulls[hits[i + 1]] ?? null;
      // 첫 구간은 이 유형의 가장 오래된 저장 행 직전을 0스택으로 둔다.
      const limit = stackLimit(game, group, cap, !previous);
      const segment = pulls.slice(offset, hits[i + 1]);
      const reason = unordered(row) || (previous && unordered(previous)) ? '동시각 획득 순서 미확인'
        : segment.some(unknown) ? '등급 미상 기록 포함'
        : limit && segment.length > limit ? '보장 횟수 초과' : '';
      const tone = reason || !limit || group === 'ticket' ? null
        : segment.length === limit ? 'late'
        : limit === 50 || !soft || !late ? null
        : segment.length < soft ? 'early' : segment.length < late ? 'middle' : 'late';
      row.pity = {
        count: reason ? null : segment.length,
        tone,
        label: !tone ? null : segment.length === limit ? '천장'
          : tone === 'early' ? '비틱' : tone === 'middle' ? '확률업' : '천장급',
        result: resultFor(game, row, previous, pickup, !reason),
      };
      milestones.push({
        row, offset, previous: reason ? null : previous, segment: reason ? null : segment, reason,
      });
    });
  }

  // 새 획득이 추가되어도 기존 배너 간의 카드 순서는 유지한다.
  const keys = Object.keys(bannerTypes[game]);
  const priority = (b: Banner) => b.group === 'other' ? keys.length : keys.indexOf(b.key);
  banners.sort((a, b) => priority(a) - priority(b) || a.key.localeCompare(b.key, 'en', { numeric: true }) || a.key.localeCompare(b.key));
  const groups = Object.entries(groupNames).map(([key, label]) => ({
    key, label, total: banners.reduce((sum, b) => b.group === key ? sum + b.total : sum, 0),
  })).filter(group => group.total > 0);
  milestones.sort((a, b) => a.row.index - b.row.index);
  const present = new Set(rows.map(row => row.rankLabel));
  const order = new Set([...Object.values(labels).reverse(), ...present]);
  const ranks = [...order].filter(label => present.has(label));
  return { rows, groups, banners, ranks, milestones, stats: accountStats(game, banners, milestones) };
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

export function matchesPool(row: Pull, pool: string) {
  return !pool || row.group === pool || row.pool === pool;
}

export function filterHistory(rows: Pull[], filters: GachaFilters, today?: string) {
  const { pool, rank, period, search } = filters;
  const range = periodRange(period, today);
  const term = search.trim().toLowerCase();
  return rows.filter(row => {
    const day = row.time.slice(0, 10); // API에서 이미 호스트 현지 시각으로 변환했다.
    return matchesPool(row, pool) && (!rank || row.rankLabel === rank)
      && (!range || (day >= range.start && day <= range.end))
      && (!term || row.name?.toLowerCase().includes(term)
        || row.originalName?.toLowerCase().includes(term) || row.item_id?.toLowerCase().includes(term));
  });
}

export function summarize(rows: Pull[]) {
  const counts: Record<string, number> = {};
  for (const { rankLabel } of rows) counts[rankLabel] = (counts[rankLabel] ?? 0) + 1;
  return counts;
}
