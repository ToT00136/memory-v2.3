/* Standalone interactive 3D memory-space renderer. Requires window.MemoryThree = { THREE, OrbitControls }. */
(function (global) {
  'use strict';
  const TAU = Math.PI * 2;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  function hash(s) { let h = 2166136261; for (let i=0;i<s.length;i++) { h ^= s.charCodeAt(i); h = Math.imul(h,16777619); } return h >>> 0; }
  function rand(seed) { let x = seed >>> 0; return function(){ x += 0x6D2B79F5; let t=x; t=Math.imul(t^(t>>>15),t|1); t^=t+Math.imul(t^(t>>>7),t|61); return ((t^(t>>>14))>>>0)/4294967296; }; }
  function escText(x) { return String(x == null ? '' : x); }
  function create(container, options) {
    options = options || {};
    const bundle = global.MemoryThree || {};
    const THREE = bundle.THREE || global.THREE;
    const OrbitControls = bundle.OrbitControls || global.OrbitControls;
    if (!container || !THREE || !OrbitControls || !THREE.WebGLRenderer) throw new Error('MemorySpace requires a container and bundled THREE + OrbitControls.');
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: 'high-performance' });
    renderer.setPixelRatio(Math.min(global.devicePixelRatio || 1, 2));
    renderer.setClearColor(0x060810, 1);
    renderer.outputColorSpace = THREE.SRGBColorSpace || renderer.outputColorSpace;
    renderer.domElement.className = 'memory-space-canvas';
    renderer.domElement.setAttribute('aria-label', '可旋转缩放的 WebGL 三维记忆网络');
    renderer.domElement.dataset.renderer = 'WebGL2';
    renderer.domElement.dataset.engine = 'three.js';
    renderer.domElement.dataset.threeRevision = String(THREE.REVISION || 'unknown');
    container.appendChild(renderer.domElement);
    renderer.domElement.addEventListener('webglcontextlost', function(e){ e.preventDefault(); active=false; tooltip.hidden=false; tooltip.textContent='WebGL 图形上下文已中断，请刷新页面恢复三维显示。'; tooltip.style.left='12px'; tooltip.style.top='12px'; });
    const scene = new THREE.Scene(); scene.background = new THREE.Color(0x060810);
    scene.fog = new THREE.FogExp2(0x060810, 0.0015);
    const camera = new THREE.PerspectiveCamera(48, 1, 0.05, 5000); camera.position.set(0, 0, 100);
    const controls = new OrbitControls(camera, renderer.domElement); controls.enableDamping = true; controls.dampingFactor = 0.075; controls.rotateSpeed = 0.55; controls.zoomSpeed = 0.9; controls.panSpeed = 0.65; controls.minDistance = 8; controls.maxDistance = 1800; controls.target.set(0,0,0);
    const group = new THREE.Group(); scene.add(group);
    const pointMat = new THREE.ShaderMaterial({ transparent:true, depthWrite:false, vertexColors:true, uniforms:{uPixelRatio:{value:renderer.getPixelRatio()}}, vertexShader:`uniform float uPixelRatio; attribute float aSize; varying vec3 vColor; void main(){ vColor=color; vec4 mv=modelViewMatrix*vec4(position,1.0); gl_Position=projectionMatrix*mv; gl_PointSize=clamp(aSize*(300.0/max(1.0,-mv.z)),1.5,22.0)*uPixelRatio; }`, fragmentShader:`varying vec3 vColor; void main(){ vec2 q=gl_PointCoord-0.5; float d=length(q); if(d>0.5) discard; float core=exp(-d*d*34.0); float halo=exp(-d*d*9.0); gl_FragColor=vec4(vColor,clamp(core*0.82+halo*0.22,0.0,0.95));
#include <colorspace_fragment>
}` });
    const lineMat = new THREE.LineBasicMaterial({ color:0xffffff, transparent:true, opacity:0.16, depthWrite:false, vertexColors:true, blending:THREE.AdditiveBlending });
    let points=null, lines=null, highlightLines=null, records=[], sessions=[], sourceByMemory=new Map(), pointMeta=[], labelNodes=[], labelsOn=true, active=true, autoRotate=false, raf=0, disposed=false, hovered=null, selected=null, firstLoad=true;
    const raycaster = new THREE.Raycaster(); raycaster.params.Points.threshold=1.3;
    const mouse = new THREE.Vector2();
    const labels = document.createElement('div'); labels.className='space-labels'; labels.setAttribute('aria-hidden','true'); container.appendChild(labels);
    const tooltip=document.createElement('div'); tooltip.className='space-tooltip'; tooltip.hidden=true; container.appendChild(tooltip);
    const labelCandidates=[]; const edgeRefs=[];
    const removeObject = obj => { if(!obj)return; group.remove(obj); if(obj.geometry)obj.geometry.dispose(); if(obj.material && obj.material !== pointMat && obj.material !== lineMat)obj.material.dispose(); };
    function clearGeometry(){ removeObject(points); removeObject(lines); removeObject(highlightLines); points=lines=highlightLines=null; pointMeta=[]; labelCandidates.length=0; edgeRefs.length=0; labels.replaceChildren(); labelNodes=[]; }
    function sessionFor(record, byKey) {
      const direct = record.sessionKey || record.originSessionKey || record.sessionId;
      if (direct && byKey.has(String(direct))) return byKey.get(String(direct));
      const groupKey=record.originGroupKey;
      if (groupKey && byKey.has(String(groupKey))) return byKey.get(String(groupKey));
      return null;
    }
    function setData(nextRecords, nextSessions, sourceMap) {
      clearGeometry(); records=Array.isArray(nextRecords)?nextRecords:[]; sessions=Array.isArray(nextSessions)?nextSessions:[]; sourceByMemory=sourceMap instanceof Map?sourceMap:new Map(sourceMap||[]);
      const byKey=new Map(), byTitle=new Map(); sessions.forEach(s=>{ if(s.key!=null)byKey.set(String(s.key),s); const p=escText(s.platform), t=escText(s.title); byTitle.set(p+'\u0000'+t,s); if(!byTitle.has('*\u0000'+t))byTitle.set('*\u0000'+t,s); });
      const layoutRng=rand(0x1944A7C3); const sessionPos=new Map();
      // Session centers form a gently bent, non-coplanar ellipsoid; local points use spherical jitter.
      const n=Math.max(1,sessions.length), golden=Math.PI*(3-Math.sqrt(5));
      sessions.forEach((s,i)=>{ const y=1-2*(i+0.5)/n, rr=Math.sqrt(Math.max(0,1-y*y)), a=i*golden; const x=Math.cos(a)*rr, z=Math.sin(a)*rr; const bend=Math.sin(a*0.43)*7; sessionPos.set(s,{x:x*44+bend,y:y*70+Math.cos(a*.31)*5,z:z*39+Math.sin(a*.27)*8}); });
      const positions=[], colors=[], sizes=[], indices=new Map(), edgePositions=[], edgeColors=[];
      const colorFor=(hex)=>new THREE.Color(hex);
      function addPoint(pos,color,size,meta){ const idx=positions.length/3; positions.push(pos.x,pos.y,pos.z); const c=colorFor(color); colors.push(c.r,c.g,c.b); sizes.push(size); pointMeta.push(meta); return idx; }
      function edge(a,b,color,alpha,recordId,kind){ edgePositions.push(a.x,a.y,a.z,b.x,b.y,b.z); const c=colorFor(color); edgeColors.push(c.r*alpha,c.g*alpha,c.b*alpha,c.r*alpha,c.g*alpha,c.b*alpha); edgeRefs.push({a,b,recordId:String(recordId||''),kind,color}); }
      sessions.forEach((s,i)=>{ const center=sessionPos.get(s); const hue=hash(String(s.key||s.title||i)); const col=(i%7===0)?0xb99bff:(i%5===0?0x81d9ff:0x8295df); const si=addPoint(center,col,2.5,{kind:'session',value:s}); labelCandidates.push({session:s,pos:center,rank:Number(s.count)||0}); });
      records.forEach((r,ri)=>{
        const session=sessionFor(r,byKey); let base=session&&sessionPos.get(session); if(!base){ const q=ri; const a=q*golden, y=1-2*(q+0.5)/Math.max(1,records.length), rr=Math.sqrt(Math.max(0,1-y*y)); base={x:rr*Math.cos(a)*46,y:y*33,z:rr*Math.sin(a)*38}; }
        const rng=rand(hash(String(r.id||r.memoryId||ri))); const theta=rng()*TAU, u=rng()*2-1, rad=Math.pow(rng(),0.62)*(session?(rng()>.86?31:16):12), v=Math.sqrt(1-u*u);
        const pos={x:base.x+Math.cos(theta)*v*rad,y:base.y+u*rad*0.82,z:base.z+Math.sin(theta)*v*rad};
        const warm=(r.sourceRole==='assistant'||r.sourceRole==='ai'); const col=warm?0xaaa0ff:(ri%13===0?0x92dcff:0x6da8e8);
        const idx=addPoint(pos,col,2.5,{kind:'memory',value:r}); indices.set(r.id,idx); if(r.memoryId!=null)indices.set(String(r.memoryId),idx);
        const srcs=sourceByMemory.get(r.id)||sourceByMemory.get(String(r.memoryId))||[];
        srcs.forEach((src,j)=>{ const srng=rand(hash(String(src.id||src.sourceId||j)+':src')); const dx=(srng()-.5)*2.3,dy=(srng()-.5)*2.3,dz=(srng()-.5)*2.3; const sp={x:pos.x+dx,y:pos.y+dy,z:pos.z+dz}; const sourceIdx=addPoint(sp,0x6d8fc9,1.6,{kind:'source',value:src,memory:r}); edge(pos,sp,0x849ac4,0.40,r.id||r.memoryId,'source'); });
        if(session){ const center=sessionPos.get(session); edge(pos,center,0x8998c6,0.55,r.id||r.memoryId,'session'); }
      });
      const pg=new THREE.BufferGeometry(); pg.setAttribute('position',new THREE.Float32BufferAttribute(positions,3)); pg.setAttribute('color',new THREE.Float32BufferAttribute(colors,3)); pg.setAttribute('aSize',new THREE.Float32BufferAttribute(sizes,1)); points=new THREE.Points(pg,pointMat); points.frustumCulled=false; group.add(points);
      const lg=new THREE.BufferGeometry(); lg.setAttribute('position',new THREE.Float32BufferAttribute(edgePositions,3)); lg.setAttribute('color',new THREE.Float32BufferAttribute(edgeColors,3)); lines=new THREE.LineSegments(lg,lineMat); lines.frustumCulled=false; group.add(lines);
      renderer.domElement.dataset.points=String(pointMeta.length); renderer.domElement.dataset.edges=String(edgePositions.length/6); renderer.domElement.dataset.depthSpan='';
      if(positions.length){let min=Infinity,max=-Infinity; for(let i=2;i<positions.length;i+=3){min=Math.min(min,positions[i]);max=Math.max(max,positions[i]);} renderer.domElement.dataset.depthSpan=(max-min).toFixed(2);}
      buildLabels(); if(firstLoad){fit();firstLoad=false;} else if(records.length<600)fit(); requestRender();
    }
    function buildLabels(){ labels.replaceChildren(); labelNodes=[]; labelCandidates.sort((a,b)=>b.rank-a.rank); labelCandidates.slice(0,Math.min(8,labelCandidates.length)).forEach(c=>{ const el=document.createElement('div'); el.className='space-label'; const title=escText(c.session.title||c.session.key||'Session'); el.textContent=title.length>14?title.slice(0,13)+'…':title; const count=document.createElement('span'); count.textContent=' '+String(c.session.count||0); el.appendChild(count); labels.appendChild(el); labelNodes.push({el,pos:c.pos}); }); }
    function projectLabels(){ if(!labelsOn||!active){labels.hidden=true;return;} labels.hidden=false; const rect=renderer.domElement.getBoundingClientRect(), occupied=[]; let shown=0; labelNodes.forEach(item=>{ const p=new THREE.Vector3(item.pos.x,item.pos.y,item.pos.z).project(camera); if(p.z>1 || p.z< -1){item.el.hidden=true;return;} const x=(p.x*.5+.5)*rect.width,y=(-p.y*.5+.5)*rect.height; item.el.hidden=false; const width=item.el.offsetWidth||150,height=item.el.offsetHeight||24; const box={x:x-width/2,y:y-height/2,w:width,h:height}; if(box.x<0||box.y<0||box.x+box.w>rect.width||box.y+box.h>rect.height||occupied.some(b=>Math.abs(b.x-box.x)<(b.w+box.w)/2&&Math.abs(b.y-box.y)<(b.h+box.h)/2)){item.el.hidden=true;return;} occupied.push(box); item.el.style.transform='translate('+x+'px,'+y+'px) translate(-50%,-50%)'; shown++; }); }
    function render(){ if(disposed||!active)return; controls.update(); renderer.render(scene,camera); projectLabels(); updateCameraData(); }
    function requestRender(){ if(!active||disposed)return; if(raf)return; raf=global.requestAnimationFrame(function loop(){raf=0;render(); if(autoRotate&&active&&!disposed)requestRender();}); }
    function updateCameraData(){ const p=camera.position; renderer.domElement.dataset.camera=[p.x,p.y,p.z].map(v=>v.toFixed(1)).join(','); }
    controls.addEventListener('start',()=>{tooltip.hidden=true;});
    controls.addEventListener('change',()=>{projectLabels();updateCameraData();requestRender();});
    function resize(){ if(disposed)return; const w=Math.max(1,container.clientWidth),h=Math.max(1,container.clientHeight); renderer.setSize(w,h,false); camera.aspect=w/h; camera.updateProjectionMatrix(); requestRender(); }
    const ro=typeof ResizeObserver!=='undefined'?new ResizeObserver(resize):null; if(ro)ro.observe(container); else global.addEventListener('resize',resize); resize();
    function fit(){ if(!pointMeta.length){camera.position.set(0,0,100);controls.target.set(0,0,0);controls.update();requestRender();return;} const box=new THREE.Box3().setFromObject(points), sphere=box.getBoundingSphere(new THREE.Sphere()); const radius=Math.max(sphere.radius,12); const vFov=THREE.MathUtils.degToRad(camera.fov), hFov=2*Math.atan(Math.tan(vFov/2)*camera.aspect), limitingFov=Math.min(vFov,hFov); const dist=radius/Math.sin(limitingFov*.5)*1.10; controls.target.copy(sphere.center); camera.position.copy(sphere.center).add(new THREE.Vector3(.18,.1,1).normalize().multiplyScalar(dist)); camera.near=Math.max(.05,dist/3000);camera.far=Math.max(5000,dist*8);camera.updateProjectionMatrix();
      // Fit the actual non-spherical cloud into the viewport, not only its loose bounding sphere.
      const positions=points.geometry.getAttribute('position'), projected=new THREE.Vector3();
      for(let pass=0;pass<2;pass++){camera.lookAt(controls.target);camera.updateMatrixWorld(true);let extent=0;
        for(let i=0;i<positions.count;i++){projected.fromBufferAttribute(positions,i).project(camera);extent=Math.max(extent,Math.abs(projected.x),Math.abs(projected.y));}
        const offset=camera.position.clone().sub(controls.target);const distance=Math.max(radius*1.3,offset.length()*clamp(extent/.78,.65,1.6));camera.position.copy(controls.target).add(offset.normalize().multiplyScalar(distance));
      }
      controls.update(); requestRender(); }
    function zoom(factor){ camera.position.sub(controls.target).multiplyScalar(1/Math.max(.1,factor)); controls.update();requestRender(); }
    function setAutoRotate(v){autoRotate=!!v && !global.matchMedia('(prefers-reduced-motion: reduce)').matches;controls.autoRotate=autoRotate;controls.autoRotateSpeed=0.18;requestRender();}
    function setLabels(v){labelsOn=!!v;projectLabels();requestRender();}
    function select(id){tooltip.hidden=true;selected=id==null?null:String(id); if(points){const attr=points.geometry.getAttribute('aSize');for(let i=0;i<pointMeta.length;i++){const m=pointMeta[i];const activeMatch=selected&&m.kind==='memory'&&(String(m.value.id)===selected||String(m.value.memoryId)===selected);attr.setX(i,activeMatch?5.2:(m.kind==='session'?2.5:(m.kind==='source'?1.6:2.5)));}attr.needsUpdate=true;} removeObject(highlightLines);highlightLines=null;if(selected){const xyz=[];edgeRefs.forEach(e=>{if(e.recordId===selected){xyz.push(e.a.x,e.a.y,e.a.z,e.b.x,e.b.y,e.b.z);}});if(xyz.length){const g=new THREE.BufferGeometry();g.setAttribute('position',new THREE.Float32BufferAttribute(xyz,3));highlightLines=new THREE.LineSegments(g,new THREE.LineBasicMaterial({color:0xc3b3ff,transparent:true,opacity:.82,depthWrite:false,blending:THREE.AdditiveBlending}));group.add(highlightLines);}}requestRender();}
    function indicesFor(id){return points&&points.geometry&&pointMeta.findIndex(m=>m.kind==='memory'&&(String(m.value.id)===id||String(m.value.memoryId)===id));}
    function onPointer(e){const r=renderer.domElement.getBoundingClientRect();mouse.set(((e.clientX-r.left)/r.width)*2-1,-((e.clientY-r.top)/r.height)*2+1);raycaster.setFromCamera(mouse,camera);const hit=points?raycaster.intersectObject(points,false)[0]:null; hovered=hit?pointMeta[hit.index]:null; if(hovered){tooltip.hidden=false;tooltip.textContent=hovered.kind==='memory'?escText(hovered.value.body).slice(0,180):hovered.kind==='source'?escText(hovered.value.sourceText||hovered.value.text).slice(0,180):escText(hovered.value.title||'Session');const tw=tooltip.offsetWidth||180,th=tooltip.offsetHeight||44;tooltip.style.left=clamp(e.clientX-r.left+12,4,Math.max(4,r.width-tw-4))+'px';tooltip.style.top=clamp(e.clientY-r.top+12,4,Math.max(4,r.height-th-4))+'px';renderer.domElement.style.cursor='pointer';}else{tooltip.hidden=true;renderer.domElement.style.cursor='grab';} }
    renderer.domElement.addEventListener('pointermove',onPointer);
    renderer.domElement.addEventListener('pointerleave',()=>{hovered=null;tooltip.hidden=true;});
    renderer.domElement.addEventListener('click',()=>{if(!hovered)return; const m=hovered.kind==='source'?hovered.memory: (hovered.kind==='memory'?hovered.value:null); if(m&&options.onSelectMemory)options.onSelectMemory(m); else if(hovered.kind==='session'&&options.onSelectSession)options.onSelectSession(hovered.value);});
    let drag=false,downX=0,downY=0; renderer.domElement.addEventListener('pointerdown',e=>{drag=false;downX=e.clientX;downY=e.clientY;}); renderer.domElement.addEventListener('pointermove',e=>{if(Math.hypot(e.clientX-downX,e.clientY-downY)>4)drag=true;}); renderer.domElement.addEventListener('click',e=>{if(drag){e.stopImmediatePropagation();drag=false;}},true);
    function keydown(e){ if(!active||!container.contains(document.activeElement)&&document.activeElement!==renderer.domElement)return; const step=.07, offset=camera.position.clone().sub(controls.target), sph=new THREE.Spherical().setFromVector3(offset); if(e.key==='ArrowLeft')sph.theta-=step;else if(e.key==='ArrowRight')sph.theta+=step;else if(e.key==='ArrowUp')sph.phi=clamp(sph.phi-step,.05,Math.PI-.05);else if(e.key==='ArrowDown')sph.phi=clamp(sph.phi+step,.05,Math.PI-.05);else if(e.key==='+'||e.key==='='){e.preventDefault();zoom(1.2);return;}else if(e.key==='-'){e.preventDefault();zoom(1/1.2);return;}else if(e.key==='Home'){e.preventDefault();fit();return;}else return; e.preventDefault(); camera.position.copy(controls.target).add(new THREE.Vector3().setFromSpherical(sph));controls.update();requestRender(); }
    renderer.domElement.tabIndex=0; renderer.domElement.addEventListener('keydown',keydown);
    function setActive(v){active=!!v;if(!active){if(raf)global.cancelAnimationFrame(raf);raf=0;tooltip.hidden=true;}else requestRender();}
    function dispose(){if(disposed)return;disposed=true;if(raf)global.cancelAnimationFrame(raf);if(ro)ro.disconnect();else global.removeEventListener('resize',resize);controls.dispose();clearGeometry();pointMat.dispose();lineMat.dispose();renderer.domElement.removeEventListener('pointermove',onPointer);container.removeChild(renderer.domElement);if(labels.parentNode)labels.parentNode.removeChild(labels);if(tooltip.parentNode)tooltip.parentNode.removeChild(tooltip);renderer.dispose();}
    function info(){return{renderer:'WebGL2',engine:'three.js',revision:THREE.REVISION,points:pointMeta.length,edges:lines?lines.geometry.attributes.position.count/2:0,depthRange:renderer.domElement.dataset.depthSpan,camera:renderer.domElement.dataset.camera};}
    return{setData,setActive,fit,zoom,setAutoRotate,setLabels,select,dispose,info};
  }
  global.MemorySpace={create};
})(window);









