import type { GachaAccount, NamedRecord } from './gachaHistory';
import wuwaLabels from './assets/gacha/wuwa/wuwa-labels.json';
import zzzLabels from './assets/gacha/zzz/zzz-labels.json';

// 번들은 품목 ID를 앞자리 0까지 원문 그대로 비교한다.
const files = import.meta.glob<string>('./assets/gacha/*/*.{png,webp,jpg}', {
  eager: true, import: 'default', query: '?url&no-inline',
});

function image(game: string, name: string): string | undefined {
  const path = `./assets/gacha/${game}/${game}-${name}`;
  return files[path + '.webp'] ?? files[path + '.png'] ?? files[path + '.jpg'];
}

export function gameLogo(game: string) {
  return image(game, 'logo');
}

export function itemArt(game: string, id: string | null, kind: 'item' | 'hero' = 'item') {
  return typeof id === 'string' && id ? image(game, `${kind}-${id}`) : undefined;
}

// 호스트 도감 주소에는 이력의 이름이나 외부 URL을 사용하지 않는다.
function catalogPath(game: string, id: string | null) {
  if (!['wuwa', 'zzz', 'gfl2'].includes(game) || typeof id !== 'string' || !/^[1-9]\d{0,19}$/.test(id)) return;
  return `/api/dashboard/gacha-art/${game}/${id}`;
}

export function catalogArt(game: string, id: string | null, variant: 'icon' | 'hero' = 'icon') {
  if (variant !== 'icon' && variant !== 'hero') return;
  const path = catalogPath(game, id);
  return path && `${path}/${variant}`;
}

const bundledLabels = { wuwa: wuwaLabels, zzz: zzzLabels, gfl2: {} };

type Catalog = NonNullable<GachaAccount['catalog']>;

// 열린 계정에서 누락된 품목만 로컬로 확인한다. 이력 전체를 다시 받지 않는다.
export function watchCatalog({ game, catalog, records }: GachaAccount, apply: (items: Catalog) => void) {
  if (game === 'hsr') return () => {};
  const labels = bundledLabels[game];
  const ranks = new Map<string, Set<string>>();
  for (const { item_id: id, rank } of records) {
    if (!id || !catalogPath(game, id)) continue;
    // 명조·젠존제 내장 목록에서는 캐릭터만 네 자리다. 무기·방부와 큰 그림이 있는 캐릭터는 제외한다.
    if (Object.prototype.hasOwnProperty.call(labels, id) && (id.length !== 4 || itemArt(game, id, 'hero'))) continue;
    const item = catalog?.[id];
    if (item && item.icon !== false && (item.kind !== 'character' || item.hero)) continue;
    if (!ranks.has(id)) ranks.set(id, new Set());
    if (rank !== null) ranks.get(id)!.add(rank);
    if (item) ranks.get(id)!.add(item.rank);
  }
  const slow = 15 * 60_000;
  const now = Date.now();
  const pending = [...ranks].filter(([, seen]) => seen.size <= 1).map(([id, seen]) => {
    const item = catalog?.[id];
    const heroOnly = item ? item.icon !== false : Object.prototype.hasOwnProperty.call(labels, id);
    const delay = heroOnly ? slow : 2_000;
    return { id, seen, delay, due: now + delay, heroOnly };
  });
  if (!pending.length) return () => {};

  let timer: number;
  let active: AbortController | undefined;
  function schedule() {
    if (!pending.length || document.hidden) return;
    pending.sort((a, b) => a.due - b.due);
    timer = window.setTimeout(check, Math.max(0, pending[0].due - Date.now()));
  }
  async function check() {
    if (document.hidden) return;
    const controller = active = new AbortController();
    const due = Math.max(Date.now(), pending[0].due);
    const batch = pending.slice(0, 4).filter(job => job.due <= due);
    const updates: Catalog = {};
    timer = window.setTimeout(() => controller.abort(), 10_000);
    const responses = await Promise.all(batch.map(async ({ id }) => {
      try {
        const response = await fetch(catalogPath(game, id)!, { signal: controller.signal, redirect: 'error' });
        if (response.ok) return await response.json() as Catalog[string];
      } catch { /* 로컬 API가 다시 준비될 때까지 기존 표시를 유지한다. */ }
    }));
    if (active !== controller) return;
    window.clearTimeout(timer);
    active = undefined;
    pending.splice(0, batch.length);
    batch.forEach((job, i) => {
      const { id, seen } = job;
      const item = !controller.signal.aborted && responses[i];
      if (item && typeof item.name === 'string' && item.name.trim() && typeof item.hero === 'boolean'
          && (item.kind === 'weapon' || item.kind === 'character') && typeof item.rank === 'string') {
        if (seen.size && !seen.has(item.rank)) return;
        if (!job.heroOnly || item.hero) updates[id] = item;
        if (item.kind === 'weapon' || item.hero) return;
        job.heroOnly = true;
      }
      job.delay = job.heroOnly ? slow : Math.min(slow, job.delay * 2);
      job.due = Date.now() + job.delay;
      pending.push(job);
    });
    if (Object.keys(updates).length) apply(updates);
    schedule();
  }
  function visibility() {
    window.clearTimeout(timer);
    active?.abort();
    active = undefined;
    schedule();
  }
  document.addEventListener('visibilitychange', visibility);
  schedule();
  return () => {
    document.removeEventListener('visibilitychange', visibility);
    window.clearTimeout(timer);
    active?.abort();
    active = undefined;
  };
}

// 도감은 표시·검색에 사용한다. 원본이 등급을 주지 않는 소녀전선2만 빈 등급을 도감 등급으로 채운다.
export function withItemNames(account: GachaAccount): GachaAccount {
  const { game, catalog } = account;
  if (game === 'hsr') return account;
  const labels: Record<string, string> = bundledLabels[game];
  const records = account.records.map((record): NamedRecord => {
    const id = record.item_id;
    if (typeof id !== 'string') return record;
    const entry = catalog?.[id];
    if (entry && catalogPath(game, id) && (record.rank === null || record.rank === entry.rank)) {
      const rank = record.rank ?? (game === 'gfl2' ? entry.rank : null);
      return { ...record, rank, name: entry.name, originalName: record.name, catalogItem: entry };
    }
    if (!Object.prototype.hasOwnProperty.call(labels, id)) return record;
    const name = labels[id];
    if (game === 'wuwa') {
      return record.name === name ? record : { ...record, name, originalName: record.name };
    }
    return record.name || !itemArt(game, id) ? record : { ...record, name };
  });
  return { ...account, records };
}
