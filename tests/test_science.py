from __future__ import annotations
import io
import json
from pathlib import Path
import numpy as np
import pytest
from backend.targets import target_by_id, source_record
from backend.simulation import unwrap_bonded, align_coordinates, checked_coordinates, ChunkWriter, sha256, PROTOCOL
from backend.pockets import parse_fpocket, PocketTracker, pdb_for_frame

def atom(name='CA', resid='1', insertion=''):
    return {'name':name,'element':'C','residue':f'A:{resid}:{insertion}','resName':'ALA','resId':resid,'chain':'A','insertionCode':insertion}

def pocket(x=0, residues=('A:1:','A:2:','A:3:')):
    return {'center':[x,0,0],'residues':list(residues),'volume':120.,'rawId':1,'points':[[x,0,0]],'radii':[3.7]}

def test_triclinic_unwrap_then_rigid_alignment():
    box=np.array([[10.,0,0],[2,9,0],[0,1,8]])
    original=np.array([[9.8,2,1],[10.8,2,1],[11.8,3,1],[11.8,3,2]])
    wrapped=(original @ np.linalg.inv(box) % 1) @ box
    whole=unwrap_bonded(wrapped,[[0,1],[1,2],[2,3]],box)
    assert np.allclose(np.diff(whole,axis=0),np.diff(original,axis=0))
    rotation=np.array([[0.,1,0],[-1,0,0],[0,0,1]])
    moved=whole@rotation+[3,4,5]
    aligned,rmsd,transform=align_coordinates(moved,original,[0,1,2,3])
    assert rmsd < 1e-12 and np.allclose(aligned,original)
    assert np.linalg.det(transform['rotation']) > .99999

def test_binary_atom_order_units_checksum_and_immutable(tmp_path):
    topology={'atoms':[atom(),atom(resid='2')],'metadata':{'topologyHash':'abc'}}
    notices=[]
    writer=ChunkWriter(tmp_path,'run','seg',topology,lambda:None,notices.append)
    xyz=np.array([[1.2345678,2,3],[4,5,6]])
    writer.add({'seq':0,'frameId':'run:seg:0','timePs':0},xyz); writer.flush()
    manifest=json.loads((tmp_path/notices[0]['path']).read_text())
    data=(tmp_path/manifest['coordinatesPath']).read_bytes()
    assert sha256(data)==manifest['sha256'] and manifest['coordinateUnit']=='angstrom'
    frames=checked_coordinates(data,2,1)
    assert np.array_equal(frames[0],xyz.astype('<f4'))
    with pytest.raises(ValueError): checked_coordinates(data[:-1],2,1)

def test_pdb_chain_insertion_and_order():
    text=pdb_for_frame([atom('CB','12','A'),atom('CA','12','A')],np.array([[1.,2,3],[4.,5,6]]))
    lines=text.splitlines()
    assert lines[0][12:16].strip()=='CB' and lines[1][12:16].strip()=='CA'
    assert lines[0][21]=='A' and lines[0][22:26].strip()=='12' and lines[0][26]=='A'
    assert float(lines[0][30:38])==1

def test_fpocket_uses_real_radii_and_volume_and_repair_flags(tmp_path):
    output=tmp_path/'frame_out'; (output/'pockets').mkdir(parents=True)
    (output/'frame_info.txt').write_text('Pocket 1 :\n\tScore : 0.1\n\tVolume : 124.125\n')
    (output/'pockets/pocket1_vert.pqr').write_text('ATOM      1 APOL STP A   1       1.000   2.000   3.000   0.00    3.72\nATOM      2 POL  STP A   1       3.000   4.000   5.000   0.00    4.19\n')
    (output/'pockets/pocket1_atm.pdb').write_text(pdb_for_frame([atom(resid='12',insertion='A')],[[1,2,3]]))
    p=parse_fpocket(output,'frame',{'A:12:A'})[0]
    assert p['radii']==[3.72,4.19] and p['volume']==124.125
    assert p['center']==[2.,3.,4.] and p['residues']==['A:12:A'] and p['preparationSensitive']
    (output/'frame_info.txt').unlink()
    with pytest.raises(ValueError): parse_fpocket(output,'frame')

def test_tracking_persistence_disappearance_return_and_snapshot():
    tracker=PocketTracker()
    first,_=tracker.update([pocket()],0,0)
    assert not first[0]['persistent']
    second,_=tracker.update([pocket(.2)],20,10)
    assert first[0]['id']==second[0]['id'] and second[0]['persistent']
    _,events=tracker.update([],40,20)
    assert events[0]['kind']=='disappearance'
    tracker=PocketTracker(tracker.snapshot())
    returned,_=tracker.update([pocket(.4)],60,30)
    assert returned[0]['id']==first[0]['id'] and returned[0]['observationsInLastThree']==2
    with pytest.raises(ValueError): tracker.update([],40,20)

def test_split_merge_events_and_new_opening_baseline():
    tracker=PocketTracker(); tracker.update([pocket()],0,0)
    children,events=tracker.update([pocket(.1,('A:1:','A:2:')),pocket(.2,('A:2:','A:3:'))],20,10)
    assert len({p['id'] for p in children})==2 and any(e['kind']=='split' for e in events)
    merged,events=tracker.update([pocket(.1)],40,20)
    assert any(e['kind']=='merge' for e in events)
    opened,_=tracker.update([pocket(20,('A:50:','A:51:'))],60,30)
    assert opened[0]['label']=='candidate opening' and opened[0]['deltaVolume'] is None

def test_vetted_construct_and_protocol():
    assert target_by_id('3DMV')['mutations']==['C54T','C97A','L99A']
    assert target_by_id('il2')['residueCount']==133
    assert PROTOCOL['forcefields']==['amber14/protein.ff14SB.xml','amber14/tip3p.xml']
    assert sum(s['durationPs'] for s in PROTOCOL['stages'])==1600
    with pytest.raises(ValueError): target_by_id('1AKI')

def test_openmm_cpu_checkpoint_portable_state_smoke(tmp_path):
    openmm=pytest.importorskip('openmm'); from openmm import unit
    system=openmm.System(); system.addParticle(12); system.addParticle(12)
    force=openmm.HarmonicBondForce(); force.addBond(0,1,.15,1000); system.addForce(force)
    integrator=openmm.LangevinMiddleIntegrator(300,1,.002); integrator.setRandomNumberSeed(42)
    context=openmm.Context(system,integrator,openmm.Platform.getPlatformByName('CPU'),{'Threads':'1'})
    context.setPositions([[0,0,0],[.15,0,0]]); context.setVelocitiesToTemperature(300,42); integrator.step(10)
    saved=context.createCheckpoint()
    portable=openmm.XmlSerializer.serialize(context.getState(getPositions=True,getVelocities=True,getParameters=True))
    assert np.isfinite(context.getState(getPositions=True).getPositions(asNumpy=True).value_in_unit(unit.nanometer)).all()
    integrator.step(2); context.loadCheckpoint(saved)
    assert abs(context.getState().getTime().value_in_unit(unit.picosecond)-.02)<1e-10
    context.setState(openmm.XmlSerializer.deserialize(portable))
    assert abs(context.getState().getTime().value_in_unit(unit.picosecond)-.02)<1e-10

def test_missing_baseline_does_not_claim_new_opening():
    tracker=PocketTracker()
    measured,_=tracker.update([pocket()],20,10)
    assert measured[0]['label']=='measured cavity (baseline unavailable)'
    assert measured[0]['deltaVolume'] is None

def test_true_zero_pocket_stdout_is_distinct_from_detector_failure(tmp_path,monkeypatch):
    from backend.pockets import detect_pockets
    from types import SimpleNamespace
    monkeypatch.setattr('backend.pockets.subprocess.run',lambda *a,**k:SimpleNamespace(returncode=0,stdout='no pockets found\n',stderr=''))
    pockets,detector=detect_pockets([atom()],np.array([[1,2,3]]),tmp_path)
    assert pockets==[] and detector['noPocketsReported']

def test_public_pocket_and_event_ids_are_integers_after_json_resume():
    tracker=PocketTracker(); initial,_=tracker.update([pocket()],0,0)
    assert type(initial[0]['id']) is int
    tracker=PocketTracker(json.loads(json.dumps(tracker.snapshot())))
    _,events=tracker.update([],20,10)
    assert events[0]['from']==[initial[0]['id']] and type(events[0]['from'][0]) is int

def test_new_replica_reseeds_integrator_and_barostat(tmp_path):
    mm=pytest.importorskip('openmm')
    from openmm import unit
    from backend.simulation import new_simulation
    atoms=[atom(resid=str(i+1)) for i in range(3)]
    (tmp_path/'solvated.pdb').write_text(pdb_for_frame(atoms,[[0,0,0],[3,0,0],[0,3,0]]))
    system=mm.System()
    force=mm.NonbondedForce(); force.setNonbondedMethod(mm.NonbondedForce.CutoffPeriodic); force.setCutoffDistance(.9)
    for _ in atoms:
        system.addParticle(12); force.addParticle(0,.3,.1)
    system.addForce(force); system.setDefaultPeriodicBoxVectors(mm.Vec3(3,0,0),mm.Vec3(0,3,0),mm.Vec3(0,0,3))
    barostat=mm.MonteCarloBarostat(1,300,0); barostat.setRandomNumberSeed(43); system.addForce(barostat)
    (tmp_path/'system.xml').write_text(mm.XmlSerializer.serialize(system))
    np.save(tmp_path/'initial-positions.npy',np.array([[0,0,0],[.3,0,0],[0,.3,0]]))
    simulation=new_simulation(tmp_path,'CPU',144)
    barostat=next(force for force in simulation.system.getForces() if isinstance(force,mm.MonteCarloBarostat))
    assert barostat.getRandomNumberSeed()==145 and simulation.integrator.getRandomNumberSeed()==144

def test_wall_throughput_includes_reporting_and_checkpoint_overhead():
    from backend.simulation import throughput_metrics
    measured=throughput_metrics(10_000,100,80)
    assert measured['nsPerDay']==8640
    assert measured['integrationNsPerDay']==10800
    assert measured['productionWallSeconds']==100
    assert measured['nsPerDay'] < measured['integrationNsPerDay']
    assert throughput_metrics(0,1,0)['integrationNsPerDay'] is None
    with pytest.raises(ValueError): throughput_metrics(1,float('nan'),1)

def test_analysis_sampling_uses_physical_time_after_baseline_resume():
    from backend.simulation import analysis_status_for_time
    # A baseline profiling segment can advance thousands of ps without frame seq advancing.
    assert analysis_status_for_time(5000.0)=='pending'
    assert analysis_status_for_time(5000.5)=='not_sampled'
    assert analysis_status_for_time(5010.000001)=='pending'
    assert analysis_status_for_time(float('nan'))=='not_sampled'

def test_runtime_reports_observed_gpu_and_unavailable_query_without_invention(monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from backend.simulation import runtime_provenance
    monkeypatch.setattr('backend.simulation._versions',lambda:{'scipy':'1.18.1','cudaPackages':{'nvidia-cuda-runtime-cu12':'12.9.79'}})
    monkeypatch.setattr('backend.simulation.subprocess.run',lambda *a,**k:SimpleNamespace(stdout='0, NVIDIA L4, 580.126.09, GPU-observed-id\n'))
    result=runtime_provenance('CUDA')
    assert result['hardware']['gpus'][0]['model']=='NVIDIA L4'
    assert result['hardware']['gpus'][0]['driverVersion']=='580.126.09'
    assert result['software']['cudaPackages']['nvidia-cuda-runtime-cu12']=='12.9.79'
    def missing(*args,**kwargs): raise FileNotFoundError('no nvidia-smi')
    monkeypatch.setattr('backend.simulation.subprocess.run',missing)
    unavailable=runtime_provenance('CUDA')
    assert unavailable['hardware']['gpus']==[] and unavailable['hardware']['gpuQueryStatus']=='unavailable'

def test_continuation_reuses_immutable_topology_across_hardware_changes(tmp_path):
    from backend.simulation import reuse_run_topology, json_bytes
    topology={'runId':'run','atoms':[atom()],'bonds':[],'caIndices':[0],'secondary':['loop'],
              'metadata':{'seed':42,'preparationHash':'prep','topologyHash':'top','protocol':PROTOCOL,
                          'software':{'scipy':'prior'},'hardware':{'model':'prior model'}}}
    path=tmp_path/'topology.json'; path.write_bytes(json_bytes(topology)); original=path.read_bytes()
    current=json.loads(json.dumps(topology)); current['metadata'].pop('software'); current['metadata'].pop('hardware')
    preserved=reuse_run_topology(current,path)
    assert json_bytes(preserved)==original
    current['metadata']['seed']=43
    with pytest.raises(ValueError,match='seed'): reuse_run_topology(current,path)

def test_cached_euler_unwrap_preserves_cycles_and_disconnected_components():
    from backend.simulation import BondedUnwrapper
    box=np.eye(3)*10
    original=np.array([[9.8,1,1],[10.1,1,1],[9.8,1.3,1],[10.1,1.3,1],[9.9,3,3],[10.2,3,3],[9.7,4,4]])
    wrapped=original%10
    bonds=[[0,1],[0,2],[1,3],[2,3],[4,5]]
    compiled=BondedUnwrapper(len(original),bonds)
    assert np.allclose(compiled.unwrap(wrapped,box),original)
    assert np.allclose(compiled.unwrap((original+.2)%10,box),original+.2-np.array([10,0,0]))
    with pytest.raises(ValueError): compiled.unwrap(wrapped[:-1],box)

def test_async_commit_is_bounded_and_next_write_waits(tmp_path,monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import backend.simulation as science
    first_started,release=threading.Event(),threading.Event()
    active=threading.Event(); calls=[]; notices=[]
    original_write=science.immutable_bytes
    def checked_write(path,data):
        assert not active.is_set(), 'artifact written while Volume commit was in flight'
        return original_write(path,data)
    monkeypatch.setattr(science,'immutable_bytes',checked_write)
    def commit():
        assert not active.is_set(), 'more than one commit was in flight'
        active.set(); calls.append(len(calls)+1)
        if len(calls)==1:
            first_started.set(); assert release.wait(3)
        # Validate all files are already closed and complete when committing.
        for path in (tmp_path/'runs/run/chunks').glob('*.json'):
            manifest=json.loads(path.read_text())
            assert science.sha256((tmp_path/manifest['coordinatesPath']).read_bytes())==manifest['sha256']
        active.clear()
    writer=ChunkWriter(tmp_path,'run','seg',{'atoms':[atom()],'metadata':{'topologyHash':'top'}},commit,notices.append,asynchronous=True)
    writer.add({'seq':0},np.array([[1,2,3]])); writer.flush()
    assert first_started.wait(1)  # flush returned while commit was blocked; MD can continue here.
    writer.add({'seq':1},np.array([[4,5,6]]))
    with ThreadPoolExecutor(max_workers=1) as other:
        next_flush=other.submit(writer.flush)
        assert not (tmp_path/'runs/run/chunks/000001.bin').exists()
        release.set(); next_flush.result(timeout=3)
    writer.close()
    assert len(calls)==2 and len(notices)==2 and writer.pending is None
    assert writer.timings()['volumeCommitWaitSeconds']>0

def test_async_commit_failure_is_propagated_before_more_writes(tmp_path):
    def failed(): raise RuntimeError('remote commit failed')
    writer=ChunkWriter(tmp_path,'run','seg',{'atoms':[atom()],'metadata':{'topologyHash':'top'}},failed,lambda _:None,asynchronous=True)
    writer.add({'seq':0},np.array([[1,2,3]])); writer.flush()
    with pytest.raises(RuntimeError,match='remote commit failed'): writer.wait()
    with pytest.raises(RuntimeError,match='remote commit failed'): writer.add({'seq':1},np.array([[4,5,6]]))
    with pytest.raises(RuntimeError,match='remote commit failed'): writer.close()
    assert not (tmp_path/'runs/run/chunks/000001.bin').exists()
