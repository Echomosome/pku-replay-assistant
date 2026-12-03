'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const P = require('../extension/core.js');

function sample() {
  const original = {start:10,end:14,text:'这个问题不可判断。',speaker:'S0',timing_quality:'forced_alignment',words:[{word:'这个问题不可判断。',start:10,end:14}]};
  const proposed = {...original,text:'这个问题不可判定。',words:[{word:'这个问题不可判定。',start:10,end:14}]};
  return {schema_version:1,course_id:'1',sub_id:'2',revision:1,title:'合成校对测试',speakers:{S0:'老师'},
    segments:[{id:'s0',...original},{id:'s1',start:20,end:24,text:'我们看一个反例。',speaker:'S0',timing_quality:'segment_needs_review'}],
    refinements:[{id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',created_at:'2026-10-27T10:00:00Z',asr_model:'small',model:'test-model',start:0,end:600,context:'计算理论',items:[{
      cue_id:'s0',original,proposed,candidates:[{id:'c0',text:original.text,score:null,source:'original'},
        {id:'c1',text:proposed.text,score:-0.41,source:'whisper:small'}],selected_id:'c1',reason:'术语与声音候选一致。',risks:['合成风险提示'],status:'pending'}]}]};
}

test('refinement request rejects invalid scope/model/consent and strips unrelated fields', () => {
  const value = {start:0,end:600,context:'规约',asr_model:'small',consent:true,revision:3};
  assert.deepEqual(P.refinementRequest({...value,course_id:'evil',url:'https://evil.invalid',token:'secret'}),value);
  for (const patch of [{start:-1},{start:600},{end:Infinity},{end:86401},{context:'x'.repeat(4001)},{context:{}},{asr_model:'../custom'},{consent:'true'},{revision:0},{revision:2.5}]) {
    assert.throws(() => P.refinementRequest({...value,...patch}));
  }
});

test('selection includes full intersecting cues and excludes touching boundaries', () => {
  const doc = sample();
  assert.deepEqual(P.refinementSelection(doc,14,20),[]);
  assert.deepEqual(P.refinementSelection(doc,12,21).map(s=>s.id),['s0','s1']);
  assert.deepEqual(P.refinementSelection(doc,0,10),[]);
});

test('review request permits only valid identifiers and explicit decisions', () => {
  const request = {run_id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',cue_id:'s0',decision:'accept',revision:2};
  assert.deepEqual(P.reviewRequest({...request,text:'injected transcript'}),request);
  for (const patch of [{run_id:'../other'},{cue_id:''},{decision:'rewrite'},{revision:NaN}]) {
    assert.throws(()=>P.reviewRequest({...request,...patch}));
  }
});

test('exports preserve revision evidence while subtitles use only current accepted text', () => {
  const doc = sample();
  assert.deepEqual(JSON.parse(P.exportDocument(doc,'json')).refinements,doc.refinements);
  const md = P.exportDocument(doc,'md');
  assert.match(md,/当前字幕/); assert.match(md,/AI 校对记录 a{32}/);
  assert.match(md,/原文：这个问题不可判断/); assert.match(md,/建议：这个问题不可判定/);
  assert.match(md,/待确认/); assert.match(md,/合成风险提示/);
  const srt = P.exportDocument(doc,'srt');
  assert.match(srt,/不可判断/); assert.doesNotMatch(srt,/不可判定/);
  Object.assign(doc.segments[0],doc.refinements[0].items[0].proposed);
  doc.refinements[0].items[0].status='accepted';
  assert.match(P.exportDocument(doc,'vtt'),/不可判定/);
  assert.match(P.exportDocument(doc,'md'),/已接受/);
});

test('JSON import accepts intact review history and rejects malformed nested records', () => {
  const doc=sample(); assert.equal(P.validateImport(doc,'1','2'),doc);
  for (const mutate of [d=>{d.refinements={};},d=>{d.refinements[0].items[0].original=null;},
    d=>{d.refinements[0].items[0].candidates=null;},d=>{d.refinements[0].items[0].cue_id='absent';},
    d=>{d.refinements[0].items[0].risks={};},d=>{d.refinements[0].items[0].proposed.end=Infinity;}]) {
    const bad=structuredClone(doc);mutate(bad);assert.throws(()=>P.validateImport(bad,'1','2'));
  }
});

test('JSON import rejects forged or inconsistent revision evidence before rendering', () => {
  const cases = [
    ['too many runs',d=>{d.refinements=Array.from({length:21},(_,i)=>({...structuredClone(d.refinements[0]),id:i.toString(16).padStart(32,'0')}));}],
    ['duplicate run',d=>{d.refinements.push(structuredClone(d.refinements[0]));}],
    ['nonhex run',d=>{d.refinements[0].id='x'.repeat(32);}],
    ['empty items',d=>{d.refinements[0].items=[];}],
    ['duplicate cue',d=>{d.refinements[0].items.push(structuredClone(d.refinements[0].items[0]));}],
    ['object status',d=>{d.refinements[0].items[0].status={toString:'broken'};}],
    ['inherited status',d=>{d.refinements[0].items[0].status='__proto__';}],
    ['null candidate set',d=>{d.refinements[0].items[0].candidates=[];}],
    ['duplicate candidate',d=>{d.refinements[0].items[0].candidates[1].id='c0';}],
    ['out of range candidate',d=>{d.refinements[0].items[0].candidates[1].id='c6';}],
    ['boolean score',d=>{d.refinements[0].items[0].candidates[1].score=true;}],
    ['forged c0',d=>{d.refinements[0].items[0].candidates[0].text='伪造原文';}],
    ['wrong first candidate',d=>{d.refinements[0].items[0].candidates.reverse();}],
    ['missing selection',d=>{d.refinements[0].items[0].selected_id='c5';}],
    ['object selection',d=>{d.refinements[0].items[0].selected_id={};}],
    ['unselected rewrite',d=>{d.refinements[0].items[0].proposed.text='凭空增加';}],
    ['speaker rewrite',d=>{d.refinements[0].items[0].proposed.speaker='S1';}],
    ['time outside original',d=>{d.refinements[0].items[0].proposed.end=14.1;}],
    ['pending with no edit',d=>{d.refinements[0].items[0].proposed=null;}],
    ['unchanged with proposal',d=>{d.refinements[0].items[0].status='unchanged';}],
    ['context length',d=>{d.refinements[0].context='文'.repeat(4001);}],
    ['reason length',d=>{d.refinements[0].items[0].reason='文'.repeat(1001);}],
    ['risk length',d=>{d.refinements[0].items[0].risks=['文'.repeat(301)];}],
    ['risk count',d=>{d.refinements[0].items[0].risks=Array(21).fill('风险');}],
    ['word outside original',d=>{d.refinements[0].items[0].original.words[0].start=9.9;}],
    ['word descending',d=>{d.refinements[0].items[0].original.words=[{word:'一',start:12,end:13},{word:'二',start:11,end:12}];}],
  ];
  for (const [label, mutate] of cases) {
    const bad=sample();mutate(bad);assert.throws(()=>P.validateImport(bad,'1','2'),label);
  }
  const unchanged=sample(), item=unchanged.refinements[0].items[0];
  item.proposed=null;item.selected_id=null;item.status='uncertain';
  assert.equal(P.validateImport(unchanged,'1','2'),unchanged);
  assert.equal(P.reviewStatus({toString:null}),'未知状态');
  assert.equal(P.reviewStatus('__proto__'),'未知状态');
});

function background() {
  let listener;
  const requests=[];
  const ctx={URL,AbortSignal,PKU:P,importScripts(){},
    chrome:{runtime:{id:'test-extension',getURL:n=>'chrome-extension://test-extension/'+n,
      onMessage:{addListener(fn){listener=fn;}},openOptionsPage:async()=>{}},action:{onClicked:{addListener(){}}},
      storage:{local:{setAccessLevel:async()=>{},get:async()=>({pairingToken:'local-pairing'}),set:async()=>{}}}},
    fetch:async(url,options)=>{requests.push({url:String(url),options});return {ok:true,json:async()=>({id:'job',document:sample()})};}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../extension/background.js'),'utf8'),ctx);
  const sender={id:'test-extension',url:'https://onlineroomse.pku.edu.cn/player?course_id=1&sub_id=2'};
  return {requests,sender,send:(message,from=sender)=>new Promise(resolve=>listener(message,from,resolve))};
}

test('REFINE uses trusted player lesson and cached local audio without platform cookie lookup', async () => {
  const b=background();
  const result=await b.send({action:'REFINE',course_id:'9',sub_id:'99',start:0,end:600,context:'术语',asr_model:'medium',consent:true,revision:1,url:'https://evil.invalid',cookie:'secret'});
  assert.equal(result.ok,true);assert.equal(b.requests.length,1);
  assert.equal(b.requests[0].url,'http://127.0.0.1:8765/v1/jobs');
  assert.deepEqual(JSON.parse(b.requests[0].options.body),{kind:'refine',course_id:'1',sub_id:'2',start:0,end:600,context:'术语',asr_model:'medium',consent:true,revision:1});
  assert.equal(b.requests[0].options.headers.Authorization,'Bearer local-pairing');
});

test('REFINE without explicit consent is rejected before any network request', async () => {
  const b=background();
  const result=await b.send({action:'REFINE',start:0,end:600,context:'',asr_model:'small',consent:false,revision:1});
  assert.equal(result.ok,false);assert.equal(b.requests.length,0);
});

test('REVIEW cannot route to another course or inject replacement subtitle data', async () => {
  const b=background();
  const result=await b.send({action:'REVIEW',course_id:'9',sub_id:'99',run_id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',cue_id:'s0',decision:'restore',revision:4,text:'injected'});
  assert.equal(result.ok,true);assert.equal(b.requests[0].url,'http://127.0.0.1:8765/v1/lessons/1:2/review');
  assert.deepEqual(JSON.parse(b.requests[0].options.body),{run_id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',cue_id:'s0',decision:'restore',revision:4});
  const denied=await b.send({action:'REVIEW',run_id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',cue_id:'s0',decision:'accept',revision:1},{id:'test-extension',url:'https://evil.invalid/player?course_id=1&sub_id=2'});
  assert.equal(denied.ok,false);assert.equal(b.requests.length,1);
});

test('ARCHIVE_REVIEWS uses trusted lesson, whitelists revision, and rejects invalid versions', async () => {
  const b=background();
  const result=await b.send({action:'ARCHIVE_REVIEWS',course_id:'9',sub_id:'99',revision:7,path:'../../outside',document:{segments:[]}});
  assert.equal(result.ok,true);
  assert.equal(b.requests[0].url,'http://127.0.0.1:8765/v1/lessons/1:2/archive-reviews');
  assert.deepEqual(JSON.parse(b.requests[0].options.body),{revision:7});
  for (const revision of [undefined,0,-1,1.1,'7']) {
    assert.equal((await b.send({action:'ARCHIVE_REVIEWS',revision})).ok,false);
  }
  assert.equal(b.requests.length,1);
});

let chromium;
try { ({chromium}=require('playwright')); } catch { /* Optional browser integration dependency. */ }
const browserAvailable=chromium && fs.existsSync(chromium.executablePath());
test('browser: consent, review, restore, safe rendering, caption refresh and dirty edit guard', {skip:!browserAvailable}, async () => {
  const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
  try {
    const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>route.request().isNavigationRequest()?route.fulfill({contentType:'text/html',body:'<!doctype html><html><body><video id="cmc_player_video"></video></body></html>'}):route.abort());
    const doc=sample();doc.refinements[0].items[0].reason='<img src=x onerror="globalThis.XSS=true">';
    await page.addInitScript(({doc})=>{
      let saved=doc;globalThis.__messages=[];let job=null;
      globalThis.chrome={runtime:{sendMessage:async m=>{
        globalThis.__messages.push(structuredClone(m));
        if(m.action==='LOAD')return {ok:true,data:{document:structuredClone(saved)}};
        if(m.action==='JOBS')return {ok:true,data:{jobs:job?[{...job,status:'done',progress:100,message:'完成'}]:[]}};
        if(m.action==='REFINE'){job={id:'job1',lesson_key:'1:2',kind:'refine',status:'queued',message:'等待测试',progress:0};return {ok:true,data:job};}
        if(m.action==='REVIEW'){
          const item=saved.refinements[0].items[0], cue=saved.segments[0];
          if(m.decision==='accept'){Object.assign(cue,structuredClone(item.proposed));item.status='accepted';}
          else if(m.decision==='restore'){Object.assign(cue,structuredClone(item.original));item.status='restored';}
          else item.status='rejected';
          saved.revision++;delete saved.notes;return {ok:true,data:{document:structuredClone(saved)}};
        }
        if(m.action==='SAVE'){saved=structuredClone(m.document);saved.revision++;return {ok:true,data:{document:structuredClone(saved)}};}
        return {ok:false,error:'mock unsupported'};
      }}};
      addEventListener('DOMContentLoaded',()=>{
        const v=document.querySelector('video');let time=0;
        Object.defineProperty(v,'readyState',{get:()=>4});Object.defineProperty(v,'duration',{get:()=>1200});
        Object.defineProperty(v,'currentTime',{get:()=>time,set:x=>{time=x;}});
      });
    },{doc});
    page.on('dialog',dialog=>dialog.accept());
    await page.goto('https://onlineroomse.pku.edu.cn/player?course_id=1&sub_id=2');
    await page.addScriptTag({path:path.join(__dirname,'../extension/core.js')});
    await page.addScriptTag({path:path.join(__dirname,'../extension/content.js')});
    const panel=page.locator('#pku-replay-assistant');
    await panel.getByRole('button',{name:'字幕 · 复习',exact:true}).click();
    await panel.locator('.cue').first().waitFor();
    await panel.getByRole('button',{name:'AI 校对',exact:true}).click();
    await panel.getByRole('button',{name:'生成校对建议',exact:true}).click();
    assert.equal(await page.evaluate(()=>__messages.filter(m=>m.action==='REFINE').length),0);
    assert.match(await panel.locator('.status').innerText(),/同意/);
    await panel.locator('#refine-consent').check();
    await panel.getByRole('button',{name:'生成校对建议',exact:true}).click();
    await page.waitForFunction(()=>__messages.some(m=>m.action==='REFINE'));
    await panel.getByRole('button',{name:'生成校对建议',exact:true}).waitFor({state:'visible'});
    await page.waitForFunction(()=>__messages.filter(m=>m.action==='LOAD').length>=2);
    assert.equal(await panel.locator('.review-card img').count(),0);
    assert.equal(await page.evaluate(()=>globalThis.XSS),undefined);
    await panel.locator('.review-card .jump').click();assert.equal(await page.locator('video').evaluate(v=>v.currentTime),10);
    await panel.getByRole('button',{name:'接受建议',exact:true}).click();
    await panel.getByRole('button',{name:'恢复原稿',exact:true}).waitFor();
    assert.match(await page.locator('video').evaluate(v=>v.textTracks[0].cues[0].text),/不可判定/);
    await panel.getByRole('button',{name:'恢复原稿',exact:true}).click();
    await panel.locator('.review-status').filter({hasText:'已恢复原稿'}).waitFor();
    assert.match(await page.locator('video').evaluate(v=>v.textTracks[0].cues[0].text),/不可判断/);
    await panel.getByRole('button',{name:'字幕',exact:true}).click();
    await panel.getByRole('button',{name:'编辑',exact:true}).first().click();
    await panel.getByRole('textbox',{name:'字幕文本',exact:true}).fill('人工修订。');
    await panel.getByRole('button',{name:'应用编辑',exact:true}).click();
    await panel.getByRole('button',{name:'AI 校对',exact:true}).click();
    await panel.locator('#refine-consent').check();
    await panel.getByRole('button',{name:'生成校对建议',exact:true}).click();
    assert.equal(await page.evaluate(()=>__messages.filter(m=>m.action==='REFINE').length),1);
    assert.match(await panel.locator('.status').innerText(),/先保存/);
    await panel.getByRole('button',{name:'保存修改',exact:true}).click();
    const saved=await page.evaluate(()=>__messages.filter(m=>m.action==='SAVE').at(-1).document.segments[0]);
    assert.equal(saved.timing_quality,'manual');assert.equal(saved.words,undefined);
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
});
