const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = readFileSync(path.join(__dirname, '../../backend/assets/local_captions/app.js'), 'utf8').replace('start().catch(fail);', '');
function ui(pathname = '/') {
  const elements = new Map();
  class Element {
    constructor(tag) { this.tag = tag; this.children = []; this.textContent = ''; this.hidden = false; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
  }
  const context = vm.createContext({URLSearchParams, localStorage:{getItem:()=>null}, window:{location:{pathname,search:''}}, document:{createElement:t=>new Element(t), getElementById(id){if (!elements.has(id)) elements.set(id,new Element(id));return elements.get(id);}}});
  vm.runInContext(source, context);
  return {run:s=>vm.runInContext(s,context),elements};
}
const record = {
  primary_pick: {chapter_id:'B',basis:'whole_transcript_hook_v1',camera:'source_frame',compared:2,eligible_hooks:1},
  comparison:'rubric_only', analysis_version:'editorial_v2', recommended:'B', director_ready:['B'],
  reading:{coverage:{complete:true}}, previewable:['B','A'], chapters:[
    {id:'A',title:'Other synthetic topic',start:5,end:11,mode:'source_order',scenes:[],selection:{reason:'Only one example.'}},
    {id:'B',title:'Synthetic first choice',start:16,end:25,mode:'hook_first',scenes:[],selection:{reason:'Claim backed by two examples.'},second_pass:{passed:true}}
  ]
};
function put(view,report) {
  view.run('current={id:"project", jobs:[]}; const report='+JSON.stringify(report)+'; oneClickResult={choices:reportChoices(report),jobId:"job",report};drawCandidateChoices()');
}
test('one card link per clip; primary is explicit; links open the full preview',()=>{
  const v=ui(); put(v,record); const list=v.elements.get('candidateList').children;
  assert.equal(list[0].className,'primary-choice');
  assert.equal(list[0].children.length,1);
  assert.equal(list[0].children[0].href,'/projects/project/clips/job/B?play=1');
  assert.notEqual(list[1].className,'primary-choice');
});
test('no guessing a winner from position, empty or older reports',()=>{
  for(const primary_pick of [null,undefined,{...record.primary_pick,chapter_id:'MISSING'}]){
    const v=ui(); put(v,{...record,primary_pick});
    assert.ok(v.elements.get('candidateList').children.every(el=>el.className!=='primary-choice'));
  }
});
test('autoplay only follows the initiating job or its exact ASR handoff, once',()=>{
  const v=ui(); v.run('current={id:"project",jobs:[{id:"asr",one_click_next:"job"}]};');
  const pick=JSON.stringify(record.primary_pick);
  v.run('requestedPick={project:"project",job:"asr"};');
  assert.equal(v.run('nextPickHref("foreign",'+pick+')'),null);
  assert.equal(v.run('nextPickHref("job",null)'),null);
  assert.equal(v.run('nextPickHref("job",'+pick+')'),'/projects/project/clips/job/B?play=1');
  assert.equal(v.run('nextPickHref("job",'+pick+')'),null);
});
test('primary details give the concrete rationale; compare another candidate without inventing a difference',()=>{
  const v=ui(); put(v,record);
  v.run(`const cs=reportChoices(report);
    current={id:'project',name:'synthetic',jobs:[],cues:[]};
    detailChoice={choice:cs[0],rank:0,legacy:false,primary:true,other:cs[1]};
    cs[0].selection.evidence={claim:{start:4,end:5,quote:'An actual synthetic quote.'}};
    activePreview={draft:{scenes:[]},track:{source:[],duration:9},relisten:[]};
    drawDetail();`);
  const summary=v.elements.get('primaryBrief');
  assert.equal(summary.hidden,false);
  assert.equal(summary.children[1].textContent,'Claim backed by two examples.');
  assert.ok(summary.children.some(n=>n.textContent==='final_comparison_topic_order'));
  assert.ok(summary.children.some(n=>n.children.some(child=>child.textContent==='An actual synthetic quote.')));
  assert.ok(summary.children.at(-1).children.at(-1).textContent.includes('Other synthetic topic'));
  v.run("detailChoice.pick={final_comparison:'model'}; drawDetail()");
  assert.ok(summary.children.some(n=>n.textContent==='final_comparison_edits'));
  assert.ok(!summary.children.some(n=>n.textContent==='final_comparison_topic_order'));
  v.run('detailChoice.primary=false; drawDetail()');
  assert.equal(summary.hidden,true);
  assert.equal(summary.children.length,0);
});

test('hidden preview pauses and visibility restoration never resumes it',()=>{
  const v=ui();
  v.run("activePreview={};let paused=0; $('video').pause=()=>paused++; document.hidden=true; pauseHiddenPreview();");
  assert.equal(v.run('paused'),1);
  v.run('document.hidden=false; pauseHiddenPreview();'); assert.equal(v.run('paused'),1);
  v.run('pauseHiddenPreview(true)'); assert.equal(v.run('paused'),2);
});

test('a seek never paints the target caption over the still-displayed preceding frame',()=>{
  const v=ui('/projects/test');
  v.run(`current={};sceneIndex=1; const s={start:8,end:10,tempo:2};
    activePreview={draft:{scenes:[{start:16,end:18},s],subtitles:true},timing:[0,2,3],
      track:{source:[{scene:1,start:8,end:10,text:'OLD SOURCE TEXT'}],output:[
      {scene:0,start:0,end:2,text:'previous'},
      {scene:1,start:2,end:2.5,text:'aligned beginning'},
      {scene:1,start:2.5,end:3,text:'aligned ending'}]}};
    const v=$('video');v.readyState=4;v.currentTime=8.1;v.seeking=true;
    v.requestVideoFrameCallback=cb=>{v.cb=cb;return 1;};v.cancelVideoFrameCallback=()=>{};
    $('caption').textContent='previous'; updateCaption();`);
  assert.equal(v.elements.get('caption').textContent,'');
  v.run("seekSourceFrame(8.1);v.seeking=false;updateCaption()");
  assert.equal(v.elements.get('caption').textContent,'');
  v.run("v.cb(0,{mediaTime:8.1});");
  assert.equal(v.elements.get('caption').textContent,'aligned beginning');
  // The audio/seek clock has already moved but the display is still on the same frame.
  v.run("v.currentTime=9.1;updateCaption();");
  assert.equal(v.elements.get('caption').textContent,'aligned beginning');
  v.run("v.cb(0,{mediaTime:9.1});");
  assert.equal(v.elements.get('caption').textContent,'aligned ending');
  v.run("let stale=v.cb;seekSourceFrame(8.1);stale(0,{mediaTime:9.1});");
  assert.equal(v.elements.get('caption').textContent,'');
});

test('only a reviewed timing token accompanies the exact approved draft, never the manual plan',()=>{
  const v=ui();
  v.run("api=(path,body)=>body; const draft={aspect:'original',subtitle_style:'clean',subtitles:true,scenes:[]}");
  assert.equal(v.run("persistDraft('p',1,draft,'synthetic-token').timing_review"),'synthetic-token');
  assert.equal(v.run("Object.hasOwn(persistDraft('p',1,draft), 'timing_review')"),false);
});

test('optional speaker shortcut uses the finished cut clock and never points to a group crop', () => {
  const v = ui('/projects/test');
  v.run(`activePreview={timing:[0,5.0,10.0],draft:{scenes:[
    {start:80,end:85,framing_windows:[{kind:'group',start:.5,end:3,punch:1.3}]},
    {start:50,end:56,tempo:1.2,framing_windows:[{kind:'speaker',start:2.4,end:4.8,punch:1.8}]}]}}`);
  assert.equal(v.run('speakerMoment(activePreview)'),7);
  v.run("activePreview.draft.scenes[1].framing_windows[0].kind='group'");
  assert.equal(v.run('speakerMoment(activePreview)'),null);
  assert.equal(v.run('speakerMoment(null)'),null);
});

test('low-resolution composition is scoped to the same speaker window and cannot trigger export', async()=>{
  const v=ui('/projects/test');
  v.run(`const demo={scene_id:'x',start:2.5,end:3.5,punch:3.2,focus_x:.25,focus_y:.5,crop_width:300,crop_height:168,body_share:.29};
    activePreview={composition:demo,timing:[0,6,12],draft:{scenes:[{id:'a'},{id:'x',tempo:1.1}]}};
    current={id:'test',jobs:[]};
    $('approval').showModal=()=>{throw Error('must not open');};`);
  assert.equal(v.run("proofAt(demo,{id:'x'},2.5,{kind:'speaker'}).punch"),3.2);
  for (const [id,at,kind] of [['x',3.5,'speaker'],['x',2.5,'group'],['y',2.5,'speaker']])
    assert.equal(v.run(`proofAt(demo,{id:'${id}'},${at},{kind:'${kind}'})`),null);
  assert.equal(v.run('speakerMoment(activePreview)'),6+2.5/1.1);
  v.run('updatePreviewControls()');
  assert.equal(v.elements.get('exportCandidate').hidden,true);
  assert.match(v.elements.get('compositionNotice').textContent,/300×168 px/);
  await v.run('prepareExport(true)'); await v.run('prepareExport(false)');
  assert.equal(v.run('approvalTarget'),null);
});

test('actual picture scales only on the evidenced frames; the subtitle and viewport do not scale',()=>{
  const v=ui('/projects/test');
  v.run(`current={}; sceneIndex=0; sourceMode=false; rendered=false; const proof={scene_id:'cut',start:2,end:3,punch:3.2,focus_x:.17,focus_y:.39,crop_width:300,crop_height:168,body_share:.28};
    const scene={id:'cut',start:10,end:20,punch:1.2,focus_x:.5,focus_y:.5,framing_windows:[{kind:'speaker',start:2,end:3,punch:1.65,focus_x:.16,focus_y:.42}]};
    activePreview={composition:proof,camera_review:true,draft:{scenes:[scene]},timing:[0,10]};
    const pic=$('picture'), vid=$('video'), stage=$('stage'), sub=$('caption');
    pic.style={}; pic.dataset={}; sub.style={}; stage.style={}; stage.clientWidth=960;stage.clientHeight=540;
    vid.style={};vid.videoWidth=960;vid.videoHeight=540;vid.currentTime=12.5;
    presentedTime=11.99; updateFraming(vid,scene,true,true);`);
  assert.equal(v.run('vid.style.transform'),'scale(1.2)');
  v.run('presentedTime=12.04; updateFraming(vid,scene,true,true)');
  assert.equal(v.run('vid.style.transform'),'scale(3.2)'); assert.equal(v.run('vid.style.transformOrigin'),'17% 39%');
  assert.equal(v.run('sub.style.transform || stage.style.transform'),undefined);
  v.run('presentedTime=13.01; updateFraming(vid,scene,true,true)');
  assert.equal(v.run('vid.style.transform'),'scale(1.2)');
});

test('a full verified sentence holds the same crop until the last frame, not the end of a one-second block',()=>{
  const v=ui('/projects/test');
  v.run(`const sc={id:'synthetic',start:30,end:45,tempo:1.1}, p={scene_id:'synthetic',start:2.12,end:7.08,punch:2.3,focus_x:.23,focus_y:.36,whole_sentence:true};
    const av={draft:{scenes:[sc]},timing:[0,15/1.1],composition:p};`);
  for (let i=0;i<124;i++) assert.equal(v.run(`proofAt(p,sc,2.12+${i}/25,{kind:'group'})===p`),true);
  for (const at of [2.08,7.08,8]) assert.equal(v.run(`proofAt(p,sc,${at},{kind:'speaker'})`),null);
  assert.equal(v.run("proofAt({...p,whole_sentence:false},sc,4,{kind:'group'})"),null);
  assert.equal(v.run("proofAt(p,{id:'another'},4,{kind:'group'})"),null);
  assert.equal(v.run('speakerMoment(av)'),2.12/1.1);
});

test('a current one-click recommendation accepts either reviewed opening, never a mismatched record',()=>{
  for (const mode of ['source_order','hook_first']) {
    const r = structuredClone(record);
    r.editing_request = {version:1,text:'For a new listener.'};
    r.primary_pick.basis = 'whole_transcript_editor_v2';
    r.chapters[1].mode=mode;
    r.chapters[1].opening_review={method:'compared',selected:mode,reason:'The question leads into the example.'};
    const v=ui();put(v,r);
    assert.equal(v.run('primaryPick(report)?.chapter_id'),'B');
    assert.equal(v.run('report.chapters[1].opening_review.selected="unknown"; primaryPick(report)'),null);
    assert.equal(v.run('report.chapters[1].opening_review.selected=report.chapters[1].mode;report.editing_request.version=2;primaryPick(report)'),null);
  }
});

test('an explicitly invalid editing request can never downgrade to the old hook-only contract',()=>{
  const v=ui();
  put(v,{...record,editing_request:null});
  assert.equal(v.run('primaryPick(report)'),null);
});

test('one-click sends exactly the entered brief and does not change the draft during status refresh',async()=>{
  const v=ui();
  v.run(`current={id:'synthetic',jobs:[]}; $('oneClickBrief').value='   For a new listener.   ';
    let calls=[]; api=async(path,body)=>{calls.push({path,body}); return path.endsWith('/one-click') ? {job:{id:'this-job'}} : current;};
    updateJobs=()=>{}; clearPreview=()=>{};drawCandidateChoices=()=>{};`);
  await v.run('startOneClick()');
  assert.equal(v.run('JSON.stringify(calls[0])'),JSON.stringify({path:'/api/projects/synthetic/one-click',body:{brief:'For a new listener.'}}));
  assert.equal(v.run('requestedPick.job'),'this-job');
  assert.equal(v.run("$('oneClickBrief').value"),'   For a new listener.   ');
});

test('detail distinguishes a real comparison from a natural-opening fallback',()=>{
  const v=ui(); put(v,record);
  v.run(`const cs=reportChoices(report);
    current={id:'project',name:'synthetic',jobs:[],cues:[]};
    cs[0].mode='source_order';
    cs[0].opening_review={method:'compared',selected:'source_order',reason:'Opening asks the question answered by the example.'};
    detailChoice={choice:cs[0],rank:0,legacy:false,primary:true,pick:{basis:'whole_transcript_editor_v2',final_comparison:'model'},
      editingRequest:{version:1,text:'For a new listener.'},finalReason:'Independent advice and an actionable test.'};
    activePreview={draft:{scenes:[]},track:{source:[],duration:9},relisten:[]};
    drawDetail();`);
  const lines=()=>v.elements.get('primaryBrief').children.map(n=>n.textContent);
  assert.ok(lines().some(x=>x.includes('Opening asks the question')));
  assert.ok(lines().some(x=>x.includes('Independent advice')));
  assert.ok(lines().some(x=>x.includes('For a new listener.')));
  v.run("detailChoice.choice.opening_review={method:'no_safe_move',selected:'source_order'};detailChoice.pick.final_comparison='only_eligible';drawDetail()");
  assert.ok(lines().some(x=>x.includes('opening_no_safe_move')));
  assert.ok(!lines().some(x=>x.includes('Independent advice') || x.includes('Opening asks the question')));
});

test('preserve reviewed word and timing receipts for the exact candidate including a crop-only update',async()=>{
  const v=ui('/projects/test');
  v.run(`current={id:'test',revision:4}; const synthetic={timing_review:'timed',term_review:'words',
    draft:{scenes:[{id:'S',start:0,end:2,punch:1.6}],aspect:'original'},track:{source:[]}};
    activePreview=synthetic; approvalTarget={pid:'test',revision:4,preview:synthetic};
    frameDirty=true; const calls=[]; api=async(p,b)=>{calls.push([p,b]);return p.endsWith('/plan')?{plan_hash:'yes',revision:5}:{}};
    resetDraftFields=()=>{};updateTrack=()=>{};$('approval').close=()=>{};`);
  await v.run('approveExport()');
  assert.equal(v.run('calls[0][1].term_review'),'words');
  assert.equal(v.run('calls[0][1].timing_review'),'timed');
  assert.equal(v.run('calls[1][1].plan_hash'),'yes');
});

function auditedReport() {
  const report = structuredClone(record), src = 'a'.repeat(64), sub = 'b'.repeat(64);
  const edit = 'c'.repeat(64), req = 'd'.repeat(64);
  report.editing_request = {version:1,text:'Give a new viewer a self-contained explanation.'};
  report.job_id = 'job'; report.hearing_policy = 'opening_claim_v1';
  report.primary_pick.basis='whole_transcript_heard_v3';
  Object.assign(report.primary_pick,{final_comparison:'only_eligible',eligible_edits:1});
  report.hearing_summary={attempted:2,audio_passed:1,qualified:1};
  const c=report.chapters[1];
  c.opening_review={method:'compared',selected:c.mode,reason:'Question connects to example.',request_hash:req};
  c.second_pass.edit_hash=edit;
  c.preselection_review={version:1,source:src,subtitle:sub,edit_hash:edit,request_hash:req,
    passed:true,context_passed:true,reason:'The opening and answer use the same definition.',
    audio:{passed:true,anchors:{opening:{passed:true,start:16,end:18},claim:{passed:true,start:19,end:21}}}};
  return report;
}
function audited(view,report) {
  put(view,report);
  view.run(`current.source_sha256='a'.repeat(64);current.subtitle_sha256='b'.repeat(64);
    current.jobs=[{id:'job',kind:'analyze',one_click:true,status:'completed',
      hearing_policy:'opening_claim_v1',subtitle_sha256:current.subtitle_sha256}];drawCandidateChoices();`);
}
test('heard recommendation is current and has separate opening, claim and context proof',()=>{
  const r=auditedReport(),v=ui();audited(v,r);
  assert.equal(v.run('primaryPick(report)?.chapter_id'),'B');
  const c='report.chapters[1]';
  for(const change of [`${c}.preselection_review.audio.anchors.opening.passed=false`,
    `${c}.preselection_review.audio.anchors.claim.passed=false`,`${c}.preselection_review.context_passed=false`,
    `${c}.second_pass.edit_hash='e'.repeat(64)`,`current.subtitle_sha256='f'.repeat(64)`,
    `${c}.opening_review.request_hash='e'.repeat(64)`,`report.hearing_policy='future'`,
    `report.primary_pick.final_comparison='source_rank'`,`report.primary_pick.eligible_edits=2`,
    `delete report.hearing_policy;report.primary_pick.basis='whole_transcript_editor_v2'`]){
    const t=ui();audited(t,r);assert.equal(t.run(change+';primaryPick(report)'),null,change);
  }
});
test('heard primary displays its actual context reason and lets the viewer replay both source checks',()=>{
  const r=auditedReport(),v=ui();audited(v,r);
  v.run(`const choice=report.chapters[1];current.cues=[];current.name='synthetic';
    detailChoice={choice,rank:0,primary:true,pick:primaryPick(report),editingRequest:report.editing_request};
    activePreview={draft:{scenes:[]},track:{source:[],duration:9},relisten:[]};drawDetail()`);
  const lines=v.elements.get('primaryBrief').children;
  assert.ok(lines.some(n=>n.textContent.includes('same definition')));
  assert.ok(lines.some(n=>n.href?.endsWith('/editor?t=16')));
  assert.ok(lines.some(n=>n.href?.endsWith('/editor?t=19')));
});
test('no audited winner is explained, not presented as ready, even when no candidate can be previewed',()=>{
  for(const [qualified,key] of [[0,'hearing_no_pick'],[1,'hearing_unresolved_rank']]){
    const r=auditedReport();r.primary_pick=null;r.previewable=[];
    r.hearing_summary.qualified=qualified;
    const v=ui();audited(v,r);
    v.run('oneClickResult.jobId="job";updateOneClick(null)');
    assert.equal(v.elements.get('oneClickStatus').textContent,key);
  }
});
