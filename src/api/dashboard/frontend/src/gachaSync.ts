type Account = { server: string; uid_masked: string };
export type ZzzSite = 'stardb' | 'rngmoe';
export type Receipt = Account & { changed: number; matched: number; held?: number };

let running = false;

async function post(action: 'sync' | 'connect', payload: object, site?: ZzzSite) {
  if (running) throw new Error('전용 Firefox에서 다른 작업을 진행하고 있어요.');
  running = true;
  const path = site ? 'zzz' : 'exilium';
  let message = action === 'connect'
    ? '연결 결과를 확인할 수 없어요. 호스트의 Firefox 창을 확인하세요.'
    : '반영 결과를 확인할 수 없어요. 다시 시도하기 전에 호스트와 사이트의 기록을 확인하세요.';
  try {
    // 연결과 동기화의 수명은 전용 Firefox를 관리하는 Windows 호스트가 소유한다.
    const response = await fetch('/api/gacha-history/' + path + '/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
      redirect: 'error', body: JSON.stringify({ site, ...payload }),
    });
    const body = await response.json();
    if (!response.ok) {
      if ([409, 422, 502, 503].includes(response.status) && typeof body?.detail === 'string'
          && /[가-힣]/.test(body.detail)) message = body.detail;
      throw new Error();
    }
    if (action === 'connect') {
      if (body?.connected !== true) throw new Error();
    } else if (typeof body?.server !== 'string' || !body.server ||
        typeof body.uid_masked !== 'string' || !body.uid_masked ||
        !Number.isSafeInteger(body.changed) || body.changed < 0 ||
        !Number.isSafeInteger(body.matched) || body.matched < 0 ||
        (site && (!Number.isSafeInteger(body.held) || body.held < 0))) {
      throw new Error();
    }
    return body;
  } catch {
    throw new Error(message);
  } finally {
    running = false;
  }
}

export async function connectSite(site?: ZzzSite): Promise<{ connected: true }> {
  return post('connect', {}, site);
}

export async function syncSite(direction: 'import' | 'export', account?: Account, site?: ZzzSite): Promise<Receipt> {
  if (!account && (site || direction === 'export')) throw new Error('먼저 계정을 선택하세요.');
  return post('sync', {
    direction, server: account?.server, uid_masked: account?.uid_masked,
    confirm_server: site === 'stardb' ? true : undefined,
  }, site);
}
