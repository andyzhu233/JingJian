const $=id=>document.getElementById(id);
let current=null, source=null, previewUrl=null, selected=null, timer=null, jobs=[], version=0;
const form=$('create');
function node(tag,text,cls){const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e}
function notice(msg){$('notice').textContent=msg;$('notice').hidden=!msg;if(msg){clearTimeout(notice.timer);notice.timer=setTimeout(()=>notice(''),5500)}}
async function api(path,options={}){
 const r=await fetch('/api/'+path,{...options,headers:{'X-Studio':'1',...options.headers}});
 const data=await r.json();if(!r.ok)throw Error(data.error||'操作失败');return data
}
function action(label,fn,cls='secondary'){const b=node('button',label,cls);b.onclick=async()=>{b.disabled=true;try{await fn()}catch(e){notice(e.message)}finally{b.disabled=false}};return b}
const post=path=>api(path,{method:'POST'});
function tab(name){for(const section of ['make','library','manage'])$(section).hidden=section!==name;
 document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-current',b.dataset.tab===name));
 if(name==='manage')admin().catch(e=>notice(e.message));if(name==='library')refresh().catch(e=>notice(e.message))}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
async function account(u){
 clearLightPreview();
 current=u;version++;clearTimeout(timer);jobs=[];selected=null;source=null;form.reset();$('size').onchange();mode();
 $('suitAdjust').open=false;updateSuit();
 if(previewUrl)URL.revokeObjectURL(previewUrl);$('original').src='/static/sample.jpg';$('caption').textContent='示例原片 · 请上传或选用演示人像';
 $('account').replaceChildren();$('entry').hidden=!!u;$('studio').hidden=!u;$('adminTab').hidden=!u?.admin;
 if(u){$('account').append(node('span',u.name),action('退出',async()=>{await post('logout');await account(null)}));tab('make');await refresh()}
}
$('auth').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));data.mode=e.submitter?.value||'login';
 try{const r=await api('auth',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});e.target.reset();await account(r.user)}catch(err){notice(err.message)}};
function mode(){
 const kind=form.elements.kind.value,cloud=kind==='cloud';
 $('idOptions').hidden=kind!=='id'; $('pairInfo').hidden=kind!=='pair'; $('cloudOptions').hidden=!cloud;
 $('outfits').disabled=form.elements.lighting.disabled=kind!=='id';
 updateLighting();
 $('generate').textContent=cloud?'生成本地棚拍照':kind==='pair'?'生成两种写真':'制作证件照';
}
form.querySelectorAll('[name=kind]').forEach(e=>e.onchange=mode);
const strength=$('lightingStrength'), previewButton=$('showLightingPreview');
let lightFrames=null, previewRequest=null;
function clearLightPreview(){
 previewRequest?.abort();previewRequest=null;
 lightFrames?.close();lightFrames=null;
 $('beforeLight').width=$('afterLight').width=0;
 $('lightComparison').hidden=true;
 previewButton.textContent='预览补光';previewButton.disabled=false;
 previewButton.setAttribute('aria-expanded','false');
}
function drawLightPreview(){
 if(!lightFrames)return;
 // Interpolate the same 0, 100 and 200 percent crops as the renderer.
 const size=lightFrames.height,level=strength.valueAsNumber/100,frame=level>1?1:0;
 const ctx=$('afterLight').getContext('2d');
 ctx.globalAlpha=1;
 ctx.drawImage(lightFrames,frame*size,0,size,size,0,0,size,size);
 ctx.globalAlpha=level-frame;
 ctx.drawImage(lightFrames,(frame+1)*size,0,size,size,0,0,size,size);
 $('lightCaption').textContent='当前强度 '+strength.value+'%';
}
previewButton.onclick=async()=>{
 if(lightFrames)return clearLightPreview();
 if(!source)return notice('请先上传照片或选用演示人像');
 if(!form.elements.consent.checked){form.elements.consent.focus();return notice('请先勾选照片使用授权，再预览补光')}
 const pending=previewRequest=new AbortController();
 previewButton.disabled=true;previewButton.textContent='准备预览…';
 const data=new FormData();data.set('photo',source);data.set('consent','yes');
 try{
  const response=await fetch('/api/id-light-preview',{method:'POST',body:data,headers:{'X-Studio':'1'},signal:pending.signal});
  if(!response.ok)throw Error((await response.json()).error||'无法生成预览');
  const frames=await createImageBitmap(await response.blob());
  if(pending.signal.aborted){frames.close();return}
  lightFrames=frames;
  const size=frames.height;
  for(const canvas of [$('beforeLight'),$('afterLight')])canvas.width=canvas.height=size;
  $('beforeLight').getContext('2d').drawImage(frames,0,0,size,size,0,0,size,size);
  drawLightPreview();$('lightComparison').hidden=false;
  previewButton.textContent='收起预览';previewButton.setAttribute('aria-expanded','true');
 }catch(e){
  if(!pending.signal.aborted){clearLightPreview();notice(e.message||'无法生成补光预览')}
 }finally{
  if(previewRequest===pending){previewRequest=null;previewButton.disabled=false}
 }
};
form.elements.consent.onchange=()=>{if(!form.elements.consent.checked)clearLightPreview()};
function updateLighting(){
 const lighting=form.elements.lighting;
 $('lightingAdjust').hidden=strength.disabled=$('resetLighting').disabled=lighting.disabled||lighting.value!=='auto';
 $('lightingValue').value=strength.value+'%';
 strength.setAttribute('aria-valuetext',strength.value+'%');
 if(strength.disabled)clearLightPreview();else drawLightPreview();
}
form.elements.lighting.onchange=strength.oninput=updateLighting;
$('resetLighting').onclick=()=>{
 strength.value=strength.defaultValue;
 strength.dispatchEvent(new Event('input',{bubbles:true}));
};
function updateSuit(){
 const original=form.elements.outfit.value==='original';
 $('suitNote').hidden=$('suitAdjust').hidden=original;
 $('collarY').disabled=$('outfitScale').disabled=original;
 const shift=Math.round($('collarY').valueAsNumber*100);
 $('collarValue').value=shift?(shift>0?'下移 ':'上移 ')+Math.abs(shift)+'%':'自动';
 $('scaleValue').value=Math.round($('outfitScale').valueAsNumber*100)+'%';
}
$('outfits').oninput=updateSuit;
$('resetSuit').onclick=()=>{
 for(const slider of [$('collarY'),$('outfitScale')])slider.value=slider.defaultValue;
 updateSuit();
};
$('size').onchange=()=>{const v=$('size').value.split(',');for(const [i,k] of ['w','h'].entries()){form.elements[k].readOnly=v[0]!=='custom';if(v.length===2)form.elements[k].value=v[i]}}
function useFile(f){if(!f)return;if(f.size>10*1024*1024){notice('照片须在 10 MB 内');return}clearLightPreview();source=f;if(previewUrl)URL.revokeObjectURL(previewUrl);previewUrl=URL.createObjectURL(f);$('original').src=previewUrl;$('caption').textContent=f.name}
$('photo').onchange=e=>useFile(e.target.files[0]);
$('sample').onclick=async()=>{const r=await fetch('/static/sample.jpg');$('photo').value='';useFile(new File([await r.blob()],'演示人像.jpg',{type:'image/jpeg'}))};
form.onsubmit=async e=>{e.preventDefault();if(!source)return notice('请上传照片或选用演示人像');$('generate').disabled=true;
 try{const data=new FormData(form);data.set('photo',source);const j=await api('jobs',{method:'POST',body:data});selected=j.id;await refresh();$('latest').scrollIntoView({behavior:'smooth',block:'start'})}catch(e){notice(e.message)}finally{$('generate').disabled=false}};
function workCard(w,warning){const d=node('div',null,'card');const img=node('img');img.src=w.url;img.alt=w.title;d.append(node('strong',w.title),img);
 if(warning)d.append(node('p',warning,'framing-warning'));
 if(!w.saved)d.append(action('收藏这张',async()=>{await post('save/'+w.id);await refresh()}));
 const link=node('a','下载 JPG','download');link.href=w.url+'?download=1';d.append(link);return d}
function jobCard(j){const d=node('article',null,'job');d.append(node('h3',({id:'证件照',pair:'双风格对照',cloud:'本地 AI 棚拍照'}[j.kind])+' · '+j.state));
 d.append(node('small',new Date(j.created*1000).toLocaleString()+' · 任务 '+j.id));
 if(j.error)d.append(node('p',j.error,'job-error'));if(j.state==='失败'&&!j.retries)d.append(action('重试一次',async()=>{await post('retry/'+j.id);await refresh()}));
 const cards=node('div',null,'cards');j.works.forEach(w=>cards.append(workCard(w,j.framing_warning)));d.append(cards);
 d.append(action('删除本次任务及照片',async()=>{if(confirm('删除本次任务及其全部照片？')){await post('delete/'+j.id);await refresh()}},'link'));return d}
async function refresh(){
 const rev=++version;clearTimeout(timer);const list=await api('jobs');if(rev!==version||!current)return;jobs=list;
 const latest=jobs.find(j=>j.id===selected)||jobs[0];$('latest').replaceChildren(...(latest?[node('h2','最近一次制作'),jobCard(latest)]:[]));
 const saved=jobs.flatMap(j=>j.works.filter(w=>w.saved).map(w=>workCard(w,j.framing_warning)));const grid=node('div',null,'cards');grid.append(...saved);
 $('saved').replaceChildren(saved.length?grid:node('p','这里会显示证件照和你收藏的写真。'));$('history').replaceChildren(...jobs.map(jobCard));
 const pending=jobs.some(j=>['排队中','处理中'].includes(j.state));timer=setTimeout(()=>refresh().catch(e=>notice(e.message)),pending?800:240000)
}
async function admin(){const [templates,log]=await Promise.all([api('templates'),api('monitor')]);$('templates').replaceChildren(...templates.map(t=>{
 const d=node('div',null,'adminrow');d.append(node('strong',t.title+' · '+(t.active?'已上架':'已下架')),action(t.active?'下架':'上架',async()=>{await api('templates/'+t.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({active:!t.active})});await admin()}));return d}));
 $('monitor').replaceChildren(node('p',log.states.map(s=>s.state+' '+s.n).join('　')||'暂无任务'),...log.audit.map(a=>node('p',new Date(a.created*1000).toLocaleString()+'　'+a.action)))}
api('me').then(r=>account(r.user)).catch(e=>notice(e.message));
