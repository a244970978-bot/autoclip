const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const assets=path.join(__dirname,'../../backend/assets/local_captions');
const read=n=>fs.readFileSync(path.join(assets,n),'utf8');
const core=()=>{const ctx={};vm.runInNewContext(read('workbench.js'),ctx);return ctx.BoardFlow};
const a='a'.repeat(32),b='b'.repeat(32);
test('only bound local cards and exact page routes can play; never trust an arbitrary link',()=>{
 const w=core();assert.equal(w.route('#clips/'+a).pid,a);assert.equal(w.route('#clips/x').view,'invalid');
 assert.equal(w.clipPath(a,b,'T03'),'/projects/'+a+'/clips/'+b+'/T03?board=1');
 for(const id of ['T1','<img>','/','T003'])assert.equal(w.clipPath(a,b,id),null);
 assert.equal(w.clipPath(a,'other','R02'),null);assert.equal(w.clock(3755),'1:02:35');
});
test('reopening the workbench starts at existing projects and results have a direct address',()=>{
 const w=core();
 assert.equal(w.route('').view,'queue');
 assert.equal(w.route('#library').view,'library');
 assert.equal(w.route('#import').view,'import');
 assert.equal(w.route('#queue').view,'queue');
});
test('stars always trace to the reported ten-point rubric; incomplete or contradictory evidence is not a score',()=>{
 const w=core();const scores={evidence:2,payoff:1,independence:2,relevance:2,novelty:2};
 assert.equal(w.stars({scores,stars:5}),5);assert.equal(w.stars({scores,stars:4}),null);
 assert.equal(w.stars({stars:5}),null);assert.equal(w.stars({scores:{...scores,novelty:4},stars:5}),null);
});
test('the file list is bounded, tested extensions only, retry identity differs between separate sources',()=>{
 const w=core();assert.equal(w.fileIssue({name:'source.MP4',size:123},0),null);
 assert.equal(w.fileIssue({name:'source.mp4',size:0},0),'badFile');assert.equal(w.fileIssue({name:'source.webm',size:42},0),'badFile');
 assert.equal(w.fileIssue({name:'source.mp4',size:9*1024**3},0),'badFile');assert.equal(w.fileIssue({name:'x.mp4',size:1},8),'cap');
});
test('all 13 supported dictionaries cover every new label without an English fallback copy',()=>{
 const ctx={};vm.runInNewContext(read('workbench-i18n.js'),ctx);const l=ctx.BoardText;
 assert.equal(Object.keys(l).length,13);for(const code of Object.keys(l))assert.deepEqual(Object.keys(l[code]).sort(),Object.keys(l.zh).sort());
 for(const code of Object.keys(l))if(code!=='en')assert.notEqual(l[code].import,l.en.import);
 assert.deepEqual(Object.keys(ctx.BoardLanguages).sort(),Object.keys(l).sort());
 for(const dict of Object.values(l))assert.ok(dict.fileDetails);
});
test('Codex handoff is a bounded adjustment for a single base candidate, never arbitrary text or a filesystem path',()=>{
 const ctx={};vm.runInNewContext(read('workbench-detail.js'),ctx);const f=ctx.BoardAgentCommand;
 assert.equal(f(a,b,'T02',4,'wide'),'python3 scripts/qilun_local_agent.py adjust '+a+' '+b+' T02 4 wide');
 for(const args of [[a,b,'T02',2,'whoami'],[a+';',b,'T02',5,'wide'],[a,b,'S01',4,'speaker'],[a,b,'R01',0,'shorter'],[a,b,'R01',1e8,'slower']])assert.equal(f(...args),null);
});
