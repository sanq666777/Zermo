/**
 * 视频号「直连发布」：不点页面，直接走 finderassistancea 上传 + post_create 发布。
 * 请求链参考蚁小二 4.0：
 *   1. POST /cgi-bin/mmfinderassistant-bin/auth/auth_data        拿 finderUsername
 *   2. POST /cgi-bin/mmfinderassistant-bin/helper/helper_upload_params  拿 uin + authKey
 *   3. PUT  finderassistancea.video.qq.com/applyuploaddfs        → UploadID
 *   4. PUT  .../uploadpartdfs?PartNumber&UploadID                → ETag（8MB 一片）
 *   5. POST .../completepartuploaddfs                            → DownloadURL
 *   6. POST /post/post_clip_video                                → draftId + clipKey
 *   7. 封面：同样三步（filetype=20304）
 *   8. POST /post/post_create                                    → baseResp.errcode === 0
 * 任何环节失败返回 { ok:false, stage, error, hint }，由调用方回退网页通道。
 * 注意：蚁小二这套请求里没有「谁可以看」字段，视频号默认公开。
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const https = require('https');
const { spawn } = require('child_process');

const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36 Edg/116.0.1938.69';
const BASE = 'https://channels.weixin.qq.com';
const API = BASE + '/cgi-bin/mmfinderassistant-bin';
const DFS = 'https://finderassistancea.video.qq.com';
const REFERER = 'https://channels.weixin.qq.com/platform/post/create';

const STAGE_HINTS = {
  auth: '读不到账号信息：登录态失效，或 auth/auth_data 的参数（scene=7、reqScene=7）变了',
  uploadparams: '拿不到上传 authKey：helper/helper_upload_params 变了',
  apply: '申请上传失败：X-Arguments（apptype=251、filetype、taskid）或 authKey 有问题',
  part: '分片上传失败：8MB 分片、Content-MD5 或 uploadpartdfs 参数变了',
  complete: '合并分片失败：completepartuploaddfs 的 PartInfo/TransFlag 变了',
  clip: '登记视频失败：post_clip_video 的字段（url/宽高/时长）变了',
  cover: '封面上传失败：封面超过 512KB 或图片上传参数变了',
  create: '发布失败：post_create 的字段（objectDesc.media / report / videoClipTaskId）变了'
};

function healthFile() {
  return path.join(process.env.HERMES_DIST_DATA || path.join(require('os').homedir(), '.hermes-dist'), 'channels-direct-health.json');
}

function recordHealth(entry) {
  try {
    let list = [];
    try {
      list = JSON.parse(fs.readFileSync(healthFile(), 'utf8')) || [];
    } catch {}
    list.unshift(Object.assign({ at: new Date().toISOString() }, entry));
    fs.writeFileSync(healthFile(), JSON.stringify(list.slice(0, 50), null, 1), 'utf8');
  } catch {}
}

function readHealth() {
  try {
    return JSON.parse(fs.readFileSync(healthFile(), 'utf8')) || [];
  } catch {
    return [];
  }
}

/* ---------------- 基础 ---------------- */

function request({ method, url, headers, body, timeoutMs = 90000 }) {
  return new Promise((resolve) => {
    let u;
    try {
      u = new URL(url);
    } catch {
      return resolve({ status: 0, headers: {}, text: '', json: null, error: 'URL 不对' });
    }
    const h = Object.assign({ 'User-Agent': UA, Accept: '*/*', 'Accept-Encoding': 'identity' }, headers || {});
    // 上传服务器不收 chunked：有 body 就必须给 Content-Length，否则直接断开（socket hang up）
    if (body && !Object.keys(h).some((k) => k.toLowerCase() === 'content-length')) h['Content-Length'] = Buffer.byteLength(body);
    const req = https.request(
      {
        method,
        hostname: u.hostname,
        path: u.pathname + u.search,
        headers: h,
        timeout: timeoutMs
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          const raw = Buffer.concat(chunks);
          const text = raw.toString('utf8');
          let json = null;
          try {
            json = JSON.parse(text);
          } catch {}
          resolve({ status: res.statusCode || 0, headers: res.headers || {}, text, json, raw });
        });
      }
    );
    req.on('timeout', () => {
      req.destroy();
      resolve({ status: 0, headers: {}, text: '', json: null, error: '请求超时' });
    });
    req.on('error', (e) => resolve({ status: 0, headers: {}, text: '', json: null, error: e.message }));
    if (body) req.write(body);
    req.end();
  });
}

function md5hex(buf) {
  return crypto.createHash('md5').update(buf).digest('hex');
}

function guid() {
  return crypto.randomUUID();
}

const postJson = (p, headers, timeoutMs) =>
  request({
    method: 'POST',
    url: API + p,
    headers: Object.assign(
      {
        cookie: headers.cookie,
        referer: BASE,
        Origin: BASE,
        'Content-Type': 'application/json',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Sec-Fetch-Site': 'same-origin',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Dest': 'empty'
      },
      headers.extra || {}
    ),
    body: JSON.stringify(headers.body || {}),
    timeoutMs: timeoutMs || 90000
  });

/** cgi 走调用方给的 apiPost（在视频号页面里用浏览器发，绕开 Node 的 TLS 指纹 412）；没给就用 Node 发 */
async function cgi(o, p, body, extra) {
  if (o.apiPost) return o.apiPost(p, body, extra || {});
  return postJson(p, { cookie: o.cookie, body, extra });
}

/* ---------------- 账号 / 上传凭证 ---------------- */

async function getAccount(o) {
  const r = await cgi(o, '/auth/auth_data', {
      timestamp: Date.now().toString(),
      _log_finder_uin: '',
      _log_finder_id: '',
      rawKeyBuff: null,
      pluginSessionId: null,
    scene: 7,
    reqScene: 7
  });
  const d = r.json && r.json.data;
  if (!d || !d.finderUser || !d.finderUser.finderUsername) {
    const code = (r.json && r.json.errCode) || 0;
    const msg = (r.json && r.json.errMsg) || ('HTTP ' + r.status);
    if ([300330, 300333, 300334].includes(Number(code))) return { ok: false, needLogin: true, error: '视频号登录态失效：' + msg };
    return { ok: false, stage: 'auth', error: '读不到账号信息：' + msg };
  }
  return {
    ok: true,
    finderUsername: String(d.finderUser.finderUsername),
    nickname: d.finderUser.nickname || ''
  };
}

async function getUploadParams(o, finderUsername) {
  const r = await cgi(o, '/helper/helper_upload_params', { timestamp: Date.now().toString(), _log_finder_id: finderUsername, rawKeyBuff: null });
  const d = r.json && r.json.data;
  if (!d || !d.authKey) {
    const msg = (r.json && r.json.errMsg) || ('HTTP ' + r.status);
    return { ok: false, stage: 'uploadparams', error: '拿不到上传 authKey：' + msg };
  }
  return { ok: true, uin: String(d.uin || ''), authKey: String(d.authKey) };
}

/* ---------------- DFS 上传 ---------------- */

function xargs({ type, uin, filekey, filesize, taskid, scene }) {
  return (
    'apptype=251&filetype=' +
    type +
    '&weixinnum=' +
    uin +
    '&filekey=' +
    encodeURIComponent(filekey) +
    '&filesize=' +
    filesize +
    '&taskid=' +
    taskid +
    '&scene=' +
    scene
  );
}

async function applyUpload({ authKey, type, uin, filekey, size, taskid }) {
  const block = 8388608;
  const n = Math.ceil(size / block);
  const lengths = [];
  for (let i = 1; i <= n; i++) lengths.push(Math.min(i * block, size));
  let last = null;
  for (let i = 0; i < 2; i++) {
    const r = await request({
      method: 'PUT',
      url: DFS + '/applyuploaddfs',
      headers: {
        'X-Arguments': xargs({ type, uin, filekey, filesize: size, taskid, scene: 2 }),
        Authorization: authKey,
        Accept: 'application/json, text/plain, */*',
        'Content-MD5': 'null',
        Referer: BASE + '/',
        Origin: BASE + '/',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ BlockSum: n, BlockPartLength: lengths })
    });
    last = r;
    const id = r.json && r.json.UploadID;
    if (id) return { ok: true, uploadId: String(id), block, parts: n };
  }
  const detail = last ? 'HTTP ' + last.status + ' ' + String(last.text || last.error || '').slice(0, 160) : '';
  return { ok: false, stage: 'apply', error: '申请上传失败：没有 UploadID ' + detail };
}

async function uploadPart({ authKey, type, uin, filekey, size, taskid, uploadId, partNumber, buf }) {
  for (let i = 0; i < 2; i++) {
    const r = await request({
      method: 'PUT',
      url: DFS + '/uploadpartdfs?PartNumber=' + partNumber + '&UploadID=' + encodeURIComponent(uploadId),
      headers: {
        'Content-MD5': md5hex(buf),
        'X-Arguments': xargs({ type, uin, filekey, filesize: size, taskid, scene: 0 }),
        Authorization: authKey,
        'Content-Type': 'application/octet-stream',
        Referer: REFERER,
        Origin: BASE
      },
      body: buf,
      timeoutMs: 180000
    });
    const etag = r.json && r.json.ETag;
    if (etag) return { ok: true, etag: String(etag) };
  }
  return { ok: false, stage: 'part', error: '分片 ' + partNumber + ' 上传失败' };
}

async function completeUpload({ authKey, type, uin, filekey, size, taskid, uploadId, partInfo }) {
  for (let i = 0; i < 2; i++) {
    const r = await request({
      method: 'POST',
      url: DFS + '/completepartuploaddfs?UploadID=' + uploadId,
      headers: {
        'Content-MD5': 'null',
        'X-Arguments': xargs({ type, uin, filekey, filesize: size, taskid, scene: type === 20302 ? 2 : 0 }),
        Authorization: authKey,
        Referer: type === 20302 ? BASE + '/' : REFERER,
        Origin: BASE,
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ TransFlag: '0_0', PartInfo: partInfo })
    });
    const url = r.json && r.json.DownloadURL;
    if (url) return { ok: true, downloadUrl: String(url) };
  }
  return { ok: false, stage: 'complete', error: '合并分片失败：没有 DownloadURL' };
}

function finderUrl(downloadUrl) {
  const i = String(downloadUrl).indexOf('qq.com');
  return 'https://finder.video.qq.com' + (i >= 0 ? String(downloadUrl).slice(i + 6) : String(downloadUrl));
}

async function uploadFile({ cookie, authKey, uin, taskid, filePath, type }) {
  const size = fs.statSync(filePath).size;
  const filekey = path.basename(filePath);
  const ap = await applyUpload({ authKey, type, uin, filekey, size, taskid });
  if (!ap.ok) return ap;
  const fd = fs.openSync(filePath, 'r');
  const etags = [];
  try {
    for (let n = 1; n <= ap.parts; n++) {
      const start = (n - 1) * ap.block;
      const len = Math.min(ap.block, size - start);
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, start);
      const up = await uploadPart({ authKey, type, uin, filekey, size, taskid, uploadId: ap.uploadId, partNumber: n, buf });
      if (!up.ok) return up;
      etags.push({ PartNumber: n, ETag: up.etag });
    }
  } finally {
    try {
      fs.closeSync(fd);
    } catch {}
  }
  const done = await completeUpload({ authKey, type, uin, filekey, size, taskid, uploadId: ap.uploadId, partInfo: etags });
  if (!done.ok) return done;
  return { ok: true, downloadUrl: finderUrl(done.downloadUrl), size, filekey };
}

/* ---------------- 封面 ---------------- */

function extractCover(videoPath, outPath, ffmpegExe) {
  return new Promise((resolve) => {
    const args = ['-y', '-ss', '0', '-i', videoPath, '-frames:v', '1', '-vf', 'scale=720:-2', '-q:v', '6', outPath];
    const p = spawn(ffmpegExe, args, { windowsHide: true });
    let err = '';
    p.stderr.on('data', (d) => (err += d.toString()).slice(-300));
    p.on('close', (code) => {
      if (code !== 0 || !fs.existsSync(outPath)) return resolve({ ok: false, error: '抽封面失败：' + err.slice(-140) });
      const size = fs.statSync(outPath).size;
      if (size > 524288) return resolve({ ok: false, error: '封面超过 512KB（' + Math.round(size / 1024) + 'KB）' });
      resolve({ ok: true, path: outPath, size });
    });
    p.on('error', (e) => resolve({ ok: false, error: '抽封面失败：' + e.message }));
  });
}

/* ---------------- 发布 ---------------- */

function topicXml(desc) {
  const text = String(desc || '');
  return (
    '<finder><version>1</version><valuecount>1</valuecount><style><at></at></style><value0><![CDATA[' +
    text +
    ']]></value0></finder>'
  );
}

function buildPostBody({ desc, videoUrl, coverUrl, md5, draftId, clipKey, finderUsername, width, height, durationSec, fileSize, clientid, original }) {
  const isFullPost = width > 0 && height / width < 0.857 ? 0 : 1;
  const media = {
    coverUrl,
    fileSize,
    fullCoverUrl: coverUrl,
    fullThumbUrl: coverUrl,
    height,
    md5sum: md5,
    mediaType: 4,
    shareCoverUrl: '',
    url: videoUrl,
    thumbUrl: coverUrl,
    urlCdnTaskId: draftId,
    videoPlayLen: Number(durationSec) || 10,
    width
  };
  return {
    longitude: 0,
    latitude: 0,
    feedLongitude: 0,
    feedLatitude: 0,
    originalFlag: original ? 1 : 0,
    objectType: 0,
    postFlag: 0,
    isFullPost,
    handleFlag: Number(durationSec) > 60 ? 2 : 1,
    topics: [],
    objectDesc: {
      description: desc,
      event: {},
      extReading: { link: '', title: '' },
      mediaType: 4,
      location: {},
      topic: { finderTopicInfo: topicXml(desc) },
      mentionedUser: [],
      mpTitle: '',
      media: [media],
      shortTitle: []
    },
    report: {
      _log_finder_id: finderUsername,
      clipKey,
      draftId,
      height: width,
      width: height,
      pluginSessionId: null,
      rawKeyBuff: '',
      scene: 7,
      reqScene: 7,
      timestamp: Date.now().toString(),
      duration: Number(durationSec) || 10,
      fileSize,
      uploadCost: Math.ceil(fileSize / 524287) * 1000
    },
    clientid,
    timestamp: Date.now().toString(),
    _log_finder_id: finderUsername,
    scene: 7,
    reqScene: 7,
    videoClipTaskId: draftId
  };
}

async function postClipVideo(o, { url, width, height, durationSec, fileSize, finderUsername }) {
  const r = await cgi(o, '/post/post_clip_video', {
      url,
      timeStart: 0,
      cropDuration: 0,
      height,
      width,
      x: 0,
      y: 0,
      clipOriginVideoInfo: { width, height, duration: Number(durationSec) || 0, fileSize },
      traceInfo: { traceKey: 'FPT_' + Date.now().toString().slice(0, 10) + '_1378746213', uploadCdnStart: Date.now().toString().slice(0, 10), uploadCdnEnd: Date.now().toString().slice(0, 10) },
      targetWidth: width,
      targetHeight: height,
      type: 4,
      timestamp: Date.now().toString(),
      _log_finder_uin: null,
      _log_finder_id: finderUsername,
      rawKeyBuff: null,
      pluginSessionId: null,
    scene: 7,
    reqScene: 7
  });
  const d = r.json && r.json.data;
  if (!d || !d.draftId) {
    const msg = (r.json && (r.json.errMsg || r.json.errMsg)) || ('HTTP ' + r.status);
    return { ok: false, stage: 'clip', error: '登记视频失败：' + msg };
  }
  return { ok: true, draftId: String(d.draftId), clipKey: String(d.clipKey || '') };
}

async function publishDirectInner(o) {
  const steps = [];
  const step = (name, data) => steps.push(Object.assign({ name, at: Date.now() }, data || {}));

  const acc = await getAccount(o);
  step('auth', { ok: acc.ok, finder: acc.finderUsername || '' });
  if (!acc.ok) return { ok: false, stage: acc.stage || 'auth', error: acc.error, needLogin: acc.needLogin, steps };
  const fp = await getUploadParams(o, acc.finderUsername);
  step('uploadparams', { ok: fp.ok });
  if (!fp.ok) return { ok: false, stage: 'uploadparams', error: fp.error, steps };

  const taskid = guid();
  const vid = await uploadFile({ authKey: fp.authKey, uin: fp.uin, taskid, filePath: o.videoPath, type: 20302 });
  step('upload', { ok: vid.ok, url: vid.downloadUrl || '' });
  if (!vid.ok) return { ok: false, stage: vid.stage, error: vid.error, steps };

  const width = Number(o.width) || 720;
  const height = Number(o.height) || 1280;
  const durationSec = Number(o.durationSec) || 10;
  const clip = await postClipVideo(o, { url: vid.downloadUrl, width, height, durationSec, fileSize: vid.size, finderUsername: acc.finderUsername });
  step('clip', { ok: clip.ok, draftId: clip.draftId || '' });
  if (!clip.ok) return { ok: false, stage: 'clip', error: clip.error, steps };

  // uploadOnly：不调发布接口。默认在上传+登记后就停；withCover=true 时把封面也传一遍（验证整条链，只差 post_create）
  if (o.uploadOnly && !o.withCover) return { ok: true, videoUrl: vid.downloadUrl, draftId: clip.draftId, steps };

  let coverUrl = '';
  let tmp = '';
  try {
    let coverPath = String(o.coverPath || '');
    if (!coverPath) {
      const dir = o.workDir || path.join(process.env.HERMES_DIST_DATA || path.join(require('os').homedir(), '.hermes-dist'), 'tmp');
      fs.mkdirSync(dir, { recursive: true });
      tmp = path.join(dir, 'wx-cover-' + Date.now() + '.jpg');
      const ex = await extractCover(o.videoPath, tmp, o.ffmpegExe);
      if (!ex.ok) return { ok: false, stage: 'cover', error: ex.error, steps };
      coverPath = tmp;
    }
    const cv = await uploadFile({ authKey: fp.authKey, uin: fp.uin, taskid, filePath: coverPath, type: 20304 });
    step('cover', { ok: cv.ok, url: cv.downloadUrl || '' });
    if (!cv.ok) return { ok: false, stage: 'cover', error: cv.error, steps };
    coverUrl = cv.downloadUrl;
  } finally {
    if (tmp) {
      try {
        fs.unlinkSync(tmp);
      } catch {}
    }
  }

  if (o.uploadOnly) return { ok: true, videoUrl: vid.downloadUrl, coverUrl, draftId: clip.draftId, steps };

  const md5 = md5hex(fs.readFileSync(o.videoPath));
  const body = buildPostBody({
    desc: String(o.text || ''),
    videoUrl: vid.downloadUrl,
    coverUrl,
    md5,
    draftId: clip.draftId,
    clipKey: clip.clipKey,
    finderUsername: acc.finderUsername,
    width,
    height,
    durationSec,
    fileSize: vid.size,
    clientid: guid(),
    original: o.original === true
  });
  const r = await cgi(o, '/post/post_create', body);
  const errcode = r.json && r.json.data && r.json.data.baseResp && r.json.data.baseResp.errcode;
  step('create', { ok: Number(errcode) === 0, errcode: errcode });
  if (Number(errcode) !== 0) {
    const msg = (r.json && r.json.data && r.json.data.baseResp && r.json.data.baseResp.errmsg) || (r.json && r.json.errMsg) || ('HTTP ' + r.status);
    if (Number(errcode) === -11224) return { ok: false, stage: 'create', error: '视频号要求管理员完成实名并绑定手机号：' + msg, steps };
    return { ok: false, stage: 'create', error: '发布失败（' + errcode + '）：' + msg, steps };
  }
  const m = /encfilekey=([^&]+)/.exec(coverUrl);
  return { ok: true, postId: m ? m[1] : '', draftId: clip.draftId, steps };
}

async function publishDirect(o) {
  const started = Date.now();
  let res;
  try {
    res = await publishDirectInner(o);
  } catch (e) {
    res = { ok: false, stage: 'unknown', error: String((e && e.message) || e) };
  }
  if (!res.ok && res.stage && STAGE_HINTS[res.stage]) res.hint = STAGE_HINTS[res.stage];
  res.elapsedMs = Date.now() - started;
  recordHealth({ kind: o.uploadOnly ? 'upload' : 'publish', ok: !!res.ok, stage: res.stage || '', error: res.error || '', elapsedMs: res.elapsedMs });
  return res;
}

module.exports = {
  publishDirect,
  readHealth,
  STAGE_HINTS,
  _internal: { getAccount, getUploadParams, buildPostBody, finderUrl }
};
