import type { GachaAccount } from './gachaHistory';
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

// 원본 계정은 그대로 두고, 화면과 검색이 같은 도감 이름을 사용하게 한다.
export function withItemNames(account: GachaAccount): GachaAccount {
  if (account.game !== 'zzz') return account;
  const labels: Record<string, string> = zzzLabels;
  const records = account.records.map(record => {
    const id = record.item_id;
    if (record.name || !id || !Object.prototype.hasOwnProperty.call(labels, id)
      || !itemArt(account.game, id)) return record;
    return { ...record, name: labels[id] };
  });
  return { ...account, records };
}
