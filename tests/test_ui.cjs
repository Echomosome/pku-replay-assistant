// Integration against the supplied real player DOM when EVIDENCE_DIR is set.
// Network, Chrome messaging and playback clock are mocked; no PKU login is attempted.
'use strict';
const {chromium}=require('playwright');
const fs=require('node:fs');const path=require('node:path');const assert=require('node:assert/strict');
(async()=>{
  const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
  try {
    const page=await browser.newPage({viewport:{width:1440,height:1000}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    let html=process.env.EVIDENCE_DIR?fs.readFileSync(path.join(process.env.EVIDENCE_DIR,'05_player.html'),'utf8'):
      '<!doctype html><html><body><div class="course-info__header">演示播放器</div><div id="cmcPlayer_container"><video id="cmc_player_video"></video></div></body></html>';
    html=html.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,'').replace(/<link\b[^>]*>/gi,'');
    await page.route('**/*',route=>route.request().isNavigationRequest()?route.fulfill({contentType:'text/html',body:html}):route.abort());
    const samplePath=path.join(__dirname,'../demo/sample-transcript.json');
    const sample=fs.existsSync(samplePath)?JSON.parse(fs.readFileSync(samplePath,'utf8')):{
      course_id:'12345',sub_id:'67890',title:'合成界面测试（非真实转写）',speakers:{SPEAKER_00:'讲者甲'},
      segments:[{id:'s000000',start:12.25,end:18.5,text:'合成字幕第一句',speaker:'SPEAKER_00'},
        {id:'s000001',start:30,end:35,text:'合成字幕第二句',speaker:'SPEAKER_00'},
        {id:'s000002',start:600.25,end:605,text:'点击时间定位课堂内容',speaker:'SPEAKER_00'}]};
    sample.revision=1;
    sample.notes={parts:[{summary:'人工演示摘要',source_ids:['s000002']}],
      chapters:[],knowledge_points:[{title:'演示知识点',body:'跳回原视频核对',source_ids:['s000002']}],formulas:[],review:[]};
    await page.addInitScript(({doc})=>{
      let saved=doc;
      globalThis.chrome={runtime:{sendMessage:async m=>{
        if(m.action==='LOAD')return {ok:true,data:{document:structuredClone(saved)}};
        if(m.action==='SAVE'){saved=structuredClone(m.document);saved.revision++;delete saved.notes;return {ok:true,data:{document:structuredClone(saved)}};}
        if(m.action==='JOBS')return {ok:true,data:{jobs:[]}};
        if(m.action==='META')return {ok:true,data:{title:'交互测试（非真实 ASR）',media:[{url:'https://resourcese.pku.edu.cn/demo.mp4',type:'mp4',label:'教师机'}],platform_transcript:{status:'empty',count:0}}};
        if(m.action==='HEALTH')return {ok:true,data:{version:'test',ffmpeg:true,whisperx:false}};
        return {ok:false,error:'mock unsupported'};
      }}};
      addEventListener('DOMContentLoaded',()=>{
        const v=document.querySelector('#cmc_player_video');let time=0;
        Object.defineProperty(v,'readyState',{get:()=>4});Object.defineProperty(v,'duration',{get:()=>7171});
        Object.defineProperty(v,'currentTime',{get:()=>time,set:x=>{time=x;}});
      });
    },{doc:sample});
    await page.goto('https://onlineroomse.pku.edu.cn/player?course_id=12345&sub_id=67890&app_id=demo&auth_data=demo');
    await page.addScriptTag({path:path.join(__dirname,'../extension/core.js')});
    await page.addScriptTag({path:path.join(__dirname,'../extension/content.js')});
    const panel=page.locator('#pku-replay-assistant');
    await panel.getByRole('button',{name:'字幕 · 复习',exact:true}).click();
    await panel.locator('.cue').first().waitFor();
    assert.equal(await panel.locator('.cue').count(),3);
    await panel.getByRole('button',{name:'00:10:00',exact:true}).click();
    assert.equal(await page.locator('video').evaluate(v=>v.currentTime),600.25);
    await panel.getByRole('button',{name:'AI 笔记',exact:true}).click();
    await panel.locator('.note .refs button').last().click();
    assert.equal(await page.locator('video').evaluate(v=>v.currentTime),600.25);
    const search=panel.locator('input[type=search]');await search.fill('点击时间');
    assert.equal(await panel.locator('.cue').count(),1);await search.fill('');
    await panel.getByRole('button',{name:'编辑',exact:true}).first().click();
    await panel.getByRole('textbox',{name:'字幕文本',exact:true}).fill('编辑后的字幕 <script>不会执行</script>');
    await panel.getByRole('button',{name:'应用编辑',exact:true}).click();
    await panel.getByRole('button',{name:'保存修改',exact:true}).click();
    await panel.getByRole('button',{name:'管理 / 导出',exact:true}).click();
    await panel.getByRole('textbox',{name:'命名 SPEAKER_00',exact:true}).fill('老师（手动命名）');
    await panel.getByRole('button',{name:'应用',exact:true}).first().click();
    await panel.getByRole('button',{name:'保存修改',exact:true}).click();
    const exported=page.waitForEvent('download');
    await panel.getByRole('button',{name:'SRT',exact:true}).click();
    const download=await exported;const file=await download.path();const srt=fs.readFileSync(file,'utf8');
    assert.match(srt,/00:00:12,250 --> 00:00:18,500/);assert.match(srt,/老师（手动命名）/);assert.match(srt,/&lt;script&gt;/);
    await panel.getByRole('button',{name:'字幕',exact:true}).click();
    await panel.getByRole('button',{name:'检测媒体',exact:true}).click();
    await panel.locator('.status').filter({hasText:'平台字幕为空'}).waitFor();
    assert.equal(await page.locator('video').evaluate(v=>Array.from(v.textTracks).filter(t=>t.label==='回放助手')[0]?.cues.length),3);
    // Replacing player element must attach captions to the new video, without Vue access.
    await page.locator('video').evaluate(v=>v.replaceWith(v.cloneNode()));
    await page.waitForTimeout(650);
    assert.equal(await page.locator('video').evaluate(v=>v.textTracks[0]?.cues.length),3);
    assert.deepEqual(errors,[]);
    const out=process.env.UI_SCREENSHOT;
    if(out)await page.screenshot({path:out,fullPage:false});
    console.log('PASS UI: real DOM injection, load, caption seek, note citation seek, search, text edit, rename, save, SRT export, native captions, player replacement; zero page errors.');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
