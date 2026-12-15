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
export function catalogArt(game: string, id: string | null, variant: 'icon' | 'hero' = 'icon') {
  if (!['wuwa', 'zzz', 'gfl2'].includes(game) || typeof id !== 'string' || !/^[1-9]\d{0,19}$/.test(id)) return;
  if (variant !== 'icon' && variant !== 'hero') return;
  return `/api/dashboard/gacha-art/${game}/${id}/${variant}`;
}

// 도감은 표시·검색에만 사용한다. 이력에 없는 등급은 도감으로 채우지 않는다.
export function withItemNames(account: GachaAccount): GachaAccount {
  const { game, catalog } = account;
  if (game !== 'wuwa' && game !== 'zzz') return account;
  const labels: Record<string, string> = game === 'wuwa' ? wuwaLabels : zzzLabels;
  const records = account.records.map((record): NamedRecord => {
    const id = record.item_id;
    if (typeof id !== 'string') return record;
    const entry = catalog?.[id];
    if (entry && catalogArt(game, id) && (record.rank === null || record.rank === entry.rank)) {
      return { ...record, name: entry.name, originalName: record.name, catalogItem: entry };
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
