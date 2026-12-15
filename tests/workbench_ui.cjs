// The standalone viewer has no framework or network dependencies. Exercise the
// same event handlers and coordinate logic as the browser with local fixtures.
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.resolve(__dirname, '../src/pineye/assets/workbench.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const sample = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../examples/pulse_link/baseline/pcb_layout.json')));
function makeReport(id='A') {
  return {projectId:id,projectName:id,generatedAt:'2026-01-01T00:00:00Z',summary:{score:80,error_count:1,warning_count:0},
    dimensions:{health:{score:85},coverage:{ruleCount:1},evidence:{present:5,total:5,missing:[]}},layout:sample,
    findings:[{designator:'U2',pin:'2',title:'U2 接错网络',rule_id:'route',severity:'error'}],
    tasks:[{id:'u2',status:'open',severity:'error',title:'核对 U2'}],protectedPins:['U1.1','U2.1'],verdict:'NO_GO',
    evidence:{bom:true,pcb:true,schDrc:true,pcbDrc:true},coverage:{nets:{covered:1,total:3,percent:33.3}},variant:''};
}
function browser(embedded=null,answer=makeReport()) {
  const controls=new Map(),events={},stored=new Map(),calls=[];
  function el(key) {
    if((key==='board'||key==='samplePlot')&&!controls.has(key)) return null;
    if(!controls.has(key)) controls.set(key,{innerHTML:'',textContent:'',value:'',open:false,hidden:false,classList:{add(){},remove(){},toggle(){}},
      showModal(){this.open=true;},close(){this.open=false;},setAttribute(){},removeAttribute(){}});
    return controls.get(key);
  }
  el('embedded').textContent=JSON.stringify(embedded);
  const context=vm.createContext({
    document:{getElementById:el,addEventListener:(name,fn)=>events[name]=fn},
    window:{scrollTo(){}},localStorage:{getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)},
    fetch:async (route,opts)=>{calls.push({route,opts,body:opts.body&&JSON.parse(opts.body)});return {ok:true,json:async()=>answer};},
    setTimeout:()=>1,clearTimeout(){},requestAnimationFrame:()=>1,cancelAnimationFrame(){},btoa:s=>Buffer.from(s,'binary').toString('base64'),console,
    Blob,Uint8Array,TextDecoder,
  });
  const symbols='state,register,selectProject,taskKey,boot,mapModel,mapDetail,dispatch,issuesView,bind,readReview,stageFiles,packed,candidateReady,safeEmbedded,submitImport,api,runAnalysis,downloadable,mountMap,boardLabel,signoffView,tasksView,historyView,diffView';
  vm.runInContext(script.replace('boot();\n})();','globalThis.workbench={'+symbols+'};\n})();'),context);
  return {w:context.workbench,el,events,stored,calls,controls};
}
test('online loads the labeled public sample and sends only explicit AI consent',async()=>{
  const {w,el,calls}=browser();await w.boot();
  assert.deepEqual(calls[0].body,{demo:'cube'});
  assert.equal(calls[0].opts.headers['X-PinEye'],'1');
  assert.match(el('main').innerHTML,/公开样例/);
  assert.match(el('main').innerHTML,/85/);
  el('allowAi').checked=false;el('mcu').value=' U3 ';
  await w.dispatch('rerun',{});
  assert.equal(calls.at(-1).body.ai,false);assert.equal(calls.at(-1).body.mcu,'U3');
  el('allowAi').checked=true;await w.dispatch('rerun',{});
  assert.equal(calls.at(-1).body.ai,true);assert.equal(w.state.projects.get('A').source.ai,false);
});
test('offline report renders locally and keeps embedded data out of markup',async()=>{
  const unsafe='</script><img src=x onerror=remote()>';
  const r=makeReport();r.projectName=unsafe;r.findings[0].title=unsafe;
  const {w,el,calls}=browser(r);await w.boot();assert.equal(w.state.offline,true);
  assert.equal(calls.length,0);assert.doesNotMatch(el('main').innerHTML,/<img src/);
  assert.equal(JSON.parse(w.safeEmbedded({unsafe})).unsafe,unsafe);
  assert.doesNotMatch(w.safeEmbedded({unsafe}),/<\/script>/i);
  await assert.rejects(w.api('doctor'),/离线报告/);
  assert.equal(calls.length,0);assert.equal((html.match(/<script id="embedded" type="application\/json">null<\/script>/g)||[]).length,1);
});
test('risk map preserves real locations, differentiates uncovered pads and follows a finding',()=>{
  const {w}=browser(),r=makeReport(),model=w.mapModel(r);
  assert.equal(model.minX,0);assert.equal(model.maxX,80);assert.equal(model.groups.length,2);
  const item=(ref,pin)=>model.points.find(v=>v.ref===ref&&v.pin===pin);
  assert.equal(item('U2','2').level,'err');assert.equal(item('U1','1').level,'ok');assert.equal(item('U1','2').level,'neutral');
  assert.deepEqual([item('U2','2').x,item('U2','2').y],[80,20]);
  assert.match(w.mapDetail(r,'U2','2'),/U2 接错网络/);assert.doesNotMatch(w.mapDetail(r,'U1'),/U2 接错网络/);
  r.layout={components:[{designator:'U3',x:null,y:null,pads:[]}]};assert.equal(w.mapModel(r).groups.length,0);
});
test('map click selects a real pad and wheel zoom preserves the anchored pad',()=>{
  const {w,el,controls}=browser(),r=makeReport();
  const canvas={parentElement:{},getContext:()=>({setTransform(){}}),setPointerCapture(){},
    getBoundingClientRect:()=>({width:450,height:252,left:0,top:0})};
  controls.set('board',canvas);
  w.mountMap(r);
  // Board x=[0,80], y=[0,40], initial scale=5; U2.2 (80,20) is at (425,126).
  const pointer={clientX:425,clientY:126,button:0,pointerId:1};
  canvas.onpointermove(pointer);assert.match(el('maptip').textContent,/U2\.2 · PULSE/);
  canvas.onwheel({...pointer,deltaY:-1,preventDefault(){}});
  canvas.onpointerdown(pointer);canvas.onpointerup(pointer);
  assert.equal(w.state.selected,'U2');assert.equal(w.state.selectedPin,'2');
  assert.match(el('mapDetail').innerHTML,/U2 接错网络/);
});

test('directory import keeps original bytes and rejects colliding board inputs',async()=>{
  const {w,calls}=browser();w.state.staged={mode:'project',files:new Map()};
  const mark=(name,path,bytes)=>({path,file:{name,arrayBuffer:async()=>Uint8Array.from(bytes).buffer}});
  w.stageFiles([mark('netlist.json','A/netlist.json',[123,125]),mark('parts.tsv','A/parts.tsv',[255,254,65,0]),mark('routes.csv','A/routes.csv',[49]),mark('previous.json','A/previous.json',[123,125]),mark('map.hpp','A/map.hpp',[65]),mark('cube-mismatch.json','firmware/cube-mismatch.json',[239,187,191,123,125]),mark('notes.json','A/notes.json',[1])]);
  assert.ok(w.candidateReady(w.state.staged.files));
  assert.throws(()=>w.stageFiles([mark('netlist.json','B/netlist.json',[123])]),/多个/);
  assert.throws(()=>w.stageFiles([mark('pcb_layout.json','B/pcb_layout.json',[123])]),/单块板/);
  await w.submitImport();
  assert.deepEqual(calls[0].body.files,{'netlist.json':'e30=','bom.csv':'//5BAA==','routes.csv':'MQ==','previous.json':'e30=','map.hpp':'QQ==','firmware.json':'77u/e30='});
});
test('task state stays within the active project and assembly/check scope',async()=>{
  const {w,events,el}=browser();w.bind();const a=makeReport('A'),b=makeReport('B');
  w.register(a);await events.change({target:{id:'',dataset:{task:'0'},checked:true}});
  const key=w.taskKey(a,'u2');assert.equal(w.readReview('A').tasks[key].done,true);
  w.register(b);assert.equal(w.readReview('B').tasks[key],undefined);
  w.selectProject('A');assert.match(el('main').innerHTML,/A/);
  assert.notEqual(w.taskKey({...a,variant:'DNP'},'u2'),key);
  assert.notEqual(w.taskKey({...a,reviewScope:'changed'},'u2'),key);
});

test('narrow canvas keeps the measured LCD1 label and its stroke inside edges',()=>{
  const {w}=browser(),written=[];
  const ctx={measureText:()=>({width:32}),strokeText:(...v)=>written.push(v),fillText:(...v)=>written.push(v)};
  w.boardLabel(ctx,'LCD1',297,1,300,200);
  assert.deepEqual(written[0],written[1]);
  const [,x,y]=written[1];assert.ok(x+32+1.5<=300);assert.ok(y>=13);
  w.boardLabel(ctx,'LCD1',0,205,300,200);
  assert.ok(written[3][1]>=4);assert.ok(written[3][2]<=196);
});
test('offline signoff preserves variant, AI advice, review statuses and percentage evidence',async()=>{
  const r=makeReport();r.variant='手装';r.aiSummary='逐一核对 <U2>。';
  r.tasks=[{id:'α',status:'unverified',title:'一'},{id:'β',status:'resolved',title:'二'}];
  r.diff={changes:[],renameSync:[{before:'RX',after:'RX2',total:4,matched:3,unsynced:[{target:'U1.2'}]},
    {before:'A',after:'B',total:0,matched:0,unsynced:[]},{before:'C',after:'D',total:2,matched:null,unsynced:[]}]};
  const {w,calls}=browser(r);await w.boot();
  const signature=w.signoffView(r);
  assert.match(signature,/装配变体/);assert.match(signature,/手装/);assert.match(signature,/AI 整改建议/);
  assert.match(signature,/&lt;U2&gt;/);assert.doesNotMatch(signature,/allowAi/);
  for(const view of [w.historyView(),w.tasksView(r)]){assert.match(view,/范围改变，待复验/);assert.match(view,/未再检出，待确认/);}
  const diff=w.diffView(r);assert.match(diff,/75%（3 \/ 4）/);assert.match(diff,/无上板端点/);assert.match(diff,/无新版 PCB/);
  assert.equal(calls.length,0);
});
