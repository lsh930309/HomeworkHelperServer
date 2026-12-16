type Account = { server: string; uid_masked: string };
type Result = Account & { changed: number; matched: number };

let running = false;

async function post(action: 'sync' | 'connect', payload: object) {
  if (running) throw new Error('EXILIUM 작업을 이미 진행하고 있어요.');
  running = true;
  let message = action === 'connect'
    ? 'EXILIUM 연결 결과를 확인할 수 없어요. 호스트의 Firefox 창을 확인하세요.'
    : '반영 결과를 확인할 수 없어요. 다시 시도하기 전에 호스트와 EXILIUM 기록을 확인하세요.';
  try {
    // 연결과 동기화의 수명은 전용 Firefox를 관리하는 Windows 호스트가 소유한다.
    const response = await fetch('/api/gacha-history/exilium/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
      redirect: 'error', body: JSON.stringify(payload),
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
        !Number.isSafeInteger(body.matched) || body.matched < 0) {
      throw new Error();
    }
    return body;
  } catch {
    throw new Error(message);
  } finally {
    running = false;
  }
}

export async function connectExilium(): Promise<{ connected: true }> {
  return post('connect', {});
}

export async function syncExilium(direction: 'import' | 'export', account?: Account): Promise<Result> {
  if (direction === 'export' && !account) throw new Error('먼저 소녀전선2 기록을 가져오세요.');
  return post('sync', account
    ? { direction, server: account.server, uid_masked: account.uid_masked }
    : { direction });
}
