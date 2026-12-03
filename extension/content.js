(function () {
  'use strict';
  if (globalThis.__pkuReplayAssistant) return;
  globalThis.__pkuReplayAssistant = true;
  const P = globalThis.PKU;
  const send = async (action, body = {}) => {
    const r = await chrome.runtime.sendMessage({action, ...body});
    if (!r?.ok) throw new Error(r?.error || '扩展通信失败，请刷新页面。');
    return r.data;
  };
  function listing() {
    const table = document.querySelector('#listContainer_datatable');
    if (!table || document.getElementById('pku-replay-list-hint')) return;
    const hint = document.createElement('p');
    hint.id = 'pku-replay-list-hint';
    hint.textContent = '回放助手已启用：点击“观看”，在播放器右上角打开字幕与复习面板。';
    hint.style.cssText = 'padding:12px;background:#eaf5fc;color:#174d70;border-left:3px solid #267da6;font-size:14px';
    table.before(hint);
  }
  if (location.hostname === 'course.pku.edu.cn') { listing(); return; }
  if (location.hostname !== 'onlineroomse.pku.edu.cn' || location.pathname !== '/player') return;

  const style = `
  :host{all:initial;font-family:system-ui,-apple-system,'Microsoft YaHei',sans-serif;color:#20364a;font-size:14px;line-height:1.55}
  *{box-sizing:border-box}button,input,select,textarea{font:inherit}button{cursor:pointer}button:disabled{opacity:.5;cursor:wait}
  .launcher{position:fixed;right:20px;top:18px;background:#155b79;color:#fff;padding:11px 18px;border:0;box-shadow:0 4px 16px #0002;z-index:2147483600}
  .panel{position:fixed;right:16px;top:65px;bottom:18px;width:min(480px,calc(100vw - 32px));background:#fbfcfe;border:1px solid #cbd9e7;box-shadow:0 12px 50px #102b4540;display:flex;flex-direction:column;z-index:2147483600}
  [hidden]{display:none!important}.header{padding:17px 18px 12px;border-bottom:1px solid #dbe5ee;background:#eff6fb}.eyebrow{color:#36778c;font-size:10px;letter-spacing:.16em;margin:0 0 6px}.title{font-size:18px;font-weight:700;margin-bottom:12px}.bar{display:flex;gap:6px;flex-wrap:wrap;align-items:center}.bar button,.bar select{font-size:12px;padding:5px 8px}button{border:1px solid #bacddd;background:white;color:#234b66;padding:8px 12px}button.primary{background:#155b79;color:white;border-color:#155b79}.status{white-space:pre-wrap;font-size:12px;padding:10px 18px;background:#e9f3f8;border-bottom:1px solid #d5e3ec;max-height:126px;overflow:auto}.tabs{display:flex;border-bottom:1px solid #dbe5ee;padding:8px 10px;gap:6px}.tabs button[aria-selected=true]{background:#dceef7;border-color:#79abc2}.body{flex:1;overflow:auto;padding:14px 18px}.body h3{font-size:15px;margin:16px 0 8px}.body p{margin:8px 0}.muted{font-size:12px;color:#63798b}.field{display:block;margin:9px 0}.field input,.field select,.field textarea{width:100%;margin-top:4px}input,textarea,select{border:1px solid #c1d1df;background:white;padding:7px;color:#21384d}input[type=checkbox]{width:auto}.search{width:100%;margin-bottom:10px}.cue{border:1px solid #dce5ee;padding:10px;margin-bottom:8px;background:white}.cue.active{border-color:#3b8fb1;background:#eaf5fc}.cue-top{display:flex;align-items:center;justify-content:space-between;gap:8px}.jump{font-size:12px;background:#edf4f9;color:#175d7b;border:0;padding:4px 7px}.speaker{font-size:11px;color:#44718a}.cue-text{margin-top:7px;white-space:pre-wrap;overflow-wrap:anywhere}.small{font-size:11px;padding:3px 6px}.warn{background:#fff3df;color:#805219;padding:8px;font-size:12px}.note{border-left:3px solid #83b7ce;padding:8px 12px;background:#f0f6fa;margin:10px 0}.note-title{font-weight:650}.note-body{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0}.refs{display:flex;gap:5px;flex-wrap:wrap}.refs button{font-size:11px;padding:3px 6px}label{cursor:pointer}.footer{border-top:1px solid #dbe5ee;padding:9px 18px;font-size:11px;color:#60778a}.editing{background:#f0f7fb;border:1px solid #9abbd0;padding:12px;margin:10px 0}.editing textarea{width:100%;min-height:90px}.editing input{max-width:130px}.empty{padding:28px 8px;text-align:center;color:#63798b}.pager{display:flex;justify-content:space-between;align-items:center;margin:12px 0}.speaker-row{display:flex;gap:6px;margin:8px 0}.speaker-row input{flex:1;min-width:0}.progress{height:4px;background:#dce8f0}.progress span{display:block;height:4px;background:#2383aa;width:0}a{color:#166784}
  .tabs{flex-wrap:wrap}.tabs button{padding:7px 9px}.refine-intro{font-size:12px;color:#526f81}.refine-times{display:grid;grid-template-columns:1fr 1fr;gap:10px}.refine-times input{min-width:0}.refine-context{min-height:82px;resize:vertical}.review-card{padding:12px;margin:12px 0;border:1px solid #cbdce7;background:#fff}.review-text{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0;font-size:13px}.review-proposed{background:#eaf5fc;padding:7px}.review-label{font-size:11px;color:#526f81}.review-status{font-size:11px;color:#195c78}.review-card details{font-size:12px;margin:9px 0}.review-card summary{cursor:pointer;color:#245d77}.candidate{border-top:1px solid #e1eaf0;padding:6px 0;white-space:pre-wrap;overflow-wrap:anywhere}.candidate-meta{font-size:10px;color:#63798b}.review-actions{margin-top:10px}.review-history{width:100%}
  `;
  function el(tag, text, cls) {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function button(text, fn, cls) { const b = el('button', text, cls); b.type = 'button'; b.onclick = fn; return b; }
  function currentKey() { const q = new URLSearchParams(location.search); return `${q.get('course_id')}:${q.get('sub_id')}`; }
  function mount() {
    const initialKey = currentKey(), [course, sub] = initialKey.split(':');
    const host = el('div'); host.id = 'pku-replay-assistant'; document.body.append(host);
    const root = host.attachShadow({mode: 'open'}); root.innerHTML = `<style>${style}</style>
    <button class="launcher" type="button">字幕 · 复习</button>
    <section class="panel" hidden aria-label="课程回放助手">
      <div class="header"><p class="eyebrow">PKU REPLAY ASSISTANT</p><div class="title">课程回放助手</div><div class="bar"><button id="toggle-play">播放 / 暂停</button><select id="speed" aria-label="播放倍速"><option value="1">1×</option><option value="1.25">1.25×</option><option value="1.5">1.5×</option><option value="2">2×</option><option value="3">3×</option></select><label><input type="checkbox" id="show-captions" checked>视频字幕</label><button id="settings">设置</button><button id="close">收起</button></div></div>
      <div class="status" role="status">点击“检测媒体”读取本课次。字幕保存在本机。</div><div class="progress"><span></span></div>
      <div class="tabs" role="tablist"><button data-tab="transcript" aria-selected="true">字幕</button><button data-tab="refine" aria-selected="false">AI 校对</button><button data-tab="notes" aria-selected="false">AI 笔记</button><button data-tab="manage" aria-selected="false">管理 / 导出</button></div>
      <div class="body"></div><div class="footer">点击时间回到原视频 · 自动分离不等于实名识别</div>
    </section>`;
    const $ = s => root.querySelector(s);
    let doc = null, meta = null, tab = 'transcript', page = 0, query = '', video = null, track = null;
    let busy = false, dirty = false, editing = null, active = [], job = null, polling = false, lastActive = '';
    let refineForm = null, reviewRunId = null;
    const status = text => { $('.status').textContent = text; };
    function getVideo() {
      const v = document.querySelector('#cmc_player_video');
      if (!(v instanceof HTMLVideoElement)) throw new Error('未找到 #cmc_player_video，请等待播放器加载。');
      return v;
    }
    function seek(t) {
      try {
        const v = getVideo();
        if (!Number.isFinite(t) || t < 0) throw new Error('无效时间。');
        if (v.readyState < 1) throw new Error('视频尚未加载元数据，请先开始播放。');
        v.currentTime = Number.isFinite(v.duration) ? Math.min(t, Math.max(0, v.duration - .01)) : t;
      } catch (e) { status(e.message); }
    }
    async function task(fn) {
      if (busy) return;
      busy = true;
      try { await fn(); } catch (e) { status(e.message); }
      finally { busy = false; }
    }
    function replaceTrack() {
      if (!video || !track) return;
      for (const cue of Array.from(track.cues || [])) track.removeCue(cue);
      for (const s of doc?.segments || []) {
        const text = `${doc.speakers?.[s.speaker] || s.speaker}：${s.text}`.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
        track.addCue(new VTTCue(s.start, s.end, text));
      }
      track.mode = $('#show-captions').checked ? 'showing' : 'disabled';
    }
    async function reload() {
      const r = await send('LOAD'); doc = r.document;
      dirty = false; editing = null; replaceTrack(); render();
    }
    async function save() {
      if (!doc) throw new Error('当前没有字幕。');
      const r = await send('SAVE', {document: doc, revision: doc.revision || 0});
      doc = r.document; dirty = false; replaceTrack(); render(); status('字幕已保存。');
    }
    function changed() {
      dirty = true; delete doc.notes; replaceTrack();
      status('有未保存修改；原 AI 笔记已标为失效，保存后可重新整理。');
    }
    function jump(s) { return button(P.clock(s.start), () => seek(s.start), 'jump'); }
    async function detect() {
      status('读取当前课次媒体与平台字幕状态…');
      meta = await send('META');
      $('.title').textContent = meta.title || '课程回放助手';
      const t = meta.platform_transcript;
      status(`检测到 ${meta.media.map(x => x.type.toUpperCase()).join(' / ')}。` +
        (t.status === 'empty' ? '平台字幕为空，需要本机 ASR。' : t.count ? `平台有 ${t.count} 条文字，时间格式尚未验证，本版仍用本机 ASR。` : '平台字幕暂不可用，可用本机 ASR。'));
      render();
    }
    function transcriptUI(body) {
      const controls = el('div', undefined, 'bar');
      controls.append(button('检测媒体', () => task(detect)), button('重新载入', () => task(async () => {
        if (dirty && !confirm('重新载入会丢弃当前未保存编辑，继续？')) return;
        await reload(); status('已载入本机字幕。');
      })));
      body.append(controls);
      if (meta) {
        const row = el('div', undefined, 'bar'); row.style.marginTop = '10px';
        const select = el('select'); select.setAttribute('aria-label', '选择课次媒体');
        meta.media.forEach((m, i) => { const o = el('option', `${i+1} · ${m.type.toUpperCase()} · ${m.label}`); o.value = m.url; select.append(o); });
        row.append(select, button('生成字幕 + 分离说话人', () => task(async () => {
          if (dirty) throw new Error('请先保存或重新载入未保存编辑。');
          if (doc?.segments.length && !confirm('重新识别将替换已保存字幕及手动编辑；建议先导出 JSON 备份。继续？')) return;
          job = await send('ASR', {url: select.value}); status(job.message); render();
        }), 'primary'));
        body.append(row, el('p', '音频在本机识别；首次运行会下载模型。缺少 HF_TOKEN 时保留字幕并提示未分离。', 'muted'));
      }
      if (job && ['queued','running'].includes(job.status)) {
        body.append(button('取消当前任务', () => task(async () => { await send('CANCEL', {job: job.id}); status('已请求取消；模型计算会在当前阶段结束后停止。'); })));
      }
      if (!doc?.segments.length) {
        body.append(el('div', '尚无字幕。检测媒体并生成，或在“管理 / 导出”导入本课 JSON。', 'empty')); return;
      }
      const input = el('input'); input.type = 'search'; input.placeholder = '搜索字幕或说话人'; input.className = 'search'; input.value = query;
      input.oninput = () => { query = input.value; page = 0; renderCueList(); };
      body.append(el('p', `${doc.segments.length} 条字幕 · ${Object.keys(doc.speakers || {}).length} 个说话人标签${dirty?' · 未保存':''}`, 'muted'), input);
      if (dirty) body.append(button('保存修改', () => task(save), 'primary'));
      const list = el('div'); list.id = 'cues'; body.append(list);
      renderCueList();
    }
    function renderCueList() {
      const list = $('#cues'); if (!list || !doc) return;
      list.replaceChildren();
      const q = query.toLocaleLowerCase();
      const matches = doc.segments.filter(s => (s.text + ' ' + (doc.speakers?.[s.speaker] || s.speaker)).toLocaleLowerCase().includes(q));
      const pages = Math.max(1, Math.ceil(matches.length / 50)); page = Math.min(page, pages - 1);
      const pager = el('div', undefined, 'pager');
      pager.append(button('上一页', () => { page = Math.max(0, page-1); renderCueList(); }, 'small'),
        el('span', `${matches.length} 条 · ${page+1}/${pages}`, 'muted'),
        button('下一页', () => { page = Math.min(pages-1,page+1); renderCueList(); }, 'small'));
      list.append(pager);
      if (!matches.length) list.append(el('p', '没有匹配字幕。', 'muted'));
      for (const s of matches.slice(page*50, (page+1)*50)) {
        const row = el('div', undefined, 'cue'); row.dataset.id = s.id;
        const top = el('div', undefined, 'cue-top');
        top.append(jump(s), el('span', doc.speakers?.[s.speaker] || s.speaker, 'speaker'), button('编辑', () => { editing = s.id; renderCueList(); }, 'small'));
        const text = el('div', s.text, 'cue-text');
        text.setAttribute('role','button'); text.tabIndex=0; text.title='点击跳到这一句';
        text.onclick=()=>seek(s.start);
        text.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();seek(s.start);}};
        row.append(top, text);
        const revisions = (doc.refinements || []).flatMap(r => r.items || []).filter(x => x.cue_id === s.id && x.status === 'accepted');
        if (revisions.length) row.append(button('查看校对记录', () => { tab = 'refine'; render(); }, 'small'));
        if (s.timing_quality === 'segment_needs_review') row.append(el('div', '句段时间，尚未完成字词对齐', 'muted'));
        if (editing === s.id) row.append(editor(s));
        list.append(row);
      }
      lastActive = ''; updatePlayback();
    }
    function editor(s) {
      const box = el('div', undefined, 'editing');
      const text = el('textarea'); text.value = s.text; text.setAttribute('aria-label', '字幕文本');
      const start = el('input'); start.value = s.start; start.setAttribute('aria-label', '开始秒数');
      const end = el('input'); end.value = s.end; end.setAttribute('aria-label', '结束秒数');
      const speaker = el('select'); speaker.setAttribute('aria-label', '说话人');
      for (const id of Object.keys(doc.speakers || {})) { const o = el('option', doc.speakers[id]); o.value = id; speaker.append(o); }
      speaker.value = s.speaker;
      const times = el('div', undefined, 'bar'); times.append(el('span','起'),start,el('span','止'),end);
      box.append(text, times, speaker, button('应用编辑', () => {
        try {
          const a = P.parseTime(start.value), b = P.parseTime(end.value);
          if (a < 0 || a >= b || b > 86400) throw new Error('请检查字幕起止时间。');
          Object.assign(s, {start: a, end: b, text: text.value, speaker: speaker.value || 'UNKNOWN', timing_quality: 'manual'});
          delete s.words;
          doc.segments.sort((x,y) => x.start-y.start); editing = null; changed(); render();
        } catch(e) { status(e.message); }
      }), button('取消', () => { editing = null; renderCueList(); }));
      return box;
    }
    function refinementUI(body) {
      body.append(el('p', '从本机音频生成多个识别候选，再由 DeepSeek 结合课程上下文选择。建议经你接受后才更新字幕，原稿始终保留。', 'refine-intro'));
      if (!doc?.segments.length) {
        body.append(el('div', '请先生成或导入字幕。校对还需要本课已提取到本机的音频。', 'empty')); return;
      }
      if (!refineForm) {
        let start = 0, end = 600;
        try {
          const v = getVideo(); start = Math.max(0, Math.min(86399, Number(v.currentTime) || 0));
          end = Number.isFinite(v.duration) && v.duration > start ? Math.min(v.duration, start + 600) : Math.min(86400, start + 600);
        } catch { /* Use the first ten minutes until the player becomes available. */ }
        refineForm = {start: P.clock(start, true), end: P.clock(end, true), context: '', asr_model: 'small'};
      }
      if (dirty) body.append(el('p', '有未保存的字幕修改。请先保存，再开始校对或处理建议。', 'warn'), button('保存修改', () => task(save), 'primary'));
      const times = el('div', undefined, 'refine-times');
      const start = el('input'); start.value = refineForm.start; start.setAttribute('aria-label', '校对开始时间');
      const end = el('input'); end.value = refineForm.end; end.setAttribute('aria-label', '校对结束时间');
      const startLabel = el('label', '开始时间', 'field'), endLabel = el('label', '结束时间', 'field');
      startLabel.append(start); endLabel.append(end); times.append(startLabel, endLabel); body.append(times);
      body.append(button('从当前播放位置取 10 分钟', () => {
        try {
          const v = getVideo(), a = Math.max(0, Math.min(86399, Number(v.currentTime) || 0));
          const b = Number.isFinite(v.duration) && v.duration > a ? Math.min(v.duration, a + 600) : Math.min(86400, a + 600);
          refineForm.start = P.clock(a, true); refineForm.end = P.clock(b, true); render();
        } catch(e) { status(e.message); }
      }, 'small'));
      const count = el('p', '', 'muted'); body.append(count);
      function updateCount() {
        refineForm.start = start.value; refineForm.end = end.value;
        try {
          const a = P.parseTime(start.value), b = P.parseTime(end.value);
          if (a < 0 || a >= b || b > 86400) throw new Error();
          const selected = P.refinementSelection(doc, a, b);
          count.textContent = `本区间 ${selected.length} 条字幕；每次最多 120 条。区间边缘按完整字幕句段处理。`;
          count.className = selected.length > 120 ? 'warn' : 'muted';
        } catch { count.textContent = '时间可填秒数或 HH:MM:SS.sss；结束时间必须晚于开始时间。'; count.className = 'warn'; }
      }
      start.oninput = updateCount; end.oninput = updateCount; updateCount();
      const modelLabel = el('label', '候选识别模型', 'field'), model = el('select'); model.setAttribute('aria-label', '候选识别模型');
      for (const [id, label] of [['small','small · 复用已验证模型'], ['medium','medium · 首次使用需下载'], ['large-v3','large-v3 · 首次使用需下载，显存需求更高']]) {
        const option = el('option', label); option.value = id; model.append(option);
      }
      model.value = refineForm.asr_model; model.onchange = () => { refineForm.asr_model = model.value; };
      modelLabel.append(model); body.append(modelLabel);
      const contextLabel = el('label', '课程术语与上下文（可选，最多 4000 字符）', 'field');
      const context = el('textarea'); context.className = 'refine-context'; context.maxLength = 4000; context.value = refineForm.context;
      context.setAttribute('aria-label', '课程术语与上下文'); context.placeholder = '例如：可判定、图灵规约、停机问题。也可粘贴相关课件文字。';
      context.oninput = () => { refineForm.context = context.value; }; contextLabel.append(context); body.append(contextLabel);
      body.append(el('p', '候选在本机生成。DeepSeek 接收候选文字、相邻字幕、识别分数及这里填写的上下文；不发送音频或手动说话人姓名。每批请求会产生 API 费用。', 'muted'));
      const consent = el('input'); consent.type = 'checkbox'; consent.id = 'refine-consent';
      const consentLabel = el('label'); consentLabel.append(consent, document.createTextNode(' 同意发送上述文字数据并承担 DeepSeek API 费用')); body.append(consentLabel, el('p', ''));
      const startButton = button('生成校对建议', () => task(async () => {
        if (dirty) throw new Error('请先保存未保存的字幕修改。');
        if (job && ['queued', 'running'].includes(job.status)) throw new Error('本课次已有任务在运行，请等待完成。');
        const value = P.refinementRequest({start:P.parseTime(start.value), end:P.parseTime(end.value), context:context.value, asr_model:model.value, consent:consent.checked, revision:doc.revision});
        const selected = P.refinementSelection(doc, value.start, value.end);
        if (!selected.length) throw new Error('这个区间没有字幕。');
        if (selected.length > 120) throw new Error('本次超过 120 条字幕，请缩小校对区间。');
        job = await send('REFINE', value); reviewRunId = null; status(job.message); render();
      }), 'primary');
      startButton.disabled = Boolean(job && ['queued', 'running'].includes(job.status)); body.append(startButton);
      if (job && ['queued', 'running'].includes(job.status)) body.append(button('取消当前任务', () => task(async () => { await send('CANCEL', {job:job.id}); status('已请求取消；当前模型计算或 API 请求结束后停止。'); })));
      const runs = doc.refinements || [];
      body.append(el('h3', '校对记录'));
      if (!runs.length) { body.append(el('p', '尚无校对记录。建议先用一小段课堂音频验证效果。', 'muted')); return; }
      const archivable = runs.filter(r => !r.items.some(item => item.status === 'pending')).length;
      body.append(el('p', `已保存 ${runs.length}/20 批历史；${archivable} 批可归档。归档不调用 API。`, 'muted'));
      const archive = button('归档已处理记录', () => task(async () => {
        if (dirty) throw new Error('请先保存未保存的字幕修改，再归档校对记录。');
        if (job && ['queued', 'running'].includes(job.status)) throw new Error('请等待当前任务结束，再归档校对记录。');
        if (!archivable) throw new Error('当前没有可归档的已处理批次，请先处理待确认建议。');
        if (!confirm(`将先备份完整字幕 JSON，再把 ${archivable} 批已处理校对记录移至本机备份。当前字幕不变，含待确认建议的批次保留；恢复旧修订需导入备份。是否归档？`)) return;
        const r = await send('ARCHIVE_REVIEWS', {revision:doc.revision});
        if (!r.document) throw new Error('服务未返回更新后的文档，请重新载入。');
        doc = r.document; reviewRunId = null; render();
        status(`已归档 ${r.archived_runs} 批校对记录。完整备份：${r.archive_file}。当前字幕未改变。`);
      }));
      archive.disabled = !archivable || Boolean(job && ['queued', 'running'].includes(job.status));
      body.append(archive);
      const run = runs.find(r => r.id === reviewRunId) || runs.at(-1); reviewRunId = run.id;
      const history = el('select'); history.className = 'review-history'; history.setAttribute('aria-label', '选择校对记录');
      for (const r of [...runs].reverse()) {
        const option = el('option', `${r.created_at || r.id} · ${P.clock(r.start)}—${P.clock(r.end)} · ${r.items.length} 条`); option.value = r.id; history.append(option);
      }
      history.value = run.id; history.onchange = () => { reviewRunId = history.value; render(); }; body.append(history);
      const pending = run.items.filter(x => x.status === 'pending').length;
      body.append(el('p', `${pending} 条待确认 · 候选模型 ${run.asr_model} · 校对模型 ${run.model}`, 'muted'),
        el('p', '接受会保存到本机并更新视频字幕。对齐成功不代表文字正确；数字、否定词和公式等提示项请回听核对。', 'muted'));
      async function review(item, decision) {
        if (dirty) throw new Error('请先保存未保存的字幕修改，再处理校对建议。');
        if (job && ['queued', 'running'].includes(job.status)) throw new Error('请等待当前任务结束。');
        const r = await send('REVIEW', {run_id:run.id, cue_id:item.cue_id, decision, revision:doc.revision});
        if (!r.document) throw new Error('服务未返回更新后的字幕，请重新载入。');
        doc = r.document; editing = null; replaceTrack(); render();
        status(decision === 'accept' ? '建议已接受并保存；关联笔记需按新字幕重新生成。' : decision === 'restore' ? '已恢复本次校对前的原稿并保存。' : '已拒绝这条建议；原字幕保留。');
      }
      for (const item of run.items) {
        const card = el('div', undefined, 'review-card'); card.dataset.cueId = item.cue_id;
        const top = el('div', undefined, 'cue-top'); top.append(jump(item.original), el('span', `${item.cue_id} · ${P.reviewStatus(item.status)}`, 'review-status')); card.append(top);
        card.append(el('div', '原文', 'review-label'), el('div', item.original.text, 'review-text'));
        if (item.proposed) card.append(el('div', '建议', 'review-label'), el('div', item.proposed.text, 'review-text review-proposed'));
        if (item.reason) card.append(el('div', item.reason, 'review-text'));
        if (item.risks?.length) card.append(el('p', item.risks.join('；'), 'warn'));
        if (item.proposed?.timing_quality === 'segment_needs_review') card.append(el('p', '建议文字未完成字词对齐，使用原句段时间。', 'warn'));
        const details = el('details'), summary = el('summary', `查看 ${item.candidates.length} 个候选`); details.append(summary);
        details.append(el('p', '分数仅反映该识别模型的解码结果，不是准确率，也不能跨模型直接比较。', 'muted'));
        for (const candidate of item.candidates) {
          const row = el('div', undefined, 'candidate');
          row.append(el('div', candidate.text), el('div', `${candidate.id === item.selected_id ? '已选择 · ' : ''}${candidate.source} · 分数 ${Number.isFinite(candidate.score) ? candidate.score.toFixed(3) : '未提供'}`, 'candidate-meta')); details.append(row);
        }
        card.append(details);
        const actions = el('div', undefined, 'bar review-actions');
        if (item.status === 'pending') {
          if (item.proposed) actions.append(button('接受建议', () => task(() => review(item, 'accept')), 'primary'));
          actions.append(button('拒绝建议', () => task(() => review(item, 'reject'))));
        } else if (item.status === 'accepted') actions.append(button('恢复原稿', () => task(() => review(item, 'restore'))));
        card.append(actions); body.append(card);
      }
    }
    function notesUI(body) {
      body.append(el('p','DeepSeek 只接收字幕文本、字幕编号和说话人编号。你填写的说话人姓名保留在本机。章节与知识点均关联原字幕。', 'muted'));
      const consent = el('input'); consent.type = 'checkbox'; consent.id = 'ds-consent';
      const label = el('label'); label.append(consent, document.createTextNode(' 同意将本课字幕发到 DeepSeek，并承担 API 费用'));
      body.append(label, el('p',''));
      body.append(button('交给 DeepSeek 整理', () => task(async () => {
        if (!consent.checked) throw new Error('请先勾选数据发送与 API 费用同意项。');
        if (dirty) await save();
        job = await send('NOTES', {consent: true}); status(job.message); render();
      }), 'primary'));
      if (!doc?.notes) { body.append(el('div','尚无笔记。先生成或导入字幕，再调用 DeepSeek。', 'empty')); return; }
      const index = new Map(doc.segments.map(s => [s.id, s]));
      function references(card, ids) {
        const refs = el('div', undefined, 'refs');
        for (const id of ids || []) {
          const s = index.get(id); if (!s) continue;
          const b = button(P.clock(s.start), () => {
            seek(s.start); tab = 'transcript'; query = ''; page = Math.floor(doc.segments.findIndex(x => x.id === id)/50); render();
            const r = Array.from(root.querySelectorAll('.cue')).find(x => x.dataset.id === id); r?.scrollIntoView({block:'center'});
          }); b.title = s.text; refs.append(b);
        }
        card.append(refs);
      }
      body.append(el('h3','分段摘要'));
      for (const part of doc.notes.parts || []) {
        const card = el('div', undefined, 'note'); card.append(el('div',part.summary,'note-body'));
        references(card, part.source_ids?.length ? [part.source_ids[0]] : []); body.append(card);
      }
      for (const [key, label] of [['chapters','章节结构'],['knowledge_points','知识点'],['formulas','公式 · 待核对'],['review','复习问答']]) {
        body.append(el('h3',label));
        if (key === 'formulas') body.append(el('p','本版未读取板书或课件图像，公式以 LaTeX 文本显示，符号与条件需核对视频。','warn'));
        for (const x of doc.notes[key] || []) {
          const card = el('div', undefined, 'note'); card.append(el('div', x.title,'note-title'),el('div',x.body,'note-body')); references(card,x.source_ids); body.append(card);
        }
      }
    }
    function download(text, type) {
      const blob = new Blob([text], {type: type==='json'?'application/json;charset=utf-8':'text/plain;charset=utf-8'});
      const url = URL.createObjectURL(blob), a = el('a'); a.href = url; a.download = `pku-${course}-${sub}.${type}`;
      a.click(); setTimeout(() => URL.revokeObjectURL(url), 30000);
    }
    function manageUI(body) {
      body.append(el('h3','说话人命名'), el('p','名称由你确认。编号只在本课次内有效，重叠说话与远处提问可能识别错误。','muted'));
      if (doc) {
        for (const [id, name] of Object.entries(doc.speakers || {})) {
          const row = el('div',undefined,'speaker-row'), input = el('input'); input.value = name; input.setAttribute('aria-label', `命名 ${id}`);
          row.append(el('span',id,'muted'), input, button('应用', () => { doc.speakers[id] = input.value.trim() || id; changed(); status('名称已应用；请点击“保存修改”。'); })); body.append(row);
        }
        body.append(button('添加说话人标签', () => {
          const label = prompt('新说话人的显示名称，例如：学生甲'); if (!label?.trim()) return;
          let i = 1; while (P.own(doc.speakers,`MANUAL_${i}`)) i++;
          doc.speakers[`MANUAL_${i}`] = label.trim(); changed(); render();
        }), button('保存修改', () => task(save), 'primary'));
      }
      body.append(el('h3','保存和导出'));
      const exports = el('div',undefined,'bar');
      for (const type of ['json','srt','vtt','txt','md']) exports.append(button(type.toUpperCase(), () => {
        if (!doc) { status('当前没有可导出的字幕。'); return; }
        download(P.exportDocument(doc,type),type);
      }));
      exports.append(button('音频 WAV', () => task(async () => { await send('AUDIO'); status('音频导出已交给浏览器下载。'); })));
      body.append(exports,el('p','JSON 包含完整字幕、说话人名称和校对记录，可备份或回导。MD 包含笔记、时间位置和修订记录。导出使用当前编辑内容。','muted'));
      const file = el('input'); file.type = 'file'; file.accept = '.json,application/json'; file.setAttribute('aria-label','导入 JSON 字幕');
      file.onchange = () => task(async () => {
        const f = file.files[0]; if (!f) return;
        if (f.size > 20*1024*1024) throw new Error('JSON 文件超过 20 MiB。');
        const value = P.validateImport(JSON.parse(await f.text()),course,sub);
        if (doc?.segments.length && !confirm('导入将替换当前编辑。建议先导出 JSON 备份。继续？')) return;
        const revision = doc?.revision || 0;
        doc = {...value, revision}; changed(); render(); status('已导入到编辑区；核对后点击“保存修改”。导入笔记不直接作为可信结果保留。');
      });
      body.append(file,el('h3','本机连接'),button('检查服务', () => task(async () => {
        const h = await send('HEALTH'); status(`本机服务 ${h.version}\nFFmpeg ${h.ffmpeg?'已安装':'未安装'}；WhisperX ${h.whisperx?'已安装':'未安装'}\n说话人分离 ${h.diarization_configured?'已配置':'未配置 HF_TOKEN'}；DeepSeek ${h.deepseek_configured?'已配置':'未配置密钥'}`);
      })));
      for (const w of doc?.warnings || []) body.append(el('p',w,'warn'));
    }
    function render() {
      for (const b of root.querySelectorAll('[data-tab]')) b.setAttribute('aria-selected', String(b.dataset.tab===tab));
      const body = $('.body'); body.replaceChildren();
      if (tab === 'transcript') transcriptUI(body); else if (tab === 'refine') refinementUI(body); else if (tab === 'notes') notesUI(body); else manageUI(body);
    }
    async function poll() {
      if (polling || busy || $('.panel').hidden) return;
      polling = true;
      try {
        const r = await send('JOBS');
        const next = r.jobs.filter(x => ['queued','running'].includes(x.status)).at(-1) || (job && r.jobs.find(x => x.id === job.id));
        if (next) {
          const ended = job?.status !== next.status && ['done','error','cancelled'].includes(next.status);
          job = next; status(`${job.message}${job.status==='running'?` · ${job.progress}%`:''}`);
          $('.progress span').style.width = `${job.progress}%`;
          if (ended) {
            const done = job.status === 'done';
            job = null;
            if (!dirty && done) await reload(); else render();
          }
        }
      } catch(e) { if (job && ['running','queued'].includes(job.status)) status(e.message); }
      finally { polling = false; }
    }
    function updatePlayback() {
      if (!video || !doc) return;
      active = doc.segments.filter(s => s.start <= video.currentTime && video.currentTime < s.end).map(s=>s.id);
      const key = active.join(',');
      if (key === lastActive) return; lastActive = key;
      for (const row of root.querySelectorAll('.cue')) row.classList.toggle('active',active.includes(row.dataset.id));
    }
    $('.launcher').onclick = () => {
      $('.panel').hidden = !$('.panel').hidden;
      if (!$('.panel').hidden && !doc) task(async () => { await reload(); status('已连接本机。可检测媒体并生成字幕。'); });
    };
    $('#close').onclick = () => { $('.panel').hidden = true; };
    $('#settings').onclick = () => send('OPEN_OPTIONS').catch(e=>status(e.message));
    $('#toggle-play').onclick = () => task(async () => { const v=getVideo(); if(v.paused) await v.play(); else v.pause(); });
    $('#speed').onchange = () => { try { getVideo().playbackRate=Number($('#speed').value); } catch(e) { status(e.message); } };
    $('#show-captions').onchange = () => { if (track) track.mode=$('#show-captions').checked?'showing':'disabled'; };
    for (const b of root.querySelectorAll('[data-tab]')) b.onclick = () => { tab=b.dataset.tab; render(); };
    const beforeUnload = e => { if(dirty) { e.preventDefault(); e.returnValue=''; } };
    window.addEventListener('beforeunload',beforeUnload);
    const watch = setInterval(() => {
      if (currentKey() !== initialKey) {
        if (track) track.mode='disabled';
        clearInterval(watch); clearInterval(poller); window.removeEventListener('beforeunload',beforeUnload); host.remove(); mount(); return;
      }
      const found = document.querySelector('#cmc_player_video');
      if (found instanceof HTMLVideoElement && found !== video) {
        if (track) track.mode='disabled';
        video=found; track=video.addTextTrack('subtitles','回放助手','zh'); replaceTrack();
      }
      if (!$('.panel').hidden) updatePlayback();
    }, 500);
    const poller = setInterval(poll,2500);
    render();
  }
  mount();
})();
