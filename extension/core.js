(function (root) {
  'use strict';
  const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  function mediaURL(value) {
    const u = new URL(value);
    if (u.protocol !== 'https:' || u.hostname !== 'resourcese.pku.edu.cn' || u.username || u.password || u.port || u.hash || /[<>\r\n]/.test(value)) {
      throw new Error('媒体地址不在已验证的教学网资源域名内。');
    }
    return u.href;
  }
  function normalizeMedia(sub) {
    const data = typeof sub === 'string' ? JSON.parse(sub) : sub;
    const playback = data?.save_playback;
    if (!playback) throw new Error('当前课次未提供 save_playback。');
    const results = [], seen = new Set();
    function visit(value, hint = '') {
      if (typeof value === 'string') {
        if (!/^https:\/\//.test(value)) return;
        const url = mediaURL(value);
        if (!seen.has(url)) {
          seen.add(url);
          results.push({url, type: playback.is_m3u8 === 'yes' || /\.m3u8(?:[?#]|$)/i.test(url) ? 'hls' : 'mp4', label: hint || `媒体 ${results.length + 1}`});
        }
      } else if (Array.isArray(value)) value.forEach((v, i) => visit(v, `${hint} ${i+1}`.trim()));
      else if (value && typeof value === 'object') {
        for (const [k, v] of Object.entries(value)) {
          if (['url', 'src', 'contents', 'video_url', 'play_url'].includes(k)) visit(v, hint);
          else if (v && typeof v === 'object') visit(v, k);
          else if (typeof v === 'string' && /^https:\/\//.test(v)) visit(v, k);
        }
      }
    }
    visit(playback.contents);
    if (!results.length) throw new Error('未识别 contents 的媒体结构；请导出脱敏诊断后适配。');
    return results;
  }
  function extractJWT(value) {
    let text = value || '';
    for (let i = 0; i < 3; i++) {
      const m = text.match(/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/);
      if (m) return m[0];
      try { text = decodeURIComponent(text); } catch { break; }
    }
    throw new Error('登录 Cookie 中没有找到 JWT；请在教学网重新打开该课次。');
  }
  function clock(t, ms = false, comma = false) {
    const n = Math.max(0, Math.round(Number(t || 0) * 1000));
    const h = Math.floor(n/3600000), m = Math.floor(n/60000)%60, s = Math.floor(n/1000)%60;
    const base = [h, m, s].map(v => String(v).padStart(2, '0')).join(':');
    return ms ? base + (comma ? ',' : '.') + String(n%1000).padStart(3, '0') : base;
  }
  function parseTime(s) {
    if (/^\d+(\.\d+)?$/.test(String(s).trim())) return Number(s);
    const m = String(s).trim().match(/^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$/);
    if (!m || Number(m[2]) > 59 || Number(m[3]) >= 60) throw new Error('时间请填秒数或 HH:MM:SS.sss。');
    return Number(m[1])*3600 + Number(m[2])*60 + Number(m[3]);
  }
  function refinementRequest(value) {
    const {start, end, context = '', asr_model = 'small', consent, revision} = value || {};
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= end || end > 86400) throw new Error('请检查校对区间，使用有效的起止时间。');
    if (typeof context !== 'string' || context.length > 4000) throw new Error('课程术语与上下文最多 4000 字符。');
    if (!['small', 'medium', 'large-v3'].includes(asr_model)) throw new Error('不支持的候选识别模型。');
    if (consent !== true) throw new Error('请先同意发送文字数据到 DeepSeek 并承担 API 费用。');
    if (!Number.isInteger(revision) || revision < 1) throw new Error('请先保存并载入字幕，再开始校对。');
    return {start, end, context, asr_model, consent: true, revision};
  }
  function refinementSelection(doc, start, end) {
    return (doc?.segments || []).filter(s => s.start < end && s.end > start);
  }
  function reviewRequest(value) {
    const {run_id, cue_id, decision, revision} = value || {};
    if (typeof run_id !== 'string' || !/^[a-f0-9]{32}$/.test(run_id) || typeof cue_id !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(cue_id)) throw new Error('校对记录 ID 不合法。');
    if (!['accept', 'reject', 'restore'].includes(decision)) throw new Error('不支持的校对操作。');
    if (!Number.isInteger(revision) || revision < 1) throw new Error('请先保存并载入字幕，再处理建议。');
    return {run_id, cue_id, decision, revision};
  }
  const reviewStates = {pending:'待确认',accepted:'已接受',rejected:'已拒绝',restored:'已恢复原稿',unchanged:'保留原文',uncertain:'无法确定'};
  const reviewStatus = status => typeof status === 'string' && own(reviewStates, status) ? reviewStates[status] : '未知状态';
  function validateRefinements(value, segmentIds) {
    const object = x => x !== null && typeof x === 'object' && !Array.isArray(x);
    const text = (s, limit) => typeof s === 'string' && [...s].length <= limit;
    const field = (row, key, fallback) => own(row, key) ? row[key] : fallback;
    const interval = s => Number.isFinite(s.start) && Number.isFinite(s.end) && 0 <= s.start && s.start < s.end && s.end <= 86400;
    function snapshot(s) {
      if (!object(s) || !interval(s) || !text(s.text, 12000) || !text(field(s,'speaker','UNKNOWN'), 100) || !text(field(s,'timing_quality','imported'), 40)) throw new Error('字幕修订快照格式不正确。');
      if (own(s, 'words')) {
        if (!Array.isArray(s.words) || s.words.length > 12000) throw new Error('修订字词时间格式不正确。');
        let previous = s.start;
        for (const w of s.words) {
          if (!object(w) || !text(w.word, 200) || !Number.isFinite(w.start) || !Number.isFinite(w.end) || w.start < s.start || w.end > s.end || w.start > w.end || w.start < previous) throw new Error('修订字词时间超出字幕范围或顺序错误。');
          previous = w.start;
        }
      }
    }
    if (!Array.isArray(value) || value.length > 20) throw new Error('校对历史格式错误；每份文档最多保留 20 批。');
    const runIds = new Set();
    for (const run of value) {
      if (!object(run) || typeof run.id !== 'string' || !/^[a-f0-9]{32}$/.test(run.id) || runIds.has(run.id) || !interval(run)) throw new Error('校对批次 ID 或区间不合法。');
      runIds.add(run.id);
      if (!text(field(run,'created_at',''), 40) || !text(field(run,'asr_model',''), 100) || !text(field(run,'model',''), 100) || !text(field(run,'context',''), 4000)) throw new Error('校对批次信息格式不正确或过长。');
      if (!Array.isArray(run.items) || run.items.length < 1 || run.items.length > 120) throw new Error('校对条目数量不正确。');
      const cueIds = new Set();
      for (const item of run.items) {
        if (!object(item) || typeof item.cue_id !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(item.cue_id) || cueIds.has(item.cue_id) || !segmentIds.has(item.cue_id)) throw new Error('校对字幕 ID 不合法、重复或不存在。');
        cueIds.add(item.cue_id); snapshot(item.original);
        if (!Array.isArray(item.candidates) || item.candidates.length < 1 || item.candidates.length > 6) throw new Error('识别候选数量不正确。');
        const candidates = new Map();
        for (const c of item.candidates) {
          if (!object(c) || typeof c.id !== 'string' || !/^c[0-5]$/.test(c.id) || candidates.has(c.id) || !text(c.text, 12000) || !text(c.source, 100) || (c.score != null && !Number.isFinite(c.score))) throw new Error('识别候选格式不正确。');
          candidates.set(c.id, c);
        }
        if (item.candidates[0].id !== 'c0' || item.candidates[0].text !== item.original.text) throw new Error('候选 c0 必须保留原文。');
        if (item.selected_id != null && (typeof item.selected_id !== 'string' || !candidates.has(item.selected_id))) throw new Error('校对引用了不存在的候选。');
        if (typeof item.status !== 'string' || !own(reviewStates, item.status)) throw new Error('校对状态不正确。');
        if (item.proposed != null) {
          snapshot(item.proposed);
          const selected = candidates.get(item.selected_id);
          if (!selected || selected.text !== item.proposed.text || field(item.proposed,'speaker','UNKNOWN') !== field(item.original,'speaker','UNKNOWN') || item.proposed.start < item.original.start || item.proposed.end > item.original.end) throw new Error('修订必须来自所选候选，保留说话人，且时间位于原字幕范围内。');
        }
        if (['pending','accepted','rejected','restored'].includes(item.status) && (!item.proposed || item.proposed.text === item.original.text)) throw new Error('修改状态必须对应实际文本修改。');
        if (['unchanged','uncertain'].includes(item.status) && item.proposed != null) throw new Error('未修改的条目不应携带修订稿。');
        const risks = field(item, 'risks', []);
        if (!text(field(item,'reason',''), 1000) || !Array.isArray(risks) || risks.length > 20 || !risks.every(r => text(r, 300))) throw new Error('校对理由或提示格式不正确或过长。');
      }
    }
  }
  function exportDocument(doc, type) {
    const name = id => doc.speakers?.[id] || id || '未知说话人';
    if (type === 'json') return JSON.stringify(doc, null, 2);
    // Angle brackets have special meaning in WebVTT; export text literally.
    const text = s => `${name(s.speaker)}：${s.text}`.replace(/[\r\n]+/g, ' ').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    if (type === 'srt' || type === 'vtt') {
      return (type === 'vtt' ? 'WEBVTT\n\n' : '') + doc.segments.map((s, i) => `${i+1}\n${clock(s.start, true, type==='srt')} --> ${clock(s.end, true, type==='srt')}\n${text(s)}\n`).join('\n');
    }
    if (type === 'txt') return doc.segments.map(s => `[${clock(s.start)}] ${name(s.speaker)}：${s.text}`).join('\n');
    const rows = [`# ${doc.title || '课程复习笔记'}`, '', '时间位置引用课程原视频；AI 内容与公式需人工核对。', ''];
    const index = new Map(doc.segments.map(s => [s.id, s]));
    function refs(ids) { return (ids || []).map(id => index.has(id) ? `${id} @ ${clock(index.get(id).start)}` : `${id}（无对应字幕）`).join('；'); }
    if (doc.notes) {
      rows.push('## 分段摘要', '');
      for (const part of doc.notes.parts || []) rows.push(part.summary, '', `来源：${refs([part.source_ids[0]])}`, '');
      for (const [key, label] of [['chapters','章节结构'],['knowledge_points','知识点'],['formulas','公式（待核对）'],['review','复习问答']]) {
        rows.push(`## ${label}`, '');
        for (const x of doc.notes[key] || []) rows.push(`### ${x.title}`, '', x.body, '', `来源：${refs(x.source_ids)}`, '');
      }
    }
    rows.push('## 当前字幕', '');
    for (const s of doc.segments) rows.push(`- [${clock(s.start)} → ${clock(s.end)}] ${s.id} ${name(s.speaker)}：${s.text}`);
    for (const run of doc.refinements || []) {
      rows.push('', `## AI 校对记录 ${run.id}`, '', `候选模型：${run.asr_model}；校对模型：${run.model}；时间：${run.created_at}`, '');
      for (const item of run.items || []) {
        rows.push(`### ${item.cue_id} @ ${clock(item.original.start)} · ${reviewStatus(item.status)}`, '',
          `原文：${item.original.text}`, `建议：${item.proposed?.text || '保留原文 / 无法确定'}`, `依据：${item.reason || '无'}`);
        if (item.risks?.length) rows.push(`待核对：${item.risks.join('；')}`);
        rows.push('');
      }
    }
    return rows.join('\n');
  }
  function validateImport(value, course, sub) {
    if (!value || String(value.course_id) !== course || String(value.sub_id) !== sub || !Array.isArray(value.segments)) throw new Error('JSON 字幕的课程/课次 ID 与当前视频不一致。');
    let last = -1;
    const ids = new Set();
    for (const s of value.segments) {
      if (!Number.isFinite(s.start) || !Number.isFinite(s.end) || s.start < last || s.start < 0 || s.end <= s.start || s.end > 86400 || typeof s.text !== 'string' || !/^[\w-]{1,100}$/.test(s.id) || ids.has(s.id)) throw new Error('字幕条目、时间顺序或 ID 不合法。');
      last = s.start; ids.add(s.id);
    }
    if (value.refinements !== undefined) validateRefinements(value.refinements, ids);
    return value;
  }
  root.PKU = {mediaURL, normalizeMedia, extractJWT, clock, parseTime, exportDocument, validateImport, own, refinementRequest, refinementSelection, reviewRequest, reviewStatus};
  if (typeof module !== 'undefined') module.exports = root.PKU;
})(globalThis);
