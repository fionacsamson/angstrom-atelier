"use client";
import {useEffect,useRef,useState} from 'react';
import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
import type {Trajectory,Pocket} from '@/lib/molecular';

type Props={data:Trajectory;position:number;selected:number|null;onSelect:(id:number)=>void;showPockets:boolean;representation:string;rotate:boolean;reset:number;focus:number};
export default function ProteinViewer(props:Props){
 const host=useRef<HTMLDivElement>(null),latest=useRef(props);latest.current=props;
 const labels=useRef<HTMLDivElement>(null); const [error,setError]=useState('');
 useEffect(()=>{
  const el=host.current;if(!el)return;
  let renderer:THREE.WebGLRenderer;
  try{renderer=new THREE.WebGLRenderer({antialias:true,alpha:true,powerPreference:'high-performance'});}catch{setError('WebGL is unavailable. Enable hardware acceleration to explore the 3D structure.');return;}
  renderer.setPixelRatio(Math.min(window.devicePixelRatio,2));renderer.setClearColor(0x111316,0);el.appendChild(renderer.domElement);
  renderer.domElement.setAttribute('aria-label','Interactive protein structure. Drag to rotate, scroll to zoom.');
  const scene=new THREE.Scene();const camera=new THREE.PerspectiveCamera(33,1,.1,1000);
  const initial=props.data.frames[0]; if(!initial){renderer.dispose();return;}
  const pts=props.data.caIndices.map(i=>new THREE.Vector3(...initial.xyz[i] as [number,number,number]));
  const box=new THREE.Box3().setFromPoints(pts),size=box.getSize(new THREE.Vector3()).length();
  camera.position.set(size*.5,size*.18,size*1.6);
  const controls=new OrbitControls(camera,renderer.domElement);controls.enableDamping=true;controls.dampingFactor=.07;controls.autoRotateSpeed=.55;controls.minDistance=8;controls.maxDistance=size*5;
  scene.add(new THREE.AmbientLight(0xc3bdff,1.15));
  const key=new THREE.DirectionalLight(0xf3e9ff,3.1);key.position.set(25,35,45);scene.add(key);
  const rim=new THREE.DirectionalLight(0x7d68f5,3.4);rim.position.set(-30,0,-15);scene.add(rim);
  const fill=new THREE.DirectionalLight(0xa4bfee,1.5);fill.position.set(10,-25,10);scene.add(fill);
  const molecule=new THREE.Group();scene.add(molecule);
  const ribbonMat=new THREE.MeshPhysicalMaterial({color:0xc2b6eb,metalness:.3,roughness:.34,clearcoat:.4,side:THREE.DoubleSide});
  const ribbon=new THREE.Mesh(new THREE.BufferGeometry(),ribbonMat);molecule.add(ribbon);
  const atomGeo=new THREE.SphereGeometry(1,8,6), atomMat=new THREE.MeshPhongMaterial({color:0x9e9ab7,transparent:true,opacity:.6,shininess:60});
  const heavy=props.data.atoms.map((a,i)=>a.element!=='H'?i:-1).filter(i=>i>=0);
  const atoms=new THREE.InstancedMesh(atomGeo,atomMat,heavy.length);molecule.add(atoms);const dummy=new THREE.Object3D();
  const lineMat=new THREE.LineBasicMaterial({color:0xcbbceb,transparent:true,opacity:.4});const bonds=new THREE.LineSegments(new THREE.BufferGeometry(),lineMat);molecule.add(bonds);
  const pocketGroup=new THREE.Group();scene.add(pocketGroup);
  const glowCanvas=document.createElement('canvas');glowCanvas.width=128;glowCanvas.height=128;
  const ctx=glowCanvas.getContext('2d')!;const gradient=ctx.createRadialGradient(64,64,0,64,64,64);gradient.addColorStop(0,'rgba(255,148,62,.85)');gradient.addColorStop(.3,'rgba(255,119,38,.35)');gradient.addColorStop(1,'rgba(255,119,38,0)');ctx.fillStyle=gradient;ctx.fillRect(0,0,128,128);
  const glowTexture=new THREE.CanvasTexture(glowCanvas);
  const pGeo=new THREE.IcosahedronGeometry(1.45,1),pMat=new THREE.MeshPhongMaterial({color:0xffae64,emissive:0xf56e20,emissiveIntensity:.5,transparent:true,opacity:.24,depthWrite:false});
  let lastDraw=-1,lastReset=props.reset,lastFocus=props.focus,lastPockets='',raf=0;
  const clearPockets=()=>{for(const c of [...pocketGroup.children]){pocketGroup.remove(c);if(c instanceof THREE.Sprite)(c.material as THREE.Material).dispose();if(c instanceof THREE.InstancedMesh)c.dispose();}};
  const resize=()=>{const w=el.clientWidth,h=el.clientHeight;renderer.setSize(w,h);camera.aspect=w/Math.max(1,h);camera.updateProjectionMatrix();};const observer=new ResizeObserver(resize);observer.observe(el);resize();
  const draw=(time:number)=>{
   const p=latest.current,data=p.data;const fi=Math.min(data.frames.length-1,Math.floor(p.position));const f=data.frames[fi],next=data.frames[Math.min(fi+1,data.frames.length-1)];
   const frac=p.position-fi;
   const coords=f.xyz.map((v,i)=>new THREE.Vector3(v[0]+(next.xyz[i][0]-v[0])*frac,v[1]+(next.xyz[i][1]-v[1])*frac,v[2]+(next.xyz[i][2]-v[2])*frac));
   if(time-lastDraw>45){
    lastDraw=time;
    const curve=new THREE.CatmullRomCurve3(data.caIndices.map(i=>coords[i]));
    const segments=data.caIndices.length*5,frames=curve.computeFrenetFrames(segments,false),vertices:number[]=[],indices:number[]=[],colors:number[]=[];
    for(let i=0;i<=segments;i++){
      const v=curve.getPointAt(i/segments),ss=data.secondary[Math.min(data.secondary.length-1,Math.floor(i/segments*(data.secondary.length-1)))];
      const w=ss==='loop'?.26:ss==='sheet'?1.55:1.05,h=ss==='loop'?.26:.16;
      const col=new THREE.Color(ss==='loop'?0x9185b7:0xc2b4e8);
      for(let j=0;j<8;j++){const a=j/8*Math.PI*2;const q=v.clone().addScaledVector(frames.normals[i],Math.cos(a)*w).addScaledVector(frames.binormals[i],Math.sin(a)*h);vertices.push(q.x,q.y,q.z);colors.push(col.r,col.g,col.b);}
      if(i<segments)for(let j=0;j<8;j++){const a=i*8+j,b=i*8+(j+1)%8;indices.push(a,b,a+8,b,b+8,a+8);}
    }
    const geo=new THREE.BufferGeometry();geo.setAttribute('position',new THREE.Float32BufferAttribute(vertices,3));geo.setAttribute('color',new THREE.Float32BufferAttribute(colors,3));geo.setIndex(indices);geo.computeVertexNormals();ribbon.geometry.dispose();ribbon.geometry=geo;ribbonMat.vertexColors=true;
    ribbon.visible=p.representation==='ribbon';atoms.visible=p.representation!=='ribbon';
    heavy.forEach((idx,i)=>{dummy.position.copy(coords[idx]);const r=p.representation==='spacefill'?1.5:.4;dummy.scale.setScalar(r);dummy.updateMatrix();atoms.setMatrixAt(i,dummy.matrix);});atoms.instanceMatrix.needsUpdate=true;
    const selected=f.pockets.find(a=>a.id===p.selected);const residueSet=new Set(selected?.residues??[]);
    const lines:number[]=[];data.bonds.forEach(([a,b])=>{if(data.atoms[a].element==='H'||data.atoms[b].element==='H')return;if(p.representation==='sticks'||(p.showPockets&&residueSet.has(data.atoms[a].residue))){lines.push(...coords[a].toArray(),...coords[b].toArray());}});
    bonds.geometry.dispose();bonds.geometry=new THREE.BufferGeometry();bonds.geometry.setAttribute('position',new THREE.Float32BufferAttribute(lines,3));
   }
   const key=`${fi}-${p.selected}-${p.showPockets}`;
   if(key!==lastPockets){lastPockets=key;clearPockets();if(p.showPockets)f.pockets.forEach(pk=>{
     const cloud=new THREE.InstancedMesh(pGeo,pMat,pk.points.length);pk.points.forEach((v,i)=>{dummy.position.set(...v as [number,number,number]);dummy.scale.setScalar(pk.id===p.selected?1.1:.8);dummy.updateMatrix();cloud.setMatrixAt(i,dummy.matrix);});pocketGroup.add(cloud);
     const sprite=new THREE.Sprite(new THREE.SpriteMaterial({map:glowTexture,transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,opacity:pk.id===p.selected?.7:.28}));sprite.position.set(...pk.center as [number,number,number]);sprite.scale.setScalar(pk.id===p.selected?15:10);pocketGroup.add(sprite);
   });}
   if(p.reset!==lastReset){lastReset=p.reset;controls.target.set(0,0,0);camera.position.set(size*.5,size*.18,size*1.6);}
   if(p.focus!==lastFocus){lastFocus=p.focus;const pk=f.pockets.find(x=>x.id===p.selected);if(pk){const t=new THREE.Vector3(...pk.center as [number,number,number]);const direction=camera.position.clone().sub(controls.target).normalize();controls.target.copy(t);camera.position.copy(t).addScaledVector(direction,28);}}
   controls.autoRotate=p.rotate;controls.update();renderer.render(scene,camera);
   labels.current?.querySelectorAll<HTMLButtonElement>('button').forEach(btn=>{const pk=f.pockets.find(x=>String(x.id)===btn.dataset.id);if(!pk)return;const v=new THREE.Vector3(...pk.center as [number,number,number]).project(camera);btn.style.left=`${(v.x*.5+.5)*el.clientWidth}px`;btn.style.top=`${(-v.y*.5+.5)*el.clientHeight}px`;btn.style.visibility=v.z>1?'hidden':'visible';});
   raf=requestAnimationFrame(draw);
  };raf=requestAnimationFrame(draw);
  return()=>{cancelAnimationFrame(raf);observer.disconnect();controls.dispose();clearPockets();pGeo.dispose();pMat.dispose();glowTexture.dispose();ribbon.geometry.dispose();ribbonMat.dispose();atomGeo.dispose();atomMat.dispose();atoms.dispose();bonds.geometry.dispose();lineMat.dispose();renderer.dispose();renderer.domElement.remove();};
 },[props.data.pdbId,props.data.metadata.topologyHash]);
 const frame=props.data.frames[Math.min(props.data.frames.length-1,Math.floor(props.position))];
 return <><div className="protein-canvas" ref={host}/><div className="pocket-labels" ref={labels}>{props.showPockets&&frame?.pockets.map((p:Pocket)=><button key={p.id} data-id={p.id} className={props.selected===p.id?'pocket-pin selected':'pocket-pin'} onClick={()=>props.onSelect(p.id)} aria-label={`Select cavity ${p.id}`}><span/>P{String(p.id).padStart(2,'0')}</button>)}</div>{error&&<div className="viewer-error">{error}</div>}</>;
}
