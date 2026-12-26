export type GachaRecord = {
  time: string;
  order_known?: true;
  banner_scheme: 'game' | 'rng.moe';
  banner_type: string;
  banner_id: string | null;
  item_id: string | null;
  name: string | null;
  rank: string | null;
  // 호스트가 획득 시점의 공개 일정이나 게임의 상시 품목 표와 대조한 결과. 생략은 추가 근거 없음, null은 판정 보류다.
  featured?: boolean | null;
};
type CatalogItem = { name: string; kind: 'character' | 'weapon'; rank: string; hero: boolean; icon?: false };
export type GachaAccount = {
  game: 'wuwa' | 'zzz' | 'hsr' | 'gfl2';
  server: string;
  uid_masked: string;
  collection_enabled: boolean;
  // 소녀전선2 발주 기록 자동 수집에 필요한 호스트 전용 CA가 신뢰 등록돼 있는지. 호스트가 확인한다.
  // 응답에 없으면(구버전 호스트·비 Windows) 미신뢰로 다룬다.
  capture_trusted?: boolean;
  records: GachaRecord[];
  catalog?: Record<string, CatalogItem>;
};

// 계정 선택 칩이 표시할 자동 수집 상태. 소녀전선2만 CA 신뢰 여부로 '켜기' 버튼과 '켜짐'을 가른다.
// off=꺼짐, enable=켜기 버튼, on=켜짐, backup=붕괴 스타레일 백업 보관.
export function autoCollectStatus(account: GachaAccount): 'off' | 'enable' | 'on' | 'backup' {
  if (account.game === 'hsr') return 'backup';
  if (!account.collection_enabled) return 'off';
  if (account.game === 'gfl2' && !account.capture_trusted) return 'enable';
  return 'on';
}
export type GachaHistory = { accounts: GachaAccount[] };

// 대시보드에서 등록할 수 있는 자동 수집 대상. 호스트 crud.set_gacha_history_target과 수집기가 받는 서버 코드다.
// 명조는 wuwa_history._SERVERS, 젠존제는 HoYoLAB이 UID로 판별하는 해외 서버, 소녀전선2는 자유 입력이다.
export type GachaTargetGame = 'wuwa' | 'zzz' | 'gfl2';
export const gachaTargetServers: Record<GachaTargetGame, [code: string, label: string][] | null> = {
  wuwa: [['asia', '아시아'], ['sea', '동남아시아'], ['hmt', '홍콩·마카오·대만']],
  zzz: [['prod_gf_jp', '아시아'], ['prod_gf_us', '미주'], ['prod_gf_eu', '유럽'], ['prod_gf_sg', '홍콩·마카오·대만']],
  gfl2: null,
};
export const isGachaTargetGame = (game: string): game is GachaTargetGame => game in gachaTargetServers;

// 입력이 호스트 계약에 맞을 때만 등록 본문을 만든다. 맞지 않으면 null이다.
export function gachaTargetPayload(game: string, server: string, uid: string) {
  if (!isGachaTargetGame(game)) return null;
  const choices = gachaTargetServers[game];
  server = server.trim();
  uid = uid.trim();
  const serverOk = choices ? choices.some(([code]) => code === server) : /^[A-Za-z0-9_-]+$/.test(server);
  if (!serverOk || !/^[0-9]+$/.test(uid) || !/[1-9]/.test(uid)) return null;
  return { game, server, uid };
}
export type GachaPeriod = '7d' | '30d' | 'month' | 'all';
export type GachaFilters = { period: GachaPeriod; pool: string; rank: string; search: string };

export type NamedRecord = GachaRecord & { originalName?: string | null; catalogItem?: CatalogItem };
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
  wuwa: '명조', zzz: '젠레스 존 제로', hsr: '붕괴: 스타레일', gfl2: '소녀전선2',
};

// 배너와 분류 이름은 게임마다 인게임 한국어 명칭을 쓰고 게임끼리 통일하지 않는다.
const groupNames = {
  character: '캐릭터', weapon: '무기', standard: '일반', bangboo: '「Bangboo」', beginner: '초보자', ticket: '감사 타겟 튜닝', other: '기타',
};
// 공통 이름과 다른 말을 쓰는 분류만 적는다. 스타레일의 두 분류는 유형이 하나뿐이고 분류 용어가 없어 유형 이름을 쓴다.
const gameGroupNames: Record<GachaAccount['game'], Partial<typeof groupNames>> = {
  wuwa: { standard: '레귤러' },
  zzz: { character: '에이전트', weapon: 'W-엔진' },
  hsr: { weapon: '광추', standard: '뭇별의 워프', beginner: '초행길 워프' },
  gfl2: { character: '인형' },
};
const groupNamesOf = (game: GachaAccount['game']) => ({ ...groupNames, ...gameGroupNames[game] });

// 선언 순서가 카드와 선택 목록의 순서다. 같은 분류에서도 서로 다른 유형은 독립 스택이다.
type BannerType = [group: keyof typeof groupNames, label: string, cap: number | null, pickup?: 50 | 75 | 100];
const bannerTypes: Record<GachaAccount['game'], Record<string, BannerType>> = {
  wuwa: {
    'game:1': ['character', '캐릭터 이벤트 튜닝', 80, 50],
    'game:2': ['weapon', '무기 이벤트 튜닝', 80, 100],
    'game:12': ['character', '여정이 남긴 캐릭터 튜닝', 80, 50],
    'game:13': ['weapon', '여정이 남긴 무기 튜닝', 80, 100],
    'game:3': ['standard', '캐릭터 레귤러 튜닝', 80],
    'game:4': ['standard', '무기 레귤러 튜닝', 80, 100],
    'game:10': ['character', '캐릭터 콜라보 튜닝', 80, 50],
    'game:11': ['weapon', '무기 콜라보 튜닝', 80, 100],
    'game:8': ['character', '캐릭터 새출발 튜닝', 80, 50],
    'game:9': ['weapon', '무기 새출발 튜닝', 80, 100],
    'game:5': ['beginner', '초보자 튜닝', 50],
    'game:6': ['beginner', '초보자 자유 선택 튜닝', 80, 100],
    'game:7': ['ticket', '감사 타겟 튜닝', 1],
  },
  zzz: {
    'game:2': ['character', '독점 채널', 90, 50],
    'game:3': ['weapon', 'W-엔진 채널', 80, 75],
    'game:102': ['character', '독점 재개봉', 90, 50],
    'game:103': ['weapon', 'W-엔진의 메아리', 80, 75],
    'game:1': ['standard', '일반 채널', 90],
    'game:5': ['bangboo', '「Bangboo」 채널', 80, 100],
  },
  // 호스트 GachaData 표와 실제 기록 대조로 확정한 값이다. 의상(9·10)은 천장 통계에서 제외한다.
  // 일반 발주는 픽업 대상이 없는 상시 배너다.
  gfl2: {
    'game:3': ['character', '지정 발주', 80, 50],
    'game:4': ['weapon', '군비 강화', 70, 75],
    'game:1': ['standard', '일반 발주', 80],
    'game:5': ['beginner', '초보자 발주', 50],
    'game:6': ['character', '선택 발주·인형', 80, 50],
    'game:7': ['weapon', '선택 발주·군비', 70, 75],
    'game:8': ['other', '미스터리 박스', null],
    'game:9': ['other', '의상 (유형 9)', null],
    'game:10': ['other', '의상 (유형 10)', null],
  },
  hsr: {
    'game:11': ['character', '캐릭터 이벤트 워프', 90, 50],
    'game:12': ['weapon', '광추 이벤트 워프', 80, 75],
    'game:1': ['standard', '뭇별의 워프', 90],
    'game:21': ['character', '캐릭터 콜라보 워프', 90, 50],
    'game:22': ['weapon', '광추 콜라보 워프', 80, 75],
    'game:2': ['beginner', '초행길 워프', 50],
  },
};
// 회차(banner_id)마다 따로 쌓이고 회차의 첫 최고 등급이 픽업 확정인 유형. 소녀전선2 선택형 배너다.
const roundTypes: Record<GachaAccount['game'], string[]> = { wuwa: [], zzz: [], hsr: [], gfl2: ['6', '7'] };
// 첫 최고 등급 보장을 소진해도 이 횟수까지 이용하는 초보자 배너.
const beginnerTotal: Partial<Record<GachaAccount['game'], number>> = { hsr: 50, gfl2: 50 };
// 회차 키(game:6:<banner_id>)도 유형 키(game:6)의 규칙을 쓴다.
const typeKey = (key: string) => key.split(':', 2).join(':');
const typeOf = (game: GachaAccount['game'], key: string): BannerType | undefined =>
  bannerTypes[game][typeKey(key)];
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

// 호스트가 공개 일정·게임 표와 대조해 featured를 붙이는 유형이다.
// 소녀전선2 한정 발주는 상시 품목이 나오면 false, 그 밖의 5성은 true다.
const featuredEvidence: Record<GachaAccount['game'], string[]> = {
  wuwa: ['game:1'], zzz: ['game:2', 'game:3'], gfl2: ['game:3', 'game:4', 'game:6', 'game:7'], hsr: [],
};

function featured(game: GachaAccount['game'], row: Pull): boolean | null {
  const { item_id: id, banner_id: banner, group } = row;
  if (!id) return null;
  if (game === 'hsr') {
    if (row.pool === 'game:11') return standardCharacters.has(id) ? false : eventCharacters.has(id) ? true : null;
    if (row.pool === 'game:12') return standardCones.has(id) ? false : id === '23001' ? true : null;
    return null;
  }
  const evidence = featuredEvidence[game].includes(typeKey(row.pool)) ? row.featured : undefined;
  let known: boolean | null = null;
  if (game === 'wuwa') {
    known = standardResonators.has(id) ? false : eventResonators.has(id) ? true : null;
  } else if (game === 'zzz') {
    // 기존 전용 W-엔진과 에이전트의 대응은 확인된 목록을 조회할 때만 사용한다.
    const agent = group !== 'weapon' ? id : /^14\d{3}$/.test(id) ? id.slice(2) + '1' : '';
    if (customAgents.has(agent)) {
      // 맞춤 변조 후보는 공개 일정만으로 개인 선택을 추정하지 않는다.
      if (!banner || !/^[23]0010\d{2}$/.test(banner)) return null;
      const phase = Number(banner) - (group === 'weapon' ? 3001000 : 2001000);
      if (phase < 1 || phase > 73) return null;
      known = phase < 61;
    } else {
      known = standardAgents.has(agent) ? false : eventAgents.has(agent) ? true : null;
    }
  }
  if (evidence === undefined) return known;
  if (known !== null && known !== evidence) return null;
  return evidence;
}

// prior는 직전 최고 등급의 픽업 여부다. 사슬의 첫 획득은 저장 시작점의 상태를 받는다.
function resultFor(row: Pull, target: boolean | null, prior: boolean | null,
                   pickup: BannerType[3], knownInterval: boolean): Pity['result'] {
  if (row.group === 'other') return 'unknown';
  if (!pickup || pickup === 100) return null;
  if (!knownInterval || target === null) return 'unknown';
  if (!target) return 'loss';
  return prior === null ? 'unknown' : prior ? 'win' : 'guaranteed';
}

// 배너와 무관하게 품목 번호로 구분한다. 같은 상시 배너에도 캐릭터와 무기가 섞인다.
// 소녀전선2는 한국판 품목 표가 확인한 종류만 사용한다.
const characterIds = { wuwa: /^1[1-6]\d{2}$/, zzz: /^1\d{2}1$/, hsr: /^1\d{3}$/ };

function markCharacterCopies(game: GachaAccount['game'], rows: Pull[]) {
  const characters = new Map<string, Pull[]>();
  for (let i = rows.length - 1; i >= 0; i--) {
    const row = rows[i];
    const id = row.item_id;
    if (!id || row.group === 'bangboo' || row.group === 'other') continue;
    if (game === 'gfl2' ? row.catalogItem?.kind !== 'character' : !characterIds[game].test(id)) continue;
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
      // 명조와 소녀전선2의 순번은 같은 배너 안에서만 유효하다. 모호해도 다음 획득 차수에는 모두 센다.
      if (end - start === 1 || copies.slice(start, end).every(row =>
        row.order_known && ((game !== 'wuwa' && game !== 'gfl2') || row.pool === copies[start].pool))) {
        for (let i = start; i < end; i++) {
          copies[i].copy = i === 0 ? '명함' : i <= 6 ? `${i}돌`
            : game === 'gfl2' ? '잉여 파편' : `${i + 1}번째 획득`;
        }
      }
      start = end;
    }
  }
}

// 한국 일반 충전 묶음 기준의 재화 가치다. 실제 결제 금액이나 최초 충전 보너스를 추정하지 않는다.
const commonCharge = { perPull: 160, discounted: 128, won: 119000, currency: 8080 };
const charges = {
  wuwa: { ...commonCharge, discountPool: 'game:5' },
  zzz: { ...commonCharge, discountPool: null },
  hsr: { ...commonCharge, discountPool: 'game:2' },
  // 소녀전선2는 일반 충전 6,480 + 상시 추가 1,600을 기준으로 추산한다. 초보자 10회에는 8장을 쓴다.
  gfl2: { perPull: 150, discounted: 120, won: 130000, currency: 8080, discountPool: 'game:5' },
};

// 일반 구간은 종합 확률의 역수, 첫 50회 보장은 기본 확률로 50회까지 누적한 기대 횟수다.
function firstFifty(base: number) {
  return { soft: null, mean: (1 - (1 - base) ** 50) / base };
}
const hoyo90 = { soft: 74, mean: 1 / 0.016 };
const hoyo50 = firstFifty(0.006);
type StackRules = Partial<Record<number, { soft: number | null; mean: number }>>;
const stackRules: Record<GachaAccount['game'], StackRules> = {
  wuwa: { 50: firstFifty(0.008), 80: { soft: 66, mean: 1 / 0.018 } },
  zzz: { 50: hoyo50, 80: { soft: 65, mean: 1 / 0.02 }, 90: hoyo90 },
  // 한국판 군비 강화와 선택 발주·군비는 50회, 지정·일반 발주와 선택 발주·인형은 58회 연속 미획득한 다음 회부터 확률이 오른다.
  gfl2: { 70: { soft: 51, mean: 1 / 0.0218 }, 80: { soft: 59, mean: 1 / 0.0189 } },
  hsr: { 50: hoyo50, 80: { soft: 66, mean: 1 / 0.0187 }, 90: hoyo90 },
};

function stackLimit(game: GachaAccount['game'], group: string, cap: number | null, first: boolean) {
  if (first && game === 'zzz' && group === 'standard') return 50;
  return !first && group === 'beginner' ? null : cap;
}

function stackLuck(n: number, observed: number, expected: number) {
  if (!n) return null;
  // 화면에 표시하는 두 평균을 0.1회 단위로 빼야 표시값과 차이가 일치한다.
  const tenths = (total: number) => Number((total / n).toFixed(1)) * 10;
  return { n, observed, expected, deltaPulls: (tenths(observed) - tenths(expected)) / 10 };
}

function pickupLuck(n: number, observed: number, expected: number) {
  if (!n) return null;
  return { n, observed, expected, deltaPp: 100 * (observed - expected) / n };
}

export type Luck = NonNullable<ReturnType<typeof stackLuck> | ReturnType<typeof pickupLuck>>;

function modelStats(game: GachaAccount['game'], banners: Banner[], milestones: Milestone[], pickup: BannerType[3]) {
  let intervals = 0, total = 0, wins = 0, attempts = 0;
  let stackCount = 0, stackTotal = 0, stackExpected = 0;
  let pickupCount = 0, pickupTotal = 0, pickupExpected = 0;
  const competing = pickup === 50 || pickup === 75;
  // 픽업 한 번에 드는 최대 횟수. 반천에서 시작하면 픽뚫과 확천이 모두 보장 상한까지 갈 수 있다.
  const worst: number[] = [];
  // 배너별로 직전 픽업 다음부터 쌓인 뽑기 수. 직전 픽업을 확정할 수 없으면 값이 없다.
  const sincePickup = new Map<string, number>();
  // 획득 내역은 최신순이라 오래된 획득부터 이어 간다.
  for (const { row, segment, previous } of [...milestones].reverse()) {
    const limit = stackLimit(game, row.group, typeOf(game, row.pool)?.[2] ?? null, !previous);
    const rule = limit && stackRules[game][limit];
    if (segment) {
      intervals++;
      total += segment.length;
      // 초보자 추가 획득과 소녀전선2 초보자 발주처럼 기댓값 규칙이 없는 구간도 실제 평균에는 포함한다.
      if (rule) {
        stackCount++;
        stackTotal += segment.length;
        stackExpected += rule.mean;
      }
    }
    const result = row.pity?.result;
    if (result === 'win') wins++;
    if (result === 'win' || result === 'loss') attempts++;
    if (!competing) continue;
    // 직전 획득 없이 확정인 것은 회차별 유형의 첫 획득뿐이다. 이때만 직전 픽업 없이도 시작점을 안다.
    const opening = !previous && result === 'guaranteed';
    const start = opening ? 0 : sincePickup.get(row.pool);
    const pulls = start === undefined || !segment || result === 'unknown' ? null : start + segment.length;
    if (featured(game, row)) {
      if (pulls !== null && limit && rule) {
        pickupCount++;
        pickupTotal += pulls;
        // 반천에서 시작하면 픽뚫 확률만큼 확천 구간이 한 번 더 필요하다.
        pickupExpected += rule.mean * (opening ? 1 : 2 - pickup / 100);
        worst.push(limit * (opening ? 1 : 2));
      }
      sincePickup.set(row.pool, 0);
    } else if (pulls !== null) {
      sincePickup.set(row.pool, pulls);
    } else {
      sincePickup.delete(row.pool);
    }
  }
  // 완결 구간이 없으면 각 배너에서 다음에 완결될 구간의 값을 쓴다.
  if (competing && !worst.length) for (const { key, latest } of banners) {
    const cap = typeOf(game, key)?.[2];
    if (cap) worst.push(cap * (!latest && roundTypes[game].includes(key.split(':')[1]) ? 1 : 2));
  }
  return {
    intervals, average: intervals ? total / intervals : null,
    competing, wins, attempts, winRate: attempts ? wins * 100 / attempts : null,
    stackLuck: stackLuck(stackCount, stackTotal, stackExpected),
    pickupLuck: competing ? pickupLuck(attempts, wins, attempts * pickup / 100) : null,
    // 픽업 한 번을 얻기까지의 비용. 픽뚫과 그 뒤의 확천을 한 구간으로 합친다.
    pickupCost: stackLuck(pickupCount, pickupTotal, pickupExpected),
    pickupWorst: worst.length ? { min: Math.min(...worst), max: Math.max(...worst) } : null,
  };
}

export function selectionStats(game: GachaAccount['game'], banners: Banner[], milestones: Milestone[], pool: string) {
  const charge = charges[game];
  const models = new Map<string, { label: string; pickup: BannerType[3] }>();
  let currency = 0;
  for (const banner of banners) {
    const { key, group, label, total } = banner;
    if (!matchesPool(banner, pool) || group === 'ticket' || group === 'other') continue;
    // 캐릭터와 무기는 분류별로 같은 확률을 쓴다. 상시·초보자는 같은 분류 안에서도 규칙이 다르다.
    const pickup = typeOf(game, key)?.[3];
    if (pool !== key && (group === 'character' || group === 'weapon')) {
      models.set(group, { label: groupNamesOf(game)[group], pickup });
    } else {
      models.set(key, { label, pickup });
    }
    if (group === 'bangboo') continue;
    // 최고 등급 획득 전까지 쌓이는 뽑기도 환산한다. 젠존제 상시의 할인 사용 여부는 알 수 없다.
    currency += total * (key === charge.discountPool ? charge.discounted : charge.perPull);
  }
  return {
    models: Array.from(models, ([key, { label, pickup }]) => ({
      key, label, ...modelStats(game, banners.filter(b => matchesPool(b, key)),
        milestones.filter(hit => matchesPool(hit.row, key)), pickup),
    })),
    won: currency ? Math.round(currency * charge.won / charge.currency) : null,
  };
}

export function buildHistory(account: GachaAccount) {
  const { game, records } = account;
  const labels = game === 'zzz' ? signals : stars;
  const pools = new Map<string, { group: string; label: string; knownRanks: boolean; pulls: Pull[] }>();
  const rows = records.map((record, index) => {
    const { banner_scheme, banner_type, rank } = record;
    const backup = banner_scheme === 'rng.moe';
    const base = !backup ? `game:${banner_type}`
      : (game === 'zzz' && zzzBackup[banner_type]) || `backup:${banner_type}`;
    // 회차별 카운터를 쓰는 유형은 banner_id가 있을 때만 회차로 나누고, 없으면 유형 단위로 묶는다.
    const round = roundTypes[game].includes(banner_type) && record.banner_id;
    const pool = round ? base + ':' + round : base;
    let banner = pools.get(pool);
    if (!banner) {
      const type = bannerTypes[game][base];
      const [group, label] = type ?? ['other', backup ? `백업 유형 ${banner_type}` : `유형 ${banner_type}`];
      banner = { group, label: round ? label + ' · ' + round : label, knownRanks: !backup || !!type, pulls: [] };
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
    const type = typeOf(game, key);
    const cap = type?.[2] ?? null;
    const pickup = type?.[3];
    const firstCap = stackLimit(game, group, cap, true);
    // 확률 상승 시작부터 5회는 주황, 그 이후는 빨강으로 표시한다.
    const soft = cap ? stackRules[game][cap]?.soft ?? null : null;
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
    const targets = hits.map(i => pickup && pickup !== 100 ? featured(game, pulls[i]) : null);
    // 최신순에서 바로 다음 행이 직전 획득이다. 픽뚫 직후의 비픽업은 확정 보장과 모순된다.
    for (let i = 0; i < targets.length - 1; i++) {
      if (targets[i] === false && targets[i + 1] === false) targets[i] = null;
    }
    // 사슬 끝에 저장 시작점의 상태를 둔다. 회차별 유형은 회차의 첫 최고 등급이 픽업 확정이라 픽뚫 직후와 같고,
    // 그 밖의 유형은 반천으로 가정한다. 같은 유형의 회차가 바뀌어도 보장을 재설정하지 않는다.
    targets.push(!roundTypes[game].includes(pulls[0].banner_type));
    const target = targets[0];
    // 초행길 워프·소전2 초보자 발주는 5성 보장을 소진해도 총 횟수까지 이용할 수 있다.
    const departure = group === 'beginner' && beginnerTotal[game];
    const ended = departure ? pulls.length >= departure
      : !!latest && (group === 'beginner' || group === 'ticket'
        || (game === 'wuwa' && (key === 'game:9' || (key === 'game:8' && target))));
    const spent = !!departure && !!latest;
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
      : reason || target === null ? (game === 'hsr' ? `기본 ${pickup}/${100 - pickup} · 보장 미상` : '픽업 보장 미확인')
      : target === false ? '확천 · 픽업 확정' : `반천장 · ${pickup}/${100 - pickup}`;
    banners.push({
      key, group, label, total: pulls.length, latest,
      after: reason ? null : after, reason, cap: ended || spent ? null : currentCap, next,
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
        result: resultFor(row, targets[i], targets[i + 1], pickup, !reason),
      };
      milestones.push({
        row, offset, previous: reason ? null : previous, segment: reason ? null : segment, reason,
      });
    });
  }

  // 새 획득이 추가되어도 기존 배너 간의 카드 순서는 유지한다.
  const keys = Object.keys(bannerTypes[game]);
  const priority = (b: Banner) => b.group === 'other' ? keys.length : keys.indexOf(typeKey(b.key));
  banners.sort((a, b) => priority(a) - priority(b) || a.key.localeCompare(b.key, 'en', { numeric: true }) || a.key.localeCompare(b.key));
  const groups = Object.entries(groupNamesOf(game)).map(([key, label]) => ({
    key, label, total: banners.reduce((sum, b) => b.group === key ? sum + b.total : sum, 0),
  })).filter(group => group.total > 0);
  milestones.sort((a, b) => a.row.index - b.row.index);
  const present = new Set(rows.map(row => row.rankLabel));
  const order = new Set([...Object.values(labels).reverse(), ...present]);
  const ranks = [...order].filter(label => present.has(label));
  return { rows, groups, banners, ranks, milestones };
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

export function matchesPool(row: Pull | Banner, pool: string) {
  return !pool || row.group === pool || ('pool' in row ? row.pool : row.key) === pool;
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
