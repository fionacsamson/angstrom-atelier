import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const code = ts.transpile(readFileSync(new URL('../lib/molecular.ts', import.meta.url), 'utf8'), { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 });
const { canInterpolate, mergeFrames, structureFromPdb } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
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
