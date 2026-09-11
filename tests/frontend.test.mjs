import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const code = ts.transpile(readFileSync(new URL('../lib/molecular.ts', import.meta.url), 'utf8'), { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 });
const { canInterpolate, exactSiteSelection, latestAnalysisFrame, mergeFrames, structureFromPdb } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
const frame = (seq, segmentId='one', runId='run') => ({ seq, segmentId, runId, timePs:seq*.5, xyz:[[seq,1,2]], rmsd:0, pockets:[] });
test('interpolation refuses discontinuities, changed runs and changed topology shape',()=>{
 assert.equal(canInterpolate(frame(0),frame(1)),true);
 assert.equal(canInterpolate(frame(0),frame(1,'two')),false);
 assert.equal(canInterpolate(frame(0),frame(1,'one','other')),false);
 assert.equal(canInterpolate(frame(0),frame(2)),false);
 assert.equal(canInterpolate(frame(0),{...frame(1),xyz:[]}),false);
});
test('out-of-order and repeated frame batches remain unique and memory bounded',()=>{
 const updated={...frame(2),pockets:[{id:1}]};
 const values=mergeFrames([frame(1),frame(2),frame(3)],[frame(0),updated,frame(4)],3);
 assert.deepEqual(values.map(f=>f.seq),[2,3,4]); assert.equal(values[0].pockets[0].id,1);
});
test('deposited targets retain exact residue counts and no synthetic trajectory',()=>{
 for(const [pdbId,count] of [['1UBQ',76],['1M47',122],['3DMV',164]]) {
  const text=readFileSync(new URL(`../public/data/${pdbId}.pdb`,import.meta.url),'utf8');
  const result=structureFromPdb(text,pdbId);
  assert.equal(result.caIndices.length,count);assert.equal(result.frames.length,1);assert.equal(result.metadata.preview,true);
  assert.equal(result.frames[0].pockets.length,0);assert.ok(result.frames[0].xyz.flat().every(Number.isFinite));
  assert.equal(new Set(result.atoms.map(a=>`${a.residue}/${a.name}`)).size,result.atoms.length);
 }
});
test('pocket geometry holds between analyzed samples and successful empty samples clear it',()=>{
 const measured={...frame(0),analysisStatus:'complete',pockets:[{id:7,points:[[1,2,3]]}]};
 const between={...frame(19),analysisStatus:'not_sampled'};
 const empty={...frame(20),analysisStatus:'complete',pockets:[]};
 const failed={...frame(40),analysisStatus:'failed',pockets:[{id:99}]};
 const future={...frame(60),analysisStatus:'complete',pockets:[{id:8}]};
 const frames=[future,failed,empty,between,measured];
 assert.equal(latestAnalysisFrame(frames,between),measured);
 assert.equal(latestAnalysisFrame(frames,frame(21)),empty);
 assert.equal(latestAnalysisFrame(frames,frame(41)),empty);
 assert.deepEqual(latestAnalysisFrame(frames,frame(41)).pockets,[]);
});
test('held geometry never crosses runs or segments and never comes from future simulated time',()=>{
 const old={...frame(20),analysisStatus:'complete',pockets:[{id:1}]};
 const current=frame(21,'two');
 const otherRun={...frame(21,'two','another'),analysisStatus:'complete'};
 assert.equal(latestAnalysisFrame([old,otherRun],current),undefined);
 const currentMeasurement={...frame(21,'two'),analysisStatus:'complete',pockets:[{id:2}]};
 assert.equal(latestAnalysisFrame([old,currentMeasurement],current),currentMeasurement);
 assert.equal(latestAnalysisFrame([{...currentMeasurement,timePs:100}],current),undefined);
});
test('selecting held sites resolves exact inspection and export coordinates',()=>{
 const measured={...frame(20),analysisStatus:'complete',pockets:[{id:7,points:[[4,5,6]]}]};
 const displayed=frame(39);
 const held=latestAnalysisFrame([measured,displayed],displayed);
 const selected=exactSiteSelection(held,7);
 assert.equal(selected.frame,measured);
 assert.equal(selected.pocket,measured.pockets[0]);
 assert.equal(selected.frameSeq,20);
 assert.equal(selected.pocketId,7);
 assert.deepEqual(selected.frame.xyz,[[20,1,2]]);
 assert.notDeepEqual(selected.frame.xyz,displayed.xyz);
 assert.equal(exactSiteSelection(held,999),undefined);
 assert.equal(exactSiteSelection({...measured,analysisStatus:'failed'},7),undefined);
});
test('only explicitly marked fixtures may use heuristic measurement frames',()=>{
 const fixture={...frame(0,'fixture-segment','fixture-1UBQ-v2'),analysisStatus:'heuristic',pockets:[{id:1}]};
 assert.equal(latestAnalysisFrame([fixture],fixture),fixture);
 const fresh={...fixture,runId:'fresh-run'};
 assert.equal(latestAnalysisFrame([fresh],fresh),undefined);
});
