import type { GachaAccount, NamedRecord } from './gachaHistory';
import wuwaLabels from './assets/gacha/wuwa/wuwa-labels.json';
import zzzLabels from './assets/gacha/zzz/zzz-labels.json';

// 빌드에 포함된 로컬 이미지 URL만 사용한다. 품목 ID는 앞자리 0을 포함해 원문 그대로 비교한다.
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

// 명조 공명자와 무기는 한국어로 표시하되 원래 이름으로도 찾을 수 있게 한다.
// 젠레스 존 제로는 원문이 비어 있고 그림이 있는 품목만 보완한다.
export function withItemNames(account: GachaAccount): GachaAccount {
  const { game } = account;
  if (game !== 'wuwa' && game !== 'zzz') return account;
  const labels: Record<string, string> = game === 'wuwa' ? wuwaLabels : zzzLabels;
  const records = account.records.map((record): NamedRecord => {
    const id = record.item_id;
    if (typeof id !== 'string' || !Object.prototype.hasOwnProperty.call(labels, id)) return record;
    const name = labels[id];
    if (game === 'wuwa') {
      return record.name === name ? record : { ...record, name, originalName: record.name };
    }
    return record.name || !itemArt(game, id) ? record : { ...record, name };
  });
  return { ...account, records };
}
