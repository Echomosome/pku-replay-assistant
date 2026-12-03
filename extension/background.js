importScripts('core.js');
const BASE = 'http://127.0.0.1:8765';
const API = 'https://yjapise.pku.edu.cn/courseapi/v2/';
const protectSettings = chrome.storage.local.setAccessLevel({accessLevel: 'TRUSTED_CONTEXTS'});
chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());

class PlatformError extends Error {
  constructor(message, code, httpStatus) {
    super(message); this.code = code; this.httpStatus = httpStatus;
  }
}

async function cookieScope(sender) {
  if (Number.isInteger(sender.tab?.id)) {
    const stores = await chrome.cookies.getAllCookieStores();
    const store = stores.find(s => s.tabIds.includes(sender.tab.id));
    if (!store) throw new Error('无法确定当前播放器的浏览器会话，请从教学网重新打开本课。');
    return {storeId: store.id};
  }
  return {};
}

async function authCookies(sender) {
  const parentPermission = await chrome.permissions.contains({
    permissions: ['cookies'], origins: ['*://pku.edu.cn/*']
  });
  const scope = await cookieScope(sender);
  if (!parentPermission) return {parentPermission, scope, cookies: [], candidates: [], partitionQuery: 'not_checked'};

  // Domain lookup includes every path, rather than only cookies visible at API host '/'.
  // Read only the authentication cookie, and only accept the observed auth/player domains.
  const details = {name: '_token', domain: 'pku.edu.cn', ...scope};
  const regular = await chrome.cookies.getAll(details);
  let partitioned = [], partitionQuery = 'supported';
  try {
    // All supported player/Blackboard frames share this schemeful PKU top-level site.
    // Never search cookies belonging to arbitrary embedding sites.
    partitioned = await chrome.cookies.getAll({...details, partitionKey: {topLevelSite: 'https://pku.edu.cn'}});
  } catch {
    partitionQuery = 'unavailable';
  }
  const allowed = new Set(['pku.edu.cn', 'yjapise.pku.edu.cn', 'onlineroomse.pku.edu.cn']);
  const cookies = [], identities = new Set();
  for (const c of [...partitioned, ...regular]) {
    if (c.name !== '_token' || !allowed.has(c.domain.replace(/^\./, ''))) continue;
    const id = JSON.stringify([c.domain, c.path, c.partitionKey || null, c.value]);
    if (!identities.has(id)) { identities.add(id); cookies.push(c); }
  }
  const candidates = [], seen = new Set();
  for (const c of cookies) {
    try {
      const jwt = PKU.extractJWT(c.value);
      if (!seen.has(jwt)) { seen.add(jwt); candidates.push(jwt); }
    } catch { /* A malformed/obsolete cookie must not hide a subsequent usable cookie. */ }
  }
  return {parentPermission, scope, cookies, candidates, partitionQuery};
}

async function authStatus(sender) {
  const a = await authCookies(sender);
  return {
    extension_version: chrome.runtime.getManifest().version,
    parent_permission: a.parentPermission,
    store_id: a.scope.storeId || 'current',
    visible_cookie_count: a.cookies.length,
    usable_jwt_count: a.candidates.length,
    partition_query: a.partitionQuery,
    cookie_scopes: a.cookies.map(c => ({domain: c.domain, path: c.path,
      httpOnly: Boolean(c.httpOnly), secure: Boolean(c.secure), partitioned: Boolean(c.partitionKey)}))
  };
}

function playerContext(sender) {
  const u = new URL(sender.url || '');
  if (u.origin !== 'https://onlineroomse.pku.edu.cn' || u.pathname !== '/player') throw new Error('请在教学网的真实播放器内操作。');
  const get = name => u.searchParams.get(name) || '';
  const course = get('course_id'), sub = get('sub_id');
  if (!/^\d{1,20}$/.test(course) || !/^\d{1,20}$/.test(sub)) throw new Error('播放器 URL 缺少 course_id 或 sub_id。');
  return {course, sub, key: `${course}:${sub}`, app: get('app_id'), auth: get('auth_data')};
}
async function local(path, method = 'GET', body) {
  await protectSettings;
  const {pairingToken = ''} = await chrome.storage.local.get('pairingToken');
  if (!pairingToken) throw new Error('请先点击扩展图标，填写本机配对令牌。');
  let r;
  try {
    r = await fetch(BASE + path, {method, headers: {'Authorization': `Bearer ${pairingToken}`, 'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(20000), cache: 'no-store'});
  } catch { throw new Error('无法连接本机服务；请确认服务运行在 127.0.0.1:8765，且扩展获得了本地网络访问权限。'); }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || `本机服务 HTTP ${r.status}`);
  return data;
}
async function platform(path, params, jwt) {
  const url = new URL(path, API);
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v);
  let r;
  try { r = await fetch(url, {headers: {'Authorization': `Bearer ${jwt}`}, credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(20000)}); }
  catch { throw new Error('教学网接口网络请求失败，请重新打开课程播放页。'); }
  if (!r.ok) throw new PlatformError(`教学网接口 HTTP ${r.status}。`, undefined, r.status);
  let data;
  try { data = await r.json(); } catch { throw new Error('教学网未返回 JSON，可能登录已过期。'); }
  if (Number(data.code) !== 0) throw new PlatformError(`教学网接口 code ${String(data.code).slice(0,12)}；请刷新该课次的授权页面。`, Number(data.code));
  return data;
}
async function metadata(sender) {
  const c = playerContext(sender);
  if (!c.app || !c.auth) throw new Error('缺少 app_id/auth_data，请从教学网录播列表重新点击“观看”。');
  const auth = await authCookies(sender);
  if (!auth.parentPermission) throw new Error('扩展缺少 pku.edu.cn 父域 Cookie 权限。请在扩展管理页启用更新后的扩展并批准站点访问。');
  if (!auth.cookies.length) throw new Error('当前浏览器会话未读到 _token。请在扩展设置中点击“检查教学网登录”查看脱敏诊断。');
  if (!auth.candidates.length) throw new Error('已读到 _token，但未找到可用 JWT。请在扩展设置中点击“检查教学网登录”。');
  let result, jwt, lastError;
  for (const candidate of auth.candidates) {
    try {
      result = await platform('schedule/get-sub-info-by-auth-data', {
        all: '1', course_id: c.course, sub_id: c.sub, with_sub_data: '1', app_id: c.app, auth_data: c.auth
      }, candidate);
      jwt = candidate;
      break;
    } catch (e) {
      const authFailure = e instanceof PlatformError && ([401, 403].includes(e.httpStatus) || e.code === 102);
      if (!authFailure) throw e;
      lastError = e;
    }
  }
  if (!result) throw lastError || new Error('教学网认证未成功。');
  const row = result.list?.find(x => String(x.sub_id) === c.sub);
  if (!row) throw new Error('初始化接口未返回当前课次，未使用其他课次媒体。');
  let transcript = {status: 'unknown', count: 0};
  try {
    const t = await platform('web-socket/search-trans-result', {sub_id: c.sub, format: 'json'}, jwt);
    const count = (t.list || []).reduce((n, x) => n + (Array.isArray(x.all_content) ? x.all_content.filter(s => String(s.zhtext || s.entext || '').trim()).length : 0), 0);
    transcript = {status: count ? 'available_unverified' : 'empty', count};
  } catch { transcript = {status: 'unavailable', count: 0}; }
  return {course_id: c.course, sub_id: c.sub, title: `${row.title || ''} ${row.sub_title || ''}`.trim(),
    media: PKU.normalizeMedia(row.sub_content), platform_transcript: transcript};
}
async function dispatch(msg, sender) {
  if (sender.id !== chrome.runtime.id || !msg || typeof msg.action !== 'string') throw new Error('无效扩展消息。');
  if (msg.action === 'OPEN_OPTIONS') { await chrome.runtime.openOptionsPage(); return {}; }
  const isOptions = sender.url === chrome.runtime.getURL('options.html');
  if (isOptions) {
    if (msg.action === 'PAIR') {
      const token = String(msg.token || '').trim();
      if (!/^[A-Za-z0-9_-]{20,200}$/.test(token)) throw new Error('令牌格式不正确。');
      await protectSettings;
      await chrome.storage.local.set({pairingToken: token});
      return local('/health');
    }
    if (msg.action === 'HEALTH') return local('/health');
    if (msg.action === 'AUTH_STATUS') return authStatus(sender);
    throw new Error('设置页不支持此操作。');
  }
  const c = playerContext(sender);
  if (msg.action === 'META') return metadata(sender);
  if (msg.action === 'HEALTH') return local('/health');
  if (msg.action === 'LOAD') return local('/v1/lessons/' + c.key);
  if (msg.action === 'SAVE') {
    const doc = msg.document;
    if (String(doc?.course_id) !== c.course || String(doc?.sub_id) !== c.sub) throw new Error('字幕与当前课次不一致。');
    return local('/v1/lessons/' + c.key, 'PUT', {document: doc, revision: msg.revision});
  }
  if (msg.action === 'JOBS') {
    const r = await local('/v1/jobs');
    return {jobs: r.jobs.filter(x => x.lesson_key === c.key)};
  }
  if (msg.action === 'CANCEL') {
    if (!/^[a-f0-9]{32}$/.test(msg.job)) throw new Error('无效任务 ID。');
    const r = await local('/v1/jobs/' + msg.job);
    if (r.lesson_key !== c.key) throw new Error('此任务不属于当前课次。');
    return local('/v1/jobs/' + msg.job, 'POST', {});
  }
  if (msg.action === 'ASR') {
    // Re-resolve from the live authorized page; never accept an arbitrary media URL from a page message.
    const meta = await metadata(sender);
    const selected = meta.media.find(x => x.url === msg.url);
    if (!selected) throw new Error('媒体授权已变化；请重新检测媒体。');
    const scope = await cookieScope(sender);
    const cookies = await chrome.cookies.getAll({url: selected.url, ...scope});
    const cookie = cookies.map(x => `${x.name}=${x.value}`).join('; ');
    return local('/v1/jobs', 'POST', {kind: 'asr', course_id: c.course, sub_id: c.sub,
      title: meta.title, url: selected.url, media_type: selected.type, cookie});
  }
  if (msg.action === 'NOTES') return local('/v1/jobs', 'POST', {kind: 'notes', course_id: c.course, sub_id: c.sub, consent: msg.consent === true});
  if (msg.action === 'REFINE') {
    const value = PKU.refinementRequest(msg);
    return local('/v1/jobs', 'POST', {kind: 'refine', course_id: c.course, sub_id: c.sub, ...value});
  }
  if (msg.action === 'REVIEW') {
    return local('/v1/lessons/' + c.key + '/review', 'POST', PKU.reviewRequest(msg));
  }
  if (msg.action === 'ARCHIVE_REVIEWS') {
    if (!Number.isInteger(msg.revision) || msg.revision < 1) throw new Error('请先保存并载入字幕，再归档校对记录。');
    return local('/v1/lessons/' + c.key + '/archive-reviews', 'POST', {revision:msg.revision});
  }
  if (msg.action === 'AUDIO') {
    const ticket = await local('/v1/audio-ticket', 'POST', {course_id: c.course, sub_id: c.sub});
    if (!/^\/audio\/[\w-]+$/.test(ticket.path)) throw new Error('无效音频下载链接。');
    await chrome.downloads.download({url: BASE + ticket.path, filename: `pku-${c.course}-${c.sub}.wav`, saveAs: true});
    return {};
  }
  throw new Error('未知操作。');
}
chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  dispatch(msg, sender).then(data => respond({ok: true, data})).catch(e => respond({ok: false, error: e.message || '操作失败。'}));
  return true;
});
