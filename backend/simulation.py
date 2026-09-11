"""Bounded OpenMM trajectories and exploratory geometric cavity tracking.

The grid detector is a prototype heuristic, not fpocket or a druggability model.
Coordinates and cavity measurements are always taken from actual MD frames.
"""
from pathlib import Path
import io, json, time, argparse, hashlib
import numpy as np
from scipy.spatial import cKDTree
from scipy.ndimage import label
from openmm import app, unit, Platform, LangevinMiddleIntegrator, version
from pdbfixer import PDBFixer

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {'1M47': 'Interleukin-2', '1UBQ': 'Ubiquitin', '1AKI': 'Lysozyme'}

def align(xyz, ca, reference):
    center = xyz[ca].mean(axis=0)
    a = xyz[ca] - center
    u, _, vt = np.linalg.svd(a.T @ reference)
    d = np.eye(3); d[2, 2] = np.linalg.det(u @ vt)
    return (xyz - center) @ (u @ d @ vt)

def cavities(xyz, atoms, previous, next_id):
    # Uniform 2 Å grid; empty probe centers enclosed in >=6 of 8 octants.
    heavy = np.array([i for i,a in enumerate(atoms) if a['element'] != 'H'])
    points = xyz[heavy]
    lo = np.floor(points.min(axis=0) / 2) * 2 - 2
    hi = np.ceil(points.max(axis=0) / 2) * 2 + 2
    axes = [np.arange(lo[i], hi[i]+.1, 2) for i in range(3)]
    shape = tuple(len(a) for a in axes)
    grid = np.stack(np.meshgrid(*axes, indexing='ij'), axis=-1).reshape(-1, 3)
    tree = cKDTree(points)
    dist,_ = tree.query(grid)
    valid = np.flatnonzero((dist >= 3.0) & (dist <= 5.0))
    mask = np.zeros(len(grid), dtype=bool)
    for i in valid:
        local = points[tree.query_ball_point(grid[i], 8)] - grid[i]
        octants = (local[:,0]>0).astype(int)*4+(local[:,1]>0).astype(int)*2+(local[:,2]>0).astype(int)
        if len(np.unique(octants)) >= 6: mask[i] = True
    labels, n = label(mask.reshape(shape))
    groups=[]
    flat=labels.ravel()
    for j in range(1,n+1):
        cells=grid[flat==j]
        if len(cells)<4: continue
        center=cells.mean(axis=0)
        neighbors=tree.query_ball_point(center, 9)
        residues=sorted(set(atoms[int(heavy[k])]['residue'] for k in neighbors))
        groups.append({'center':center.round(3).tolist(), 'volume':int(len(cells)*8), 'residues':residues,
                       'points':cells[::max(1,len(cells)//45)][:60].round(2).tolist()})
    groups=sorted(groups,key=lambda p:p['volume'],reverse=True)[:6]
    used=set()
    for p in groups:
        matches=[]
        for old in previous:
            if old['id'] in used: continue
            d=np.linalg.norm(np.array(old['center'])-p['center'])
            a,b=set(old['residues']),set(p['residues'])
            jac=len(a&b)/max(1,len(a|b))
            if d<7 and jac>.2: matches.append((jac-d/20,old['id']))
        if matches: p['id']=max(matches)[1]
        else: p['id']=next_id; next_id+=1
        used.add(p['id'])
    return groups,next_id

def run(pdb_id='1M47', platform_name='CPU', duration_ps=20, seed=42, emit=None, solvent='implicit', stopped=None):
    if pdb_id not in TARGETS: raise ValueError('Choose a vetted benchmark target')
    if not 1 <= duration_ps <= 1000: raise ValueError('Duration must be 1–1000 ps')
    started=time.perf_counter()
    path=ROOT/'public'/'data'/f'{pdb_id}.pdb'
    text=path.read_text()
    fixer=PDBFixer(pdbfile=io.StringIO(text))
    fixer.removeChains([i for i,c in enumerate(fixer.topology.chains()) if c.id!='A'])
    fixer.removeHeterogens(False)
    fixer.findMissingResidues()
    lengths=[len(list(c.residues())) for c in fixer.topology.chains()]
    # Disordered terminal residues are omitted; internal gaps are modeled.
    fixer.missingResidues={k:v for k,v in fixer.missingResidues.items() if k[1] not in (0,lengths[k[0]])}
    modeled=[{'chainIndex':k[0],'insertionIndex':k[1],'residues':v} for k,v in fixer.missingResidues.items()]
    fixer.findNonstandardResidues(); fixer.replaceNonstandardResidues()
    fixer.findMissingAtoms(); fixer.addMissingAtoms(seed=seed)
    fixer.addMissingHydrogens(7.4)
    ff=app.ForceField('amber14-all.xml', 'implicit/gbn2.xml' if solvent=='implicit' else 'amber14/tip3pfb.xml')
    modeller=app.Modeller(fixer.topology,fixer.positions)
    if solvent=='explicit': modeller.addSolvent(ff,model='tip3p',padding=1.0*unit.nanometer,ionicStrength=.15*unit.molar)
    system=ff.createSystem(modeller.topology,nonbondedMethod=app.NoCutoff if solvent=='implicit' else app.PME,
                           constraints=app.HBonds, **({} if solvent=='implicit' else {'nonbondedCutoff':1.0*unit.nanometer}))
    integrator=LangevinMiddleIntegrator(300*unit.kelvin,1/unit.picosecond, .002*unit.picoseconds)
    integrator.setRandomNumberSeed(seed)
    platform=Platform.getPlatformByName(platform_name)
    props={'Threads':'2'} if platform_name=='CPU' else ({'Precision':'mixed'} if platform_name=='CUDA' else {})
    sim=app.Simulation(modeller.topology,system,integrator,platform,props)
    sim.context.setPositions(modeller.positions)
    sim.minimizeEnergy(maxIterations=250)
    sim.context.setVelocitiesToTemperature(300*unit.kelvin,seed)
    sim.step(500)
    protein=[a for a in modeller.topology.atoms() if a.residue.name not in ('HOH','NA','CL')]
    indices=np.array([a.index for a in protein])
    atoms=[{'name':a.name,'element':a.element.symbol,'residue':f'{a.residue.name}{a.residue.id}',
             'resName':a.residue.name,'resId':a.residue.id,'chain':a.residue.chain.id} for a in protein]
    lookup={a.index:i for i,a in enumerate(protein)}
    bonds=[[lookup[a.index],lookup[b.index]] for a,b in modeller.topology.bonds() if a.index in lookup and b.index in lookup]
    ca=np.array([i for i,a in enumerate(protein) if a.name=='CA'])
    initial=sim.context.getState(getPositions=True).getPositions(asNumpy=True).value_in_unit(unit.angstrom)[indices]
    ref=initial[ca]-initial[ca].mean(axis=0)
    # Preserve deposited HELIX/SHEET assignments as a visualization annotation.
    secondary=[]
    for a in (protein[i] for i in ca):
        secondary.append('loop')
        for line in text.splitlines():
            if line.startswith('HELIX ') and line[19]=='A' and int(line[21:25])<=int(a.residue.id)<=int(line[33:37]): secondary[-1]='helix'
            if line.startswith('SHEET ') and line[21]=='A' and int(line[22:26])<=int(a.residue.id)<=int(line[33:37]): secondary[-1]='sheet'
    setup=time.perf_counter()-started
    data={'schemaVersion':1,'pdbId':pdb_id,'title':TARGETS[pdb_id], 'atoms':atoms,'bonds':bonds,'caIndices':ca.tolist(),
          'secondary':secondary,'frames':[], 'metadata':{'source':'OpenMM','version':version.short_version,'platform':platform_name,
          'solvent':solvent,'forcefield':'Amber14 / GBN2' if solvent=='implicit' else 'Amber14 / TIP3P-FB',
          'temperatureK':300,'timestepFs':2,'seed':seed,'setupSeconds':round(setup,2),'equilibrationPs':1,
          'modeledInternalGaps':modeled,'omittedTermini':'1–5' if pdb_id=='1M47' else 'none',
          'totalAtoms':system.getNumParticles(),'detector':'Exploratory 2 Å void grid, 3–5 Å atom-center distance, ≥6 enclosed octants; not validated fpocket',
          'topologyHash':hashlib.sha256(json.dumps(atoms).encode()).hexdigest()}}
    interval=max(250,round(duration_ps*500/80))
    steps=round(duration_ps*500); sim_seconds=0; analysis_seconds=0
    history=[]; next_id=1
    if emit: emit({'type':'topology','data':{**data,'frames':[]}})
    for step in range(0,steps+1,interval):
        if stopped and stopped(): break
        if step:
            t=time.perf_counter(); sim.step(interval); sim_seconds+=time.perf_counter()-t
        xyz=sim.context.getState(getPositions=True).getPositions(asNumpy=True).value_in_unit(unit.angstrom)[indices]
        xyz=align(xyz,ca,ref)
        if not np.isfinite(xyz).all(): raise RuntimeError('Simulation became non-finite')
        t=time.perf_counter(); pockets,next_id=cavities(xyz,atoms,history,next_id); analysis_seconds+=time.perf_counter()-t
        # Retain recent identities through short missed detections.
        current={p['id']:p for p in pockets}
        history=list(current.values())+[p for p in history if p['id'] not in current][:30]
        frame={'seq':len(data['frames']),'timePs':round(step*.002,4),'xyz':xyz.round(3).tolist(),
               'rmsd':round(float(np.sqrt(np.mean(np.sum((xyz[ca]-ref)**2,axis=1)))),3),'pockets':pockets}
        data['frames'].append(frame)
        if emit: emit({'type':'frame','data':frame})
    data['metadata'].update({'simulationSeconds':round(sim_seconds,3),'analysisSeconds':round(analysis_seconds,3),
        'nsPerDay':round(data['frames'][-1]['timePs']/1000/max(sim_seconds,.001)*86400,2) if data['frames'] else 0,
        'durationPs':data['frames'][-1]['timePs'] if data['frames'] else 0,'frameCount':len(data['frames'])})
    if emit: emit({'type':'complete','data':data['metadata']})
    return data

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--target',default='1M47',choices=TARGETS);p.add_argument('--platform',default='CPU')
    p.add_argument('--duration',type=float,default=20);p.add_argument('--seed',type=int,default=42);p.add_argument('--solvent',choices=['implicit','explicit'],default='implicit')
    args=p.parse_args()
    result=run(args.target,args.platform,args.duration,args.seed,solvent=args.solvent)
    dest=ROOT/'public'/'data'/f'{args.target}.json'; dest.write_text(json.dumps(result,separators=(',',':')))
    print(json.dumps({'path':str(dest),'metadata':result['metadata']},indent=2))
