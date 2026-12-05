/**
 * 抖音「直连发布」：不点页面，直接走后台上传 + 创建作品接口。
 * 参数和签名方式参考蚁小二 4.0 的实际请求（用户指定参考对象）：
 *   1. HEAD /aweme/v1/creator/homepage/module/ 拿 x-ware-csrf-token
 *   2. GET  /web/api/media/upload/auth/v5/ 拿 VOD 临时密钥
 *   3. vod.bytedanceapi.com ApplyUploadInner / 分片上传 / finish / CommitUploadInner
 *   4. 用 cookie 里的 security-sdk 私钥对 ticket 做 ECDSA 签名（bd-ticket-guard-client-data）
 *   5. POST /web/api/media/aweme/create_v2/ 创建作品
 * 任何一个环节失败都返回 { ok:false, stage, error }，由调用方回退到网页通道。
 */
const fs = require('fs');
const crypto = require('crypto');
const https = require('https');

const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36';
const REFERER = 'https://creator.douyin.com/creator-micro/content/publish?enter_from=publish_page';
const ORIGIN = 'https://creator.douyin.com';

/* ---------------- 维护：失败环节 → 要改哪里 ---------------- */

// 直连一旦因为平台改版失效，维护时按这个对照表直接定位，不用从头猜
const STAGE_HINTS = {
  security: '账号信息缺失：security-sdk 不在 cookie 里，重新扫码登录抖音',
  csrf: 'csrf token 拿不到：多半是登录态失效，或平台换了 csrf 接口（原来在 /aweme/v1/creator/homepage/module/ 的 x-ware-csrf-token 里）',
  auth: '上传授权拿不到：登录态失效，或 upload/auth 版本变了（当前用 v5）',
  user: '读不到账号 uid：登录态失效',
  apply: 'VOD 申请上传地址失败：临时密钥、SpaceName=aweme、app_id=2906 有变化',
  part: '分片上传失败：上传 host / 存储令牌 / 分片格式有变化',
  finish: '上传校验失败：finish 的 crc 串格式或参数有变化',
  commit: '提交上传失败：CommitUploadInner 的参数或版本有变化',
  create: '创建作品失败：大概率是签名（bd-ticket-guard-client-data 的 ECDSA 签名）或 create_v2 参数变了'
};

function healthFile() {
  return require('path').join(process.env.HERMES_DIST_DATA || require('path').join(require('os').homedir(), '.hermes-dist'), 'douyin-direct-health.json');
}

/** 记录每次直连的结果（只保留最近 50 条），维护时能看出是哪天开始坏的、卡在哪一步 */
function recordHealth(entry) {
  try {
    const file = healthFile();
    let list = [];
    try {
      list = JSON.parse(fs.readFileSync(file, 'utf8')) || [];
    } catch {}
    list.unshift(Object.assign({ at: new Date().toISOString() }, entry));
    fs.writeFileSync(file, JSON.stringify(list.slice(0, 50), null, 1), 'utf8');
  } catch {}
}

function readHealth() {
  try {
    return JSON.parse(fs.readFileSync(healthFile(), 'utf8')) || [];
  } catch {
    return [];
  }
}

/* ---------------- 基础工具 ---------------- */

let CRC_TABLE = null;
function crc32(buf) {
  if (!CRC_TABLE) {
    CRC_TABLE = new Int32Array(256);
    for (let n = 0; n < 256; n++) {
      let c = n;
      for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      CRC_TABLE[n] = c;
    }
  }
  let crc = -1;
  for (let i = 0; i < buf.length; i++) crc = (crc >>> 8) ^ CRC_TABLE[(crc ^ buf[i]) & 0xff];
  return ((crc ^ -1) >>> 0).toString(16).padStart(8, '0');
}

const sha256hex = (data) => crypto.createHash('sha256').update(data).digest('hex');
const hmac = (key, data) => crypto.createHmac('sha256', key).update(data).digest();

function awsEncode(s) {
  return encodeURIComponent(String(s)).replace(/[!'()*]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase());
}

function request({ method = 'GET', host, path, query = null, headers = {}, body = null, timeoutMs = 120000 }) {
  return new Promise((resolve) => {
    let qs = '';
    if (query) {
      qs =
        '?' +
        Object.keys(query)
          .sort()
          .map((k) => `${awsEncode(k)}=${awsEncode(query[k])}`)
          .join('&');
    }
    const payload = body == null ? Buffer.alloc(0) : Buffer.isBuffer(body) ? body : Buffer.from(String(body), 'utf8');
    const h = Object.assign({ Host: host, 'User-Agent': UA }, headers);
    if (payload.length || method === 'POST' || method === 'PUT') h['Content-Length'] = payload.length;
    const req = https.request({ host, port: 443, method, path: path + qs, headers: h, timeout: timeoutMs }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const raw = Buffer.concat(chunks);
        const text = raw.toString('utf8');
        let json = null;
        try {
          json = JSON.parse(text);
        } catch {}
        resolve({ status: res.statusCode || 0, headers: res.headers, text, json, raw });
      });
    });
    req.on('timeout', () => req.destroy(new Error('请求超时')));
    req.on('error', (e) => resolve({ status: 0, headers: {}, text: '', json: null, raw: Buffer.alloc(0), error: e.message }));
    if (payload.length) req.write(payload);
    req.end();
  });
}

/* ---------------- AWS SigV4（VOD 用 cn-north-1/vod） ---------------- */

function signV4({ method, host, path, query, bodyBuf, headers, creds }) {
  const region = 'cn-north-1';
  const service = 'vod';
  const now = new Date();
  const amzDate = now.toISOString().replace(/[:-]|\.\d{3}/g, '');
  const dateStamp = amzDate.slice(0, 8);
  const payloadHash = sha256hex(bodyBuf || Buffer.alloc(0));

  const h = Object.assign({}, headers);
  h.host = host;
  h['x-amz-date'] = amzDate;
  h['x-amz-content-sha256'] = payloadHash;
  if (creds.SessionToken) h['x-amz-security-token'] = creds.SessionToken;

  const signedHeaderNames = Object.keys(h)
    .map((k) => k.toLowerCase())
    .sort();
  const canonicalHeaders = signedHeaderNames
    .map((k) => {
      const orig = Object.keys(h).find((x) => x.toLowerCase() === k);
      return `${k}:${String(h[orig]).trim().replace(/\s+/g, ' ')}\n`;
    })
    .join('');
  const signedHeaders = signedHeaderNames.join(';');
  const canonicalQuery = query
    ? Object.keys(query)
        .sort()
        .map((k) => `${awsEncode(k)}=${awsEncode(query[k])}`)
        .join('&')
    : '';
  const canonicalRequest = [method, path || '/', canonicalQuery, canonicalHeaders, signedHeaders, payloadHash].join('\n');
  const scope = `${dateStamp}/${region}/${service}/aws4_request`;
  const stringToSign = ['AWS4-HMAC-SHA256', amzDate, scope, sha256hex(canonicalRequest)].join('\n');
  const kDate = hmac('AWS4' + creds.SecretAccessKey, dateStamp);
  const kRegion = hmac(kDate, region);
  const kService = hmac(kRegion, service);
  const kSigning = hmac(kService, 'aws4_request');
  const signature = crypto.createHmac('sha256', kSigning).update(stringToSign).digest('hex');
  h.authorization = `AWS4-HMAC-SHA256 Credential=${creds.AccessKeyID}/${scope}, SignedHeaders=${signedHeaders}, Signature=${signature}`;
  return h;
}

/* ---------------- 抖音各步骤 ---------------- */

const cookieHeader = (cookie) => ({ Cookie: cookie });

// 平台会换 csrf 接口：2026-11-27 实测 /aweme/v1/creator/homepage/module/ 已经 403，
// 改成按顺序试这几个（和蚁小二里的轮换列表一致），哪个先返回 token 用哪个
const CSRF_ENDPOINTS = ['/web/api/media/anchor/search', '/web/api/media/aweme/create/', '/aweme/v1/creator/homepage/module/'];

async function getCsrfToken(cookie, preToken) {
  if (preToken) return { ok: true, token: preToken, from: 'page' };
  const tried = [];
  for (const p of CSRF_ENDPOINTS) {
    const r = await request({
      method: 'HEAD',
      host: 'creator.douyin.com',
      path: p,
      headers: Object.assign(cookieHeader(cookie), {
        Accept: 'application/json, text/plain, */*',
        Referer: 'https://creator.douyin.com/content/upload',
        'x-secsdk-csrf-request': '1',
        'x-secsdk-csrf-version': '1.2.7'
      }),
      timeoutMs: 20000
    });
    const raw = r.headers['x-ware-csrf-token'];
    if (raw) {
      const parts = String(raw).split(',');
      const token = (parts[1] || parts[0] || '').trim();
      if (token) return { ok: true, token, from: p };
    }
    tried.push(p + '=' + r.status);
  }
  return { ok: false, error: '没拿到 csrf token（' + tried.join('，') + '）' };
}

async function getUploadAuth(cookie) {
  const r = await request({
    host: 'creator.douyin.com',
    path: '/web/api/media/upload/auth/v5/',
    headers: Object.assign(cookieHeader(cookie), { Accept: 'application/json, text/plain, */*', Referer: REFERER }),
    timeoutMs: 30000
  });
  if (!r.json || !r.json.auth) return { ok: false, error: '没拿到上传授权：' + (r.json && r.json.status_msg ? r.json.status_msg : r.status) };
  try {
    return { ok: true, creds: JSON.parse(r.json.auth) };
  } catch (e) {
    return { ok: false, error: '上传授权解析失败：' + e.message };
  }
}

async function getUserInfo(cookie) {
  const r = await request({
    host: 'creator.douyin.com',
    path: '/web/api/media/user/info/',
    headers: Object.assign(cookieHeader(cookie), { Accept: 'application/json, text/plain, */*', Referer: REFERER }),
    timeoutMs: 30000
  });
  const user = (r.json && r.json.user) || null;
  if (!user || !user.uid) return { ok: false, error: '没读到账号 uid（登录态可能失效）' };
  return { ok: true, uid: String(user.uid), nickname: user.nickname || '' };
}

async function applyUpload({ creds, size, uid }) {
  const query = {
    Action: 'ApplyUploadInner',
    Version: '2020-11-19',
    SpaceName: 'aweme',
    FileType: 'video',
    IsInner: 1,
    FileSize: size,
    app_id: 2906,
    user_id: uid,
    s: Math.random().toString(36).slice(2, 10)
  };
  const headers = signV4({
    method: 'GET',
    host: 'vod.bytedanceapi.com',
    path: '/',
    query,
    bodyBuf: null,
    headers: { Referer: REFERER },
    creds
  });
  const r = await request({ method: 'GET', host: 'vod.bytedanceapi.com', path: '/', query, headers });
  const nodes = r.json && r.json.Result && r.json.Result.InnerUploadAddress && r.json.Result.InnerUploadAddress.UploadNodes;
  if (!nodes || !nodes.length) {
    const msg = (r.json && r.json.ResponseMetadata && r.json.ResponseMetadata.Error && r.json.ResponseMetadata.Error.Message) ||
      (r.json && r.json.Error && r.json.Error.Message) || r.status;
    return { ok: false, error: '申请上传地址失败：' + msg };
  }
  let node = nodes[0];
  if (!node.SessionKey || !node.UploadHost || !node.StoreInfos || !node.StoreInfos.length) node = nodes[1] || node;
  if (!node || !node.SessionKey || !node.UploadHost) return { ok: false, error: '上传地址不完整' };
  return { ok: true, node };
}

async function uploadPart({ node, buf, partNumber, partSize, uploadId, uid }) {
  const info = node.StoreInfos[0];
  const path = `/upload/v1/${info.StoreUri}`;
  const query = { uploadid: uploadId, part_number: partNumber, phase: 'transfer', part_offset: (partNumber - 1) * partSize };
  const r = await request({
    method: 'POST',
    host: node.UploadHost,
    path,
    query,
    body: buf,
    headers: {
      'Content-CRC32': crc32(buf),
      Authorization: info.Auth,
      'Content-Type': 'application/octet-stream',
      'X-Storage-U': uid,
      Referer: REFERER,
      Origin: ORIGIN
    }
  });
  const data = r.json && (r.json.data || r.json);
  if (!data || !data.crc32) return { ok: false, error: '分片 ' + partNumber + ' 上传失败（HTTP ' + r.status + '）' };
  return { ok: true, crc32: data.crc32, partNum: partNumber };
}

async function finishUpload({ node, uploadId, uid, body }) {
  const info = node.StoreInfos[0];
  const r = await request({
    method: 'POST',
    host: node.UploadHost,
    path: `/upload/v1/${info.StoreUri}`,
    query: { uploadid: uploadId, phase: 'finish', uploadmode: 'part' },
    body,
    headers: {
      Authorization: info.Auth,
      'Content-Type': 'text/plain;charset=UTF-8',
      Referer: REFERER,
      Origin: ORIGIN,
      'X-Storage-U': uid
    }
  });
  if (!r.json || !r.json.data || !r.json.data.hash) return { ok: false, error: '上传校验失败（HTTP ' + r.status + '）' };
  return { ok: true };
}

async function commitUpload({ creds, node, uid }) {
  const bodyObj = {
    SessionKey: node.SessionKey,
    Functions: [{ name: 'GetMeta' }, { name: 'Snapshot', input: { SnapshotTime: 0 } }]
  };
  const bodyBuf = Buffer.from(JSON.stringify(bodyObj), 'utf8');
  const query = { Action: 'CommitUploadInner', Version: '2020-11-19', SpaceName: 'aweme', app_id: 2906, user_id: uid };
  const headers = signV4({
    method: 'POST',
    host: 'vod.bytedanceapi.com',
    path: '/',
    query,
    bodyBuf,
    headers: { Referer: REFERER, 'Content-Type': 'application/json' },
    creds
  });
  const r = await request({ method: 'POST', host: 'vod.bytedanceapi.com', path: '/', query, headers, body: bodyBuf });
  const results = r.json && r.json.Result && r.json.Result.Results;
  if (!results || !results.length || !results[0].Vid) {
    const msg = (r.json && r.json.ResponseMetadata && r.json.ResponseMetadata.Error && r.json.ResponseMetadata.Error.Message) || r.status;
    return { ok: false, error: '提交上传失败：' + msg };
  }
  return { ok: true, vid: results[0].Vid, posterUri: results[0].Uri || '' };
}

function parseCookie(cookie, name) {
  const at = cookie.indexOf(name + '=');
  if (at < 0) return '';
  const rest = cookie.slice(at + name.length + 1);
  const end = rest.indexOf(';');
  return (end < 0 ? rest : rest.slice(0, end)).trim();
}

/** 抖音 create_v2 的 bd-ticket-guard-client-data：用 cookie 里的 security-sdk 私钥签 ticket */
function clientSign(cookie) {
  const cryptRaw = parseCookie(cookie, 'security-sdk/s_sdk_crypt_sdk');
  const signRaw = parseCookie(cookie, 'security-sdk/s_sdk_sign_data_key/web_protect');
  if (!cryptRaw || !signRaw) return { ok: false, error: '账号信息缺失（security-sdk 不在 cookie 里）' };
  try {
    const privateKey = JSON.parse(JSON.parse(decodeURIComponent(cryptRaw)).data).ec_privateKey;
    const signData = JSON.parse(JSON.parse(decodeURIComponent(signRaw)).data);
    const key = crypto.createPrivateKey(privateKey);
    const ts = parseInt(String(Date.now() / 1000), 10);
    const msg = `ticket=${signData.ticket}&path=/web/api/media/aweme/create_v2/&timestamp=${ts}`;
    const reqSign = crypto.createSign('SHA256').update(msg).sign(key, 'base64');
    const payload = JSON.stringify({
      ts_sign: signData.ts_sign,
      req_content: 'ticket,path,timestamp',
      req_sign: reqSign,
      timestamp: ts
    });
    return { ok: true, value: Buffer.from(payload, 'utf8').toString('base64') };
  } catch (e) {
    return { ok: false, error: '客户端签名失败：' + e.message };
  }
}

function buildCreatePayload({ title, text, vid, posterUri, visibility, allowDownload, media }) {
  // 与蚁小二 buildPostData_v2 的结构一致；只保留发布一条视频需要的最小集合
  const width = media && media.width ? media.width : 720;
  const height = media && media.height ? media.height : 1280;
  const visibilityType = visibility === 'private' ? 1 : visibility === 'friends' ? 2 : 0;
  return {
    item: {
      common: {
        text: text || '',
        caption: '',
        item_title: title || '',
        activity: '[]',
        text_extra: '',
        challenges: '',
        mentions: '',
        hashtag_source: '',
        hot_sentence: '',
        visibility_type: visibilityType,
        download: allowDownload === false ? 0 : 1,
        timing: 0,
        creation_id: 'zero' + Date.now(),
        media_type: 4,
        video_id: vid,
        music_source: 0
      },
      cover: {
        custom_cover_image_height: height,
        custom_cover_image_width: width,
        poster: posterUri,
        poster_delay: 0,
        horizontal_custom_cover_image_uri: posterUri,
        horizontal_cover_tsp: 0,
        horizontal_custom_cover_image_height: height,
        horizontal_custom_cover_image_width: width,
        cover_tools_info: '',
        cover_tools_extend_info: ''
      },
      mix: {},
      chapter: {
        chapter: JSON.stringify({
          chapter_abstract: '',
          chapter_details: [],
          chapter_type: 1,
          chapter_tools_info: {
            chapter_recommend_detail: [],
            chapter_recommend_abstract: '',
            chapter_recommend_type: -2,
            chapter_source: 2,
            create_date: Math.floor(Date.now() / 1000),
            is_pc: '1',
            is_pre_generated: '0',
            is_syn: '1'
          }
        })
      },
      anchor: {},
      sync: { should_sync: false, sync_to_toutiao: 0 },
      open_platform: {},
      assistant: { is_preview: 0, is_post_assistant: 1 },
      declare: { user_declare_info: '{}' }
    }
  };
}

async function createPost({ cookie, csrf, vid, posterUri, title, text, visibility, allowDownload, media }) {
  const sign = clientSign(cookie);
  if (!sign.ok) return { ok: false, error: sign.error };
  const ticketV2 = parseCookie(cookie, 'bd_ticket_guard_client_data_v2');
  let reeKey = '';
  if (ticketV2) {
    try {
      reeKey = JSON.parse(Buffer.from(decodeURIComponent(ticketV2), 'base64').toString('utf8'))['bd-ticket-guard-ree-public-key'] || '';
    } catch {}
  }
  const guardV1 = parseCookie(cookie, 'bd-ticket-guard-web-version');
  const guard = parseCookie(cookie, 'bd_ticket_guard_client_data');
  const msToken = parseCookie(cookie, 'msToken') || `a12man123masb${Date.now()}`;
  // 平台的标题校验比较严：去掉控制字符、压缩空白、最多 30 个字
  const safeTitle = Array.from(
    String(title || '')
      .replace(/[\u0000-\u001f\u007f]/g, ' ')
      .replace(/\s+/g, ' ')
  )
    .slice(0, 30)
    .join('')
    .trim();
  const query = {
    read_aid: 2906,
    cookie_enabled: 'true',
    screen_width: 1920,
    screen_height: 1080,
    browser_language: 'zh-CN',
    browser_platform: 'Win32',
    browser_name: 'Mozilla',
    browser_version: UA,
    browser_online: 'true',
    timezone_name: 'Asia/Shanghai',
    aid: 1128,
    support_h265: 1,
    msToken,
    a_bogus: ''
  };
  const headers = {
    Cookie: cookie,
    'User-Agent': UA,
    'Content-Type': 'application/json',
    'x-secsdk-csrf-token': csrf,
    'bd-ticket-guard-web-version': guardV1 || '1',
    'bd-ticket-guard-version': '2',
    'bd-ticket-guard-iteration-version': '1',
    'bd-ticket-guard-web-sign-type': '0',
    'bd-ticket-guard-ree-public-key': reeKey,
    'bd-ticket-guard-client-data': sign.value || guard,
    Referer: REFERER,
    Origin: ORIGIN
  };
  const send = async (t, bodyText) => {
    const payload = buildCreatePayload({ title: t, text: bodyText, vid, posterUri, visibility, allowDownload, media });
    const r = await request({
      method: 'POST',
      host: 'creator.douyin.com',
      path: '/web/api/media/aweme/create_v2/',
      query,
      headers,
      body: JSON.stringify(payload),
      timeoutMs: 120000
    });
    if (r.status === 200 && r.json && r.json.status_code === 0) {
      const id = r.json.item_id || (r.json.aweme && r.json.aweme.aweme_id) || '';
      return { ok: true, postId: String(id || ''), raw: r.json };
    }
    const rawText = r.json ? '' : String(r.text || '').replace(/\s+/g, ' ').slice(0, 160);
    const msg = (r.json && (r.json.status_msg || r.json.message)) || ('HTTP ' + r.status + (rawText ? '：' + rawText : ''));
    if (r.headers['x-tt-verify-passport-decision'])
      return { ok: false, verify: true, error: '平台要求短信/验证码验证，需要手动发一次：' + msg };
    return { ok: false, error: '创建作品失败：' + msg, raw: r.json };
  };

  let res = await send(safeTitle, text);
  // 「标题非法」：平台不收这个标题，退一步把标题并进正文、标题留空再试一次
  if (!res.ok && /标题非法/.test(String(res.error || '')) && safeTitle) {
    const merged = (safeTitle + '\n' + String(text || '')).trim();
    res = await send('', merged);
    if (res.ok) res.note = '平台判标题非法，已把标题并入正文发布';
  }
  return res;
}

/**
 * 主入口
 * @param {object} o
 * @param {string} o.cookie  完整 cookie（含 security-sdk 伪 cookie）
 * @param {string} o.videoPath
 * @param {string} o.title
 * @param {string} o.text
 * @param {'public'|'friends'|'private'} o.visibility
 * @param {boolean} o.allowDownload
 * @param {object} o.media {width,height}
 * @param {boolean} o.uploadOnly 只上传不创建（自测用）
 */
/**
 * 维护自检：只读三步（csrf / 上传授权 / 账号 uid），不上传、不创建。
 * 五秒内就能判断直连通道还活着没有；哪天平台改了，报错就停在哪一步。
 */
async function selfCheck({ cookie }) {
  const started = Date.now();
  const steps = [];
  const signed = clientSign(cookie);
  steps.push({ name: 'security', ok: signed.ok, error: signed.error || '' });
  if (!signed.ok) return finishCheck({ ok: false, stage: 'security', ms: Date.now() - started, steps, hint: STAGE_HINTS.security });
  const csrf = await getCsrfToken(cookie);
  steps.push({ name: 'csrf', ok: csrf.ok, error: csrf.error || '' });
  if (!csrf.ok) return finishCheck({ ok: false, stage: 'csrf', ms: Date.now() - started, steps, hint: STAGE_HINTS.csrf });
  const auth = await getUploadAuth(cookie);
  steps.push({ name: 'auth', ok: auth.ok, error: auth.error || '' });
  if (!auth.ok) return finishCheck({ ok: false, stage: 'auth', ms: Date.now() - started, steps, hint: STAGE_HINTS.auth });
  const info = await getUserInfo(cookie);
  steps.push({ name: 'user', ok: info.ok, error: info.error || '', nickname: info.nickname || '' });
  if (!info.ok) return finishCheck({ ok: false, stage: 'user', ms: Date.now() - started, steps, hint: STAGE_HINTS.user });
  return finishCheck({ ok: true, ms: Date.now() - started, steps, hint: '' });
}

/** 自检也记进同一个维护文件，标上 kind=check，和真发结果分得开（服务端写同一份文件，格式一致） */
function finishCheck(res) {
  recordHealth({ kind: 'check', ok: !!res.ok, stage: res.stage || '', error: res.error || '', elapsedMs: res.ms || 0 });
  return res;
}

async function publishDirectInner(o) {
  const steps = [];
  const step = (name, data) => steps.push(Object.assign({ name, at: Date.now() }, data || {}));

  const signed = clientSign(o.cookie);
  if (!signed.ok) return { ok: false, stage: 'security', error: signed.error, steps };
  step('security');

  const csrf = await getCsrfToken(o.cookie);
  if (!csrf.ok) return { ok: false, stage: 'csrf', error: csrf.error, steps };
  step('csrf');

  const auth = await getUploadAuth(o.cookie);
  if (!auth.ok) return { ok: false, stage: 'auth', error: auth.error, steps };
  step('auth');

  const info = await getUserInfo(o.cookie);
  if (!info.ok) return { ok: false, stage: 'user', error: info.error, steps };
  step('user', { uid: info.uid });

  const size = fs.statSync(o.videoPath).size;
  const apply = await applyUpload({ creds: auth.creds, size, uid: info.uid });
  if (!apply.ok) return { ok: false, stage: 'apply', error: apply.error, steps };
  step('apply');

  const fd = fs.openSync(o.videoPath, 'r');
  const uploadId = crypto.randomUUID();
  const partSize = 3 * 1024 * 1024;
  const totalParts = Math.max(1, Math.ceil(size / partSize));
  const crcs = [];
  try {
    for (let n = 1; n <= totalParts; n++) {
      const offset = (n - 1) * partSize;
      const len = Math.min(partSize, size - offset);
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, offset);
      const up = await uploadPart({ node: apply.node, buf, partNumber: n, partSize, uploadId, uid: info.uid });
      if (!up.ok) return { ok: false, stage: 'part', error: up.error, steps };
      crcs.push(`${n}:${up.crc32}`);
    }
  } finally {
    try {
      fs.closeSync(fd);
    } catch {}
  }
  step('parts', { totalParts });

  const fin = await finishUpload({ node: apply.node, uploadId, uid: info.uid, body: crcs.join(',') });
  if (!fin.ok) return { ok: false, stage: 'finish', error: fin.error, steps };
  step('finish');

  const commit = await commitUpload({ creds: auth.creds, node: apply.node, uid: info.uid });
  if (!commit.ok) return { ok: false, stage: 'commit', error: commit.error, steps };
  step('commit', { vid: commit.vid });

  if (o.uploadOnly) return { ok: true, vid: commit.vid, posterUri: commit.posterUri, steps };

  const created = await createPost({
    cookie: o.cookie,
    csrf: csrf.token,
    vid: commit.vid,
    posterUri: commit.posterUri,
    title: o.title,
    text: o.text,
    visibility: o.visibility,
    allowDownload: o.allowDownload,
    media: o.media
  });
  if (!created.ok) return { ok: false, stage: 'create', error: created.error, steps };
  step('create', { postId: created.postId });
  return { ok: true, postId: created.postId, vid: commit.vid, steps };
}

/** 统一出口：补上失败环节对应的维护提示，并记一条健康记录 */
async function publishDirect(o) {
  const started = Date.now();
  let res;
  try {
    res = await publishDirectInner(o);
  } catch (e) {
    res = { ok: false, stage: 'unknown', error: String((e && e.message) || e) };
  }
  if (!res.ok && res.stage && STAGE_HINTS[res.stage]) res.hint = STAGE_HINTS[res.stage];
  res.elapsedMs = res.elapsedMs || Date.now() - started;
  recordHealth({ kind: 'publish', ok: !!res.ok, stage: res.stage || '', error: res.error || '', elapsedMs: res.elapsedMs });
  return res;
}

module.exports = {
  publishDirect,
  selfCheck,
  readHealth,
  STAGE_HINTS,
  crc32,
  _internal: { clientSign, signV4, buildCreatePayload }
};
