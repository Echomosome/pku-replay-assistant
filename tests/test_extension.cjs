'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const P = require('../extension/core.js');

test('normalize string, array and object media; both recorded formats', () => {
  const base = 'https://resourcese.pku.edu.cn/v/';
  assert.equal(P.normalizeMedia(JSON.stringify({save_playback:{contents:base+'a.mp4',is_m3u8:'no'}}))[0].type,'mp4');
  assert.equal(P.normalizeMedia({save_playback:{contents:[{url:base+'a.m3u8'}],is_m3u8:'yes'}})[0].type,'hls');
  assert.equal(P.normalizeMedia({save_playback:{contents:{teacher:{url:base+'a.mp4'},screen:{src:base+'b.mp4'}}}}).length,2);
  assert.throws(()=>P.normalizeMedia({save_playback:{contents:'https://evil.test/a.mp4'}}));
});
test('JWT in encoded Yii cookie; no eval or serialization execution', () => {
  const jwt='eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature';
  assert.equal(P.extractJWT(encodeURIComponent(`a:2:{i:1;s:50:"${jwt}";}`)),jwt);
  assert.throws(()=>P.extractJWT('<JWT>'));
});
test('exports preserve millisecond boundaries, speaker names and safe subtitle text', () => {
  const d={course_id:'1',sub_id:'2',title:'test',speakers:{S0:'老师'},segments:[{id:'s0',start:59.9996,end:61.1,text:'<script>文本',speaker:'S0'}]};
  assert.match(P.exportDocument(d,'srt'),/00:01:00,000 --> 00:01:01,100/);
  assert.match(P.exportDocument(d,'vtt'),/^WEBVTT/);
  assert.match(P.exportDocument(d,'vtt'),/老师：&lt;script&gt;文本/);
  assert.equal(P.parseTime('01:02:03.5'),3723.5);
  assert.throws(()=>P.parseTime('1:60:00'));
  assert.equal(P.validateImport(d,'1','2'),d);
  assert.throws(()=>P.validateImport(d,'1','3'));
});
test('actual attachment fixtures: init, formats and empty transcript', {skip:!process.env.EVIDENCE_DIR}, () => {
  const read = file => JSON.parse(fs.readFileSync(path.join(process.env.EVIDENCE_DIR,file),'utf8'));
  const row=read('07_get_sub_info.json').list[0];
  assert.equal(P.normalizeMedia(row.sub_content)[0].type,'mp4');
  const survey=read('16_lesson_format_survey.json');
  assert.deepEqual(survey.map(x=>x.is_m3u8).sort(),['no','yes']);
  const api=read('09_transcript_api.json');
  const t=JSON.parse(api.v2.text);
  assert.equal(t.list[0].all_content.filter(x=>x.zhtext.trim()||x.entext.trim()).length,0);
});

test('background uses exact auth_data+app_id+Bearer and exposes no JWT to content',async () => {
  const jwt='eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature';
  let listener;const requests=[];
  const ctx={URL,AbortSignal,console,PKU:P,importScripts(){},
    chrome:{runtime:{id:'test',getURL:n=>'chrome-extension://test/'+n,
      onMessage:{addListener(fn){listener=fn;}},openOptionsPage:async()=>{}},
      action:{onClicked:{addListener(){}}},
      permissions:{contains:async()=>true},
      storage:{local:{setAccessLevel:async()=>{},get:async()=>({pairingToken:'pair'}),set:async()=>{}}},
      cookies:{getAll:async()=>[{name:'_token',domain:'.pku.edu.cn',path:'/',value:encodeURIComponent(`s:20:"${jwt}";`)}]},downloads:{}},
    fetch:async(url,options)=>{
      requests.push({url:String(url),options});
      const data=String(url).includes('get-sub-info')?{code:0,list:[{sub_id:'2',title:'t',sub_content:JSON.stringify({save_playback:{contents:'https://resourcese.pku.edu.cn/a.mp4',is_m3u8:'no'}})}]}:
        {code:0,list:[{all_content:[{time:'',zhtext:'',entext:''}]}]};
      return {ok:true,json:async()=>data};
    }};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../extension/background.js'),'utf8'),ctx);
  const sender={id:'test',url:'https://onlineroomse.pku.edu.cn/player?course_id=1&sub_id=2&app_id=app&auth_data=per-lesson'};
  const r=await new Promise(resolve=>listener({action:'META'},sender,resolve));
  assert.equal(r.ok,true);assert.equal(r.data.media[0].type,'mp4');
  const u=new URL(requests[0].url);
  assert.equal(u.searchParams.get('auth_data'),'per-lesson');assert.equal(u.searchParams.get('app_id'),'app');
  assert.equal(requests[0].options.headers.Authorization,'Bearer '+jwt);
  assert.equal(r.data.platform_transcript.status,'empty');
  assert.equal(JSON.stringify(r).includes(jwt),false);
  const denied=await new Promise(resolve=>listener({action:'META'},{id:'test',url:'https://evil.test/player'},resolve));
  assert.equal(denied.ok,false);
});
