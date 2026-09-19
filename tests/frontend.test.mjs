import test from 'node:test';
import assert from 'node:assert/strict';
import { gunzipSync } from 'node:zlib';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const code = ts.transpile(readFileSync(new URL('../lib/molecular.ts', import.meta.url), 'utf8'), { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 });
const { canInterpolate, exactSiteSelection, installStreamTopology, latestAnalysisFrame, mergeFrames, structureFromPdb } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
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

const surfaceCode = ts.transpile(readFileSync(new URL('../lib/surface-field.ts', import.meta.url), 'utf8'), { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 });
const { fillSurfaceField, toAngstroms, surfaceMatches, surfaceShading, boundedSurface, SURFACE_RESOLUTION, SURFACE_MAX_TRIANGLES } = await import(`data:text/javascript;base64,${Buffer.from(surfaceCode).toString('base64')}`);
const { MarchingCubes } = await import('three/addons/objects/MarchingCubes.js');
const { MeshBasicMaterial } = await import('three');
function singleAtomSurface(offset=[0,0,0]) {
 const cubes=new MarchingCubes(40,new MeshBasicMaterial(),false,false,20000); cubes.isolation=1;
 const grid=fillSurfaceField(new Float32Array(offset),new Float32Array([1.7]),cubes.field,40);
 cubes.normal_cache.fill(0); cubes.update();
 const positions=cubes.positionArray.slice(0,cubes.count*3),normals=cubes.normalArray.slice(0,cubes.count*3);
 toAngstroms(positions,grid.origin,grid.side);cubes.geometry.dispose();cubes.material.dispose();
 return {...grid,positions,normals};
}
test('molecular surface has Å-scale radius, finite vertices and outward normals',()=>{
 const mesh=singleAtomSurface();assert.ok(mesh.positions.length>0);
 for(let i=0;i<mesh.positions.length;i+=3){
  const p=mesh.positions.slice(i,i+3),n=mesh.normals.slice(i,i+3);
  assert.ok([...p,...n].every(Number.isFinite));
  assert.ok(Math.abs(Math.hypot(...p)-1.7)<mesh.spacing);
  assert.ok(p.reduce((sum,v,k)=>sum+v*n[k],0)>0);
 }
});
test('surface translation preserves physical coordinates and empty boundaries',()=>{
 const base=singleAtomSurface(),shift=[13,-7,4],moved=singleAtomSurface(shift);
 assert.equal(base.positions.length,moved.positions.length);
 base.positions.forEach((v,i)=>assert.ok(Math.abs(moved.positions[i]-v-shift[i%3])<1e-5));
 const field=new Float32Array(40**3);fillSurfaceField(new Float32Array([0,0,0]),new Float32Array([1.7]),field,40);
 for(let i=0;i<40;i++)for(let j=0;j<40;j++){
  assert.equal(field[i*40+j],0);assert.equal(field[39*1600+i*40+j],0);
 }
 assert.throws(()=>fillSurfaceField(new Float32Array(),new Float32Array(),field,40));
 assert.throws(()=>fillSurfaceField(new Float32Array([NaN,0,0]),new Float32Array([1.7]),field,40));
});
test('surface results reject stale topology, segments, reverse seeks and inexact inspection',()=>{
 const stamp={topology:'abc',run:'run',segment:'one',seq:20,timePs:10};
 assert.ok(surfaceMatches(stamp,{...stamp,seq:21,timePs:10.5},true));
 assert.equal(surfaceMatches(stamp,{...stamp,seq:21,timePs:10.5},false),false);
 assert.equal(surfaceMatches(stamp,{...stamp,seq:19,timePs:9.5},true),false);
 for(const key of ['topology','run','segment'])assert.equal(surfaceMatches(stamp,{...stamp,[key]:'other'},true),false);
 assert.ok(surfaceMatches(stamp,stamp,false));
 assert.equal(surfaceMatches({...stamp,timePs:10.0003,interpolated:true},stamp,false),false);
 assert.equal(surfaceMatches(undefined,stamp,true),false);
});

test('all pilot surfaces fit bounded meshes with finite display shading',()=>{
 for(const id of ['1UBQ','1M47','3DMV']) {
  const data=structureFromPdb(readFileSync(new URL(`../public/data/${id}.pdb`,import.meta.url),'utf8'),id);
  const heavy=data.atoms.flatMap((a,i)=>a.element==='H'?[]:[i]);
  const xyz=new Float32Array(heavy.flatMap(i=>data.frames[0].xyz[i]));
  const radii=new Float32Array(heavy.map(i=>({C:1.7,N:1.55,O:1.52,S:1.8}[data.atoms[i].element]||1.7)));
  const cubes=new MarchingCubes(SURFACE_RESOLUTION,new MeshBasicMaterial(),false,false,SURFACE_MAX_TRIANGLES);cubes.isolation=1;
  const grid=fillSurfaceField(xyz,radii,cubes.field);cubes.update();
  assert.ok(cubes.count>0&&cubes.count<=SURFACE_MAX_TRIANGLES*3,`${id} fits the vertex budget`);
  const colors=surfaceShading(cubes.positionArray.slice(0,cubes.count*3),cubes.normalArray.slice(0,cubes.count*3),cubes.field,grid.spacing);
  assert.ok(colors.every(v=>Number.isFinite(v)&&v>=.19&&v<=1));
  cubes.geometry.dispose();cubes.material.dispose();
 }
});

test('late stream topology replaces the queued placeholder and retains only compatible coordinates',()=>{
 const placeholder={runId:'run',atoms:[],frames:[frame(0)],metadata:{},bonds:[],caIndices:[],secondary:[]};
 const topology={runId:'run',atoms:[{name:'CA'}],bonds:[],caIndices:[0],secondary:['loop'],metadata:{topologyHash:'real'}};
 const installed=installStreamTopology(placeholder,topology);
 assert.equal(installed.atoms.length,1); assert.deepEqual(installed.caIndices,[0]); assert.equal(installed.frames.length,1);
 assert.equal(installStreamTopology(installed,{...topology,runId:'another'}).frames.length,0);
 assert.equal(installStreamTopology(installed,{...topology,metadata:{topologyHash:'changed'}}).frames.length,0);
 assert.equal(installStreamTopology({...placeholder,frames:[{...frame(0),xyz:[]}]},topology).frames.length,0);
});

const designCode = ts.transpile(readFileSync(new URL('../lib/design.ts', import.meta.url), 'utf8'), { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 });
const { overlayMatches, siteRelation, observationKey } = await import(`data:text/javascript;base64,${Buffer.from(designCode).toString('base64')}`);
test('predicted binder overlays require exact source frame, segment and topology', () => {
 const data = {runId:'run',metadata:{topologyHash:'topology'}};
 const overlay = {source:{runId:'run',segmentId:'one',frameSeq:20},topologyHash:'topology'};
 assert.equal(overlayMatches(overlay,data,frame(20),0),true);
 assert.equal(overlayMatches(overlay,data,frame(20),.01),false);
 assert.equal(overlayMatches(overlay,data,frame(21),0),false);
 assert.equal(overlayMatches(overlay,data,frame(20,'two'),0),false);
 assert.equal(overlayMatches(overlay,{...data,runId:'other'},frame(20),0),false);
 assert.equal(overlayMatches(overlay,{...data,metadata:{topologyHash:'other'}},frame(20),0),false);
 assert.equal(overlayMatches(null,data,frame(20),0),false);
});

test('candidate discovery distinguishes exact and related frames without mixing identities', () => {
 const source={runId:'run',segmentId:'one',frameSeq:20,pocketId:7,topologyHash:'semantic',topologySha256:'different-file-hash'};
 const site={runId:'run',segmentId:'one',frameSeq:20,pocketId:7,topologyHash:'semantic'};
 assert.equal(siteRelation(source,site),'exact');
 assert.equal(siteRelation(source,{...site,frameSeq:40}),'related');
 for (const [key,value] of [['runId','other'],['segmentId','other'],['pocketId',8],['topologyHash','other']]) assert.equal(siteRelation(source,{...site,[key]:value}),null);
 assert.equal(siteRelation(source,{...site,topologyHash:undefined}),null);
 assert.equal(siteRelation({...source,topologyHash:undefined},site),null);
 assert.notEqual(observationKey(site),observationKey({...site,pocketId:8}));
});
const cavityCode = ts.transpile(readFileSync(new URL('../lib/cavity-walls.ts', import.meta.url), 'utf8'), { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 });
const { cavityWallMask, wallContours, attachCavitySites, moveCavitySites } = await import('data:text/javascript;base64,' + Buffer.from(cavityCode).toString('base64'));
test('cavity wall mask respects measured radii, overlaps and negative coordinates', () => {
 const xyz=new Float32Array([-4,0,0, -1,0,0, 3,0,0, 10,0,0]);
 const sites=[{id:1,points:[[-4,0,0],[-1,0,0]],radii:[1,2]}];
 const original=JSON.stringify(sites);
 const result=cavityWallMask(xyz,sites,1);
 assert.equal(result.mask[0],1);assert.equal(result.mask[1],1);assert.equal(result.mask[2],0);assert.equal(result.mask[3],0);
 assert.deepEqual(result.mask,result.chosen);assert.equal(JSON.stringify(sites),original);
 assert.ok(cavityWallMask(new Float32Array([-1.5,0,0]),[{id:2,points:[[0,0,0]],radii:[2]}],null).mask[0]===1);
 assert.ok(cavityWallMask(xyz,[],null).mask.every(v=>v===0));
});
test('site contour follows triangle interior and has no internal overlap seam', () => {
 const xyz=new Float32Array([0,0,0, 2,0,0, 0,2,0]);
 const lines=wallContours(xyz,new Float32Array([1,0,0]));
 assert.equal(lines.length,6);assert.ok([...lines].every(Number.isFinite));
 assert.deepEqual([...lines],[1,0,0,0,1,0]);
 assert.equal(wallContours(xyz,new Float32Array([1,1,1])).length,0);
 assert.equal(wallContours(new Float32Array(),new Float32Array()).length,0);
});

test('dense measured MD frames retain a bounded surface through adaptive resolution', () => {
 for (const id of ['1UBQ','1M47','3DMV']) {
  const data=JSON.parse(gunzipSync(readFileSync(new URL('../references/library/'+id+'.json.gz',import.meta.url))));
  const atoms=data.topology.atoms, width=atoms.length*3, plane=width*data.frames.length;
  const packed=Buffer.from(data.coordinatesBase64,'base64'), bits=new Uint32Array(width), values=new Float32Array(bits.buffer);
  const heavy=atoms.flatMap((a,i)=>a.element==='H'?[]:[i]);
  const radii=new Float32Array(heavy.map(i=>({C:1.7,N:1.55,O:1.52,S:1.8}[atoms[i].element]||1.7)));
  for(let f=0;f<data.frames.length;f++){
   for(let i=0;i<width;i++){const at=f*width+i;bits[i]^=(packed[at]|packed[plane+at]<<8|packed[plane*2+at]<<16|packed[plane*3+at]<<24)>>>0;}
   if(f!==380 && f!==399)continue;
   const xyz=new Float32Array(heavy.flatMap(i=>[values[i*3],values[i*3+1],values[i*3+2]]));
   const cubes=new MarchingCubes(SURFACE_RESOLUTION,new MeshBasicMaterial(),false,false,SURFACE_MAX_TRIANGLES);
   const warn=console.warn;let grid;
   try {console.warn=()=>{};grid=boundedSurface(cubes,xyz,radii);} finally {console.warn=warn;}
   assert.ok(cubes.count>0&&cubes.count<=SURFACE_MAX_TRIANGLES*3,id+' frame '+f+' stays renderable');
   assert.ok(grid.resolution>=40 && grid.resolution<=SURFACE_RESOLUTION);
   const colors=surfaceShading(cubes.positionArray.slice(0,cubes.count*3),cubes.normalArray.slice(0,cubes.count*3),cubes.field,grid.spacing,grid.resolution);
   assert.ok(colors.every(Number.isFinite));
   cubes.geometry.dispose();cubes.material.dispose();
  }
 }
});


test('display cavity attachments follow local atoms without changing measured geometry', () => {
 const reference=[[0,0,0],[2,0,0],[0,2,0],[0,0,2],[50,50,50]];
 const atoms=reference.map((_,i)=>({element:'C',residue:i===4?'B:9:':'A:1:'}));
 const sites=[{id:7,points:[[1,1,1]],center:[1,1,1],radii:[2],residues:['A:1:']}];
 const original=JSON.stringify(sites);
 const attached=attachCavitySites(sites,reference,atoms);
 const vectors=reference.map(([x,y,z])=>({x,y,z}));
 assert.deepEqual(moveCavitySites(attached,reference,vectors),sites);
 const translated=vectors.map(({x,y,z},i)=>({x:x+(i===4?100:3),y:y-2,z:z+5}));
 const moved=moveCavitySites(attached,reference,translated);
 for(const point of [...moved[0].points,moved[0].center]) point.forEach((v,i)=>assert.ok(Math.abs(v-[4,-1,6][i])<1e-10));
 assert.equal(JSON.stringify(sites),original);
 assert.deepEqual(moved[0].radii,sites[0].radii);
 assert.deepEqual(moveCavitySites([],reference,translated),[]);
});

test('cavity tint falls off continuously on either side of a surface color boundary', () => {
 const sites=[{id:1,points:[[0,0,0]],radii:[2]}];
 const {mask}=cavityWallMask(new Float32Array([2,0,0, 2.9,0,0, 3.79,0,0, 3.8,0,0]),sites,null);
 assert.equal(mask[0],1);assert.ok(Math.abs(mask[1]-.5)<1e-6);
 assert.ok(mask[2]>0 && mask[2]<.01);assert.ok(mask[3]<1e-6);
});
