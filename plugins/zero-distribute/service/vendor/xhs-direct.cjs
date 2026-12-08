/**
 * 小红书「直连发布」：不点页面，直接走后台上传 + 发布笔记接口。
 * 参数参考蚁小二 4.0 的实际请求：
 *   1. GET  /api/media/v1/upload/web/permit?biz_name=spectrum&scene=video 拿 COS 上传凭证
 *   2. POST {uploadAddr}/{fileId}?uploads 初始化分片 → PUT 每 5MB 一片 → POST 完成分片（Content-MD5）
 *   3. GET permit?scene=image 传封面（单次 PUT）
 *   4. 页面里的 window._webmsxyw(path, body) 现算 X-s / X-t，X-S-Common 从页面真实请求里取
 *   5. POST https://edith.xiaohongshu.com/web_api/sns/v2/note 发布
 * 任何环节失败返回 { ok:false, stage, error, hint }，由调用方回退网页通道。
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const https = require('https');
const { spawn } = require('child_process');

const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36';
const REFERER = 'https://creator.xiaohongshu.com/';
const PERMIT_REFERER = 'https://creator.xiaohongshu.com/publish/publish';
const ORIGIN = 'https://creator.xiaohongshu.com';

/* ---------------- 维护：失败环节 → 要改哪里 ---------------- */
const STAGE_HINTS = {
  permit: '上传凭证拿不到：登录态失效，或 /api/media/v1/upload/web/permit 的参数（biz_name=spectrum、scene、version=1）变了',
  init: '分片初始化失败：COS 存储返回里没有 UploadId（uploadAddr/文件路径/令牌有问题）',
  part: '分片上传失败：COS 分片格式、存储域名或 x-cos-security-token 变了',
  complete: '合并分片失败：CompleteMultipartUpload 的 XML 或 Content-MD5 变了',
  cover: '封面上传失败：scene=image 的凭证或 PUT 返回变了（没有封面时用视频首帧）',
  sign: '签名失败：页面里没有 window._webmsxyw，或签名入参（path + body JSON）不对',
  create:
    '发布笔记失败：新版签名（X-s 是 XYS_ 开头 + x-rap-param）只在页面签名引擎里算，发笔记由页面自己的 axios（webpack 里的 LV.post）完成；如果报「页面里没找到发布接口」，说明小红书改版换了模块或地址，改 xhsDirectContext 里的 postNote 扫描条件'
};

function healthFile() {
  return path.join(process.env.HERMES_DIST_DATA || path.join(require('os').homedir(), '.hermes-dist'), 'xhs-direct-health.json');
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

/* ---------------- 基础工具 ---------------- */

function request({ method, url, headers, body, timeoutMs = 60000 }) {
  return new Promise((resolve) => {
    let u;
    try {
      u = new URL(url);
    } catch (e) {
      return resolve({ status: 0, headers: {}, text: '', json: null, error: 'URL 不对：' + url });
    }
    const req = https.request(
      {
        method,
        hostname: u.hostname,
        path: u.pathname + u.search,
        headers: Object.assign({ 'User-Agent': UA, 'Accept-Encoding': 'identity' }, headers || {}),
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
        res.on('error', (e) => resolve({ status: 0, headers: {}, text: '', json: null, error: e.message }));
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

function md5b64(buf) {
  return crypto.createHash('md5').update(buf).digest('base64');
}

/* ---------------- 上传 ---------------- */

async function getPermit(cookie, scene) {
  const url =
    'https://creator.xiaohongshu.com/api/media/v1/upload/web/permit?biz_name=spectrum&scene=' +
    scene +
    '&file_count=1&version=1&source=web';
  let r = await request({
    method: 'GET',
    url,
    headers: { cookie, referer: PERMIT_REFERER, Origin: ORIGIN, Authorization: '' }
  });
  let permit = r.json && r.json.data && (r.json.data.uploadTempPermits || [])[0];
  if (!permit) {
    r = await request({
      method: 'GET',
      url,
      headers: { cookie, referer: PERMIT_REFERER, Origin: ORIGIN, Authorization: '' }
    });
    permit = r.json && r.json.data && (r.json.data.uploadTempPermits || [])[0];
  }
  if (!permit) {
    const msg = (r.json && (r.json.msg || r.json.message)) || 'HTTP ' + r.status;
    return { ok: false, error: '没拿到上传凭证：' + msg };
  }
  if (!permit.uploadAddr || !permit.fileIds || !permit.fileIds[0]) return { ok: false, error: '上传凭证不完整' };
  return { ok: true, permit };
}

/**
 * 当前登录账号的信息。原创声明要带的是账号内部的 user id（不是小红书号），
 * 权限列表里能看到这个账号有没有 ORIGINAL_STATEMENT。
 */
async function getUserInfo(cookie) {
  const r = await request({
    method: 'GET',
    url: 'https://creator.xiaohongshu.com/api/galaxy/user/my-info',
    headers: { cookie, referer: REFERER, Origin: ORIGIN, Authorization: '' }
  });
  const d = (r.json && r.json.data) || {};
  const id = String((d.userDetail && d.userDetail.id) || '');
  if (!id) {
    const msg = (r.json && (r.json.msg || r.json.message)) || 'HTTP ' + r.status;
    return { ok: false, error: '没拿到账号信息：' + msg };
  }
  return {
    ok: true,
    id,
    nickname: String((d.userDetail && d.userDetail.nickName) || ''),
    permissions: Array.isArray(d.permissions) ? d.permissions.map(String) : []
  };
}

function cosHeaders(permit, extra) {
  return Object.assign(
    {
      'x-cos-security-token': permit.token,
      referer: REFERER,
      Origin: ORIGIN,
      Authorization: ''
    },
    extra || {}
  );
}

async function cosInitiate(permit) {
  for (let i = 0; i < 2; i++) {
    const r = await request({
      method: 'POST',
      url: 'https://' + permit.uploadAddr + '/' + permit.fileIds[0] + '?uploads',
      headers: cosHeaders(permit, { 'Content-Type': 'video/mp4', 'Content-Length': 0 })
    });
    const m = /<UploadId>([^<]+)<\/UploadId>/.exec(r.text || '');
    if (m) return { ok: true, uploadId: m[1] };
  }
  return { ok: false, error: '分片初始化失败：' + '没有 UploadId' };
}

async function cosPutPart(permit, uploadId, n, buf) {
  for (let i = 0; i < 2; i++) {
    const r = await request({
      method: 'PUT',
      url: 'https://' + permit.uploadAddr + '/' + permit.fileIds[0] + '?partNumber=' + n + '&uploadId=' + encodeURIComponent(uploadId),
      headers: cosHeaders(permit, { 'Content-Length': buf.length }),
      body: buf,
      timeoutMs: 180000
    });
    const etag = (r.headers && r.headers.etag) || '';
    if (etag) return { ok: true, etag };
  }
  return { ok: false, error: '分片 ' + n + ' 上传失败（没有 ETag）' };
}

async function cosComplete(permit, uploadId, etags) {
  const parts = etags.map((e, i) => '<Part><PartNumber>' + (i + 1) + '</PartNumber><ETag>' + e + '</ETag></Part>').join('');
  const xml =
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>   <CompleteMultipartUpload>' + parts + '</CompleteMultipartUpload>';
  for (let i = 0; i < 2; i++) {
    const r = await request({
      method: 'POST',
      url: 'https://' + permit.uploadAddr + '/' + permit.fileIds[0] + '?uploadId=' + encodeURIComponent(uploadId),
      headers: cosHeaders(permit, { 'Content-Type': 'application/xml', 'Content-MD5': md5b64(Buffer.from(xml, 'utf8')) }),
      body: Buffer.from(xml, 'utf8')
    });
    if (String(r.text || '').includes(permit.fileIds[0])) return { ok: true };
  }
  return { ok: false, error: '合并分片失败：返回里没有文件 id' };
}

/** 视频走 COS 分片（5MB 一片，3 路并发），返回 permit 的 fileIds[0] */
async function uploadVideo(cookie, filePath) {
  const size = fs.statSync(filePath).size;
  const p = await getPermit(cookie, 'video');
  if (!p.ok) return { ok: false, stage: 'permit', error: p.error };
  const permit = p.permit;
  const init = await cosInitiate(permit);
  if (!init.ok) return { ok: false, stage: 'init', error: init.error };
  const CHUNK = 5 * 1024 * 1024;
  const total = Math.max(1, Math.ceil(size / CHUNK));
  const fd = fs.openSync(filePath, 'r');
  const etags = new Array(total);
  let next = 0;
  const worker = async () => {
    for (;;) {
      const idx = next++;
      if (idx >= total) return;
      const start = idx * CHUNK;
      const len = Math.min(CHUNK, size - start);
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, start);
      const up = await cosPutPart(permit, init.uploadId, idx + 1, buf);
      if (!up.ok) throw new Error(up.error);
      etags[idx] = up.etag;
    }
  };
  try {
    await Promise.all([worker(), worker(), worker()]);
  } catch (e) {
    try {
      fs.closeSync(fd);
    } catch {}
    return { ok: false, stage: 'part', error: String(e.message || e) };
  }
  try {
    fs.closeSync(fd);
  } catch {}
  const done = await cosComplete(permit, init.uploadId, etags);
  if (!done.ok) return { ok: false, stage: 'complete', error: done.error };
  return { ok: true, fileId: permit.fileIds[0], parts: total, sizeBytes: size };
}

/** 封面走单次 PUT；没有封面时先用 ffmpeg 从视频抽第一帧 */
async function uploadCover(cookie, coverPath) {
  const p = await getPermit(cookie, 'image');
  if (!p.ok) return { ok: false, stage: 'permit', error: p.error };
  const permit = p.permit;
  const buf = fs.readFileSync(coverPath);
  const r = await request({
    method: 'PUT',
    url: 'https://' + permit.uploadAddr + '/' + permit.fileIds[0],
    headers: cosHeaders(permit, { 'Content-Type': '', 'Content-Length': buf.length }),
    body: buf
  });
  const ok = r.status === 200 || String(r.text || '').includes(permit.fileIds[0]) || !!r.headers['x-ros-preview-url'];
  if (!ok) return { ok: false, stage: 'cover', error: '封面上传失败：HTTP ' + r.status };
  return { ok: true, fileId: permit.fileIds[0] };
}

function extractFrame(videoPath, outPath, ffmpegExe) {
  return new Promise((resolve) => {
    const args = ['-y', '-ss', '0', '-i', videoPath, '-frames:v', '1', '-vf', 'scale=1080:-2', '-q:v', '3', outPath];
    const p = spawn(ffmpegExe, args, { windowsHide: true });
    let err = '';
    p.stderr.on('data', (d) => (err += d.toString()).slice(-400));
    p.on('close', (code) => {
      if (code === 0 && fs.existsSync(outPath)) resolve({ ok: true, path: outPath });
      else resolve({ ok: false, error: '抽封面失败：' + err.slice(-160) });
    });
    p.on('error', (e) => resolve({ ok: false, error: '抽封面失败：' + e.message }));
  });
}

/* ---------------- 发布 ---------------- */

function buildNoteBody({
  title,
  desc,
  tags,
  videoFileId,
  coverFileId,
  width,
  height,
  durationSec,
  visibility,
  original,
  originalDateStamp
}) {
  const vis = visibility === 'private' ? 1 : visibility === 'friends' ? 4 : 0;
  const hashTag = (tags || []).slice(0, 10).map((t) => ({ id: '', name: t, link: '', type: 'topic' }));
  const descWithTags = [desc || '', ...(tags || []).slice(0, 10).map((t) => ' #' + t + '[话题]#')].join('').trim();
  const optionRelationList = [];
  if (original === true && originalDateStamp) {
    // 和发布页一致：原创声明是 business_binds 里的一条 ORIGINAL_STATEMENT，
    // bizId 用账号内部 user id，extraInfo 固定 "{}"。
    optionRelationList.push({
      type: 'ORIGINAL_STATEMENT',
      relationList: [{ bizType: 'ORIGINAL_STATEMENT', bizId: String(originalDateStamp), extraInfo: '{}' }]
    });
  }
  const businessBinds = JSON.stringify({
    version: 1,
    noteId: 0,
    bizType: 13,
    noteOrderBind: {},
    notePostTiming: {},
    groupBind: {},
    noteCollectionBind: { id: '' },
    optionRelationList,
    liveNoticeBind: {}
  });
  return {
    common: {
      type: 'video',
      title: title || '',
      note_id: '',
      desc: descWithTags,
      source: '{"type":"web","ids":"","extraInfo":"{\\"systemId\\":\\"web\\"}"}',
      business_binds: businessBinds,
      ats: [],
      biz_relations: [],
      hash_tag: hashTag,
      post_loc: null,
      privacy_info: { op_type: 1, type: vis }
    },
    image_info: null,
    video_info: {
      file_id: videoFileId,
      fileid: videoFileId,
      format_width: width || 720,
      format_height: height || 1280,
      composite_metadata: {
        video: {
          bitrate: 0,
          colour_primaries: 'BT.709',
          duration: Number(durationSec) || 0,
          format: 'AVC',
          frame_rate: 30,
          height: height || 1280,
          matrix_coefficients: 'BT.709',
          rotation: 0,
          transfer_characteristics: 'BT.709',
          width: width || 720
        },
        audio: { bitrate: 0, channels: 1, duration: Number(durationSec) || 0, format: 'AAC', sampling_rate: 0 }
      },
      timelines: [],
      cover: {
        height: height || 1280,
        file_id: coverFileId,
        fileid: coverFileId,
        width: width || 720,
        frame: { ts: 0, is_user_select: false, is_upload: false }
      },
      chapters: [],
      chapter_sync_text: false,
      segments: { count: 1, need_slice: false, items: [] },
      entrance: 'web'
    }
  };
}

async function createNote({ cookie, bodyJSON, sign, xsc }) {
  let sig;
  try {
    sig = await sign(bodyJSON);
  } catch (e) {
    return { ok: false, stage: 'sign', error: '签名失败：' + String((e && e.message) || e) };
  }
  if (!sig || !sig.xs || !sig.xt) return { ok: false, stage: 'sign', error: '签名失败：页面没有返回 X-s/X-t' };
  const r = await request({
    method: 'POST',
    url: 'https://edith.xiaohongshu.com/web_api/sns/v2/note',
    headers: {
      cookie,
      referer: REFERER,
      Origin: ORIGIN,
      Authorization: '',
      'Content-Type': 'application/json;charset=UTF-8',
      'X-s': sig.xs,
      'X-t': String(sig.xt),
      'X-S-Common': xsc || ''
    },
    body: bodyJSON,
    timeoutMs: 120000
  });
  const j = r.json;
  const code = j ? (j.code !== undefined ? j.code : j.result) : -1;
  if (j && code === 0 && j.data && j.data.id) return { ok: true, noteId: String(j.data.id) };
  const msg = j ? j.msg || j.message || ('code ' + code) : 'HTTP ' + r.status;
  if (/验证|canvas illegal|频繁/.test(String(msg))) {
    return { ok: false, stage: 'create', error: '平台要求验证码/风控验证：' + msg, needManual: true };
  }
  return { ok: false, stage: 'create', error: '发布笔记失败：' + msg, respStatus: r.status, respText: String(r.text || '').slice(0, 300) };
}

/**
 * 新版签名（X-s 以 XYS_ 开头 + x-rap-param）只有页面里的签名引擎会算，
 * 所以把「发笔记」这一步交给页面：用应用自己的 axios 实例发，签名拦截器自动加上。
 * postNote(bodyJSON) 由调用方（agent-browser）提供，返回 { ok, res, error, resp, timedOut }
 */
async function createNoteViaPage(postNote, bodyJSON) {
  let r;
  try {
    r = await postNote(bodyJSON);
  } catch (e) {
    return { ok: false, stage: 'create', error: '页面里发笔记失败：' + String((e && e.message) || e) };
  }
  if (!r) return { ok: false, stage: 'create', error: '页面里发笔记没有返回' };
  if (r.timedOut) return { ok: false, stage: 'create', error: '页面里发笔记超时（30 秒没响应）' };
  // 页面 axios 有时给完整响应（success/result + data.id），有时直接给 data（{id, score}），两种都认
  let d = r.res;
  if (typeof d === 'string') {
    try {
      d = JSON.parse(d);
    } catch {
      d = {};
    }
  }
  d = d || {};
  const noteId = String((d.data && d.data.id) || d.id || (d.note_id || ''));
  const passed =
    d.success === true || d.result === 0 || Number(d.code) === 0 || (!!noteId && d.success !== false && Number(d.code) !== -1);
  if (r.ok && passed) return { ok: true, noteId };
  // The platform's own message first: the page's error object often only says "Error".
  const platformMsg = (d && (d.msg || d.message)) || (r.resp && (r.resp.msg || r.resp.message)) || '';
  const generic = !r.error || /^error$/i.test(String(r.error).trim());
  const msg = platformMsg || (generic ? '' : r.error) ||
    ('平台没有给出原因（HTTP ' + (r.httpStatus || '?') + (r.code !== undefined && r.code !== null ? '，code ' + r.code : '') + '）');
  const detail = JSON.stringify({ httpStatus: r.httpStatus || 0, code: r.code, resp: r.resp || null }).slice(0, 1200);
  if (Number(r.httpStatus) === 461) {
    // 461 is Xiaohongshu's human-check answer (slider captcha), not a bad request.
    return { ok: false, stage: 'create', needVerify: true, error: '小红书要求人机验证（滑块），没完成验证就发不出去', respStatus: 461, respText: detail };
  }
  if (/验证|频繁|风控/.test(String(msg))) {
    return { ok: false, stage: 'create', error: '平台要求验证码/风控验证：' + msg, needManual: true, respText: detail };
  }
  return { ok: false, stage: 'create', error: '发布笔记失败：' + msg, respText: detail || JSON.stringify(r).slice(0, 300) };
}

/**
 * 完整直连发布。
 * @param {object} o  cookie / videoPath / coverPath / title / text / tags / visibility /
 *                    width / height / durationSec / postNote(bodyJSON) / sign / xsc / ffmpegExe / workDir / uploadOnly
 */
async function publishDirectInner(o) {
  const steps = [];
  const step = (name, data) => steps.push(Object.assign({ name, at: Date.now() }, data || {}));
  const up = await uploadVideo(o.cookie, o.videoPath);
  step('upload', { ok: up.ok, fileId: up.fileId || '', parts: up.parts || 0 });
  if (!up.ok) return { ok: false, stage: up.stage, error: up.error, steps };

  let coverFileId = '';
  let tmpCover = '';
  try {
    let coverPath = String(o.coverPath || '');
    if (!coverPath) {
      const dir = o.workDir || path.join(process.env.HERMES_DIST_DATA || path.join(require('os').homedir(), '.hermes-dist'), 'tmp');
      fs.mkdirSync(dir, { recursive: true });
      tmpCover = path.join(dir, 'xhs-cover-' + Date.now() + '.jpg');
      const fr = await extractFrame(o.videoPath, tmpCover, o.ffmpegExe);
      if (fr.ok) coverPath = tmpCover;
    }
    if (coverPath) {
      const cv = await uploadCover(o.cookie, coverPath);
      step('cover', { ok: cv.ok, fileId: cv.fileId || '' });
      if (!cv.ok) return { ok: false, stage: cv.stage, error: cv.error, steps };
      coverFileId = cv.fileId;
    } else {
      return { ok: false, stage: 'cover', error: '没有封面，也抽不出视频首帧' , steps };
    }
  } finally {
    if (tmpCover) {
      try {
        fs.unlinkSync(tmpCover);
      } catch {}
    }
  }

  if (o.uploadOnly) return { ok: true, fileId: up.fileId, coverFileId, steps };

  const warnings = [];
  let original = o.original === true;
  let originalDateStamp = '';
  if (original) {
    // 发布页自己的限制：视频不足 10 秒不给声明原创；账号没权限也不给。
    if (!(Number(o.durationSec) >= 10)) {
      original = false;
      warnings.push('视频时长不到 10 秒，小红书不支持原创声明；这条已按普通笔记发布');
    } else {
      const info = await getUserInfo(o.cookie);
      if (!info.ok) {
        original = false;
        warnings.push('查不到小红书账号信息，原创声明没带上：' + info.error);
      } else if (!info.permissions.includes('ORIGINAL_STATEMENT')) {
        original = false;
        warnings.push('这个账号没有原创声明权限；这条已按普通笔记发布');
      } else {
        originalDateStamp = info.id;
      }
    }
    step('original', { requested: true, ok: original, dateStamp: originalDateStamp });
  }

  const body = buildNoteBody({
    title: o.title,
    desc: o.text,
    tags: o.tags || [],
    videoFileId: up.fileId,
    coverFileId,
    width: o.width,
    height: o.height,
    durationSec: o.durationSec,
    visibility: o.visibility,
    original,
    originalDateStamp
  });
  const bodyJSON = JSON.stringify(body);
  const created = o.postNote
    ? await createNoteViaPage(o.postNote, bodyJSON)
    : await createNote({ cookie: o.cookie, bodyJSON, sign: o.sign, xsc: o.xsc });
  step('create', { ok: created.ok, noteId: created.noteId || '' });
  if (!created.ok) return { ok: false, stage: created.stage, error: created.error, steps, needManual: created.needManual, needVerify: created.needVerify, respStatus: created.respStatus, respText: created.respText, warnings };
  return { ok: true, noteId: created.noteId, fileId: up.fileId, original, steps, warnings };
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
  _internal: { buildNoteBody, getPermit, getUserInfo, uploadVideo, uploadCover, extractFrame }
};
