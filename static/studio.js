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
 current=u;version++;clearTimeout(timer);jobs=[];selected=null;source=null;form.reset();$('size').onchange();mode();
 if(previewUrl)URL.revokeObjectURL(previewUrl);$('original').src='/static/sample.jpg';$('caption').textContent='示例原片 · 请上传或选用演示人像';
 $('account').replaceChildren();$('entry').hidden=!!u;$('studio').hidden=!u;$('adminTab').hidden=!u?.admin;
 if(u){$('account').append(node('span',u.name),action('退出',async()=>{await post('logout');await account(null)}));tab('make');await refresh()}
}
$('auth').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));data.mode=e.submitter?.value||'login';
 try{const r=await api('auth',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});e.target.reset();await account(r.user)}catch(err){notice(err.message)}};
function mode(){
 const kind=form.elements.kind.value,cloud=kind==='cloud';
 $('idOptions').hidden=kind!=='id'; $('pairInfo').hidden=kind!=='pair'; $('cloudOptions').hidden=!cloud;

 $('generate').textContent=cloud?'生成本地棚拍照':kind==='pair'?'生成两种写真':'制作证件照';
}
form.querySelectorAll('[name=kind]').forEach(e=>e.onchange=mode);
$('size').onchange=()=>{const v=$('size').value.split(',');for(const [i,k] of ['w','h'].entries()){form.elements[k].readOnly=v[0]!=='custom';if(v.length===2)form.elements[k].value=v[i]}}
function useFile(f){if(!f)return;if(f.size>10*1024*1024){notice('照片须在 10 MB 内');return}source=f;if(previewUrl)URL.revokeObjectURL(previewUrl);previewUrl=URL.createObjectURL(f);$('original').src=previewUrl;$('caption').textContent=f.name}
$('photo').onchange=e=>useFile(e.target.files[0]);
$('sample').onclick=async()=>{const r=await fetch('/static/sample.jpg');$('photo').value='';useFile(new File([await r.blob()],'演示人像.jpg',{type:'image/jpeg'}))};
form.onsubmit=async e=>{e.preventDefault();if(!source)return notice('请上传照片或选用演示人像');$('generate').disabled=true;
 try{const data=new FormData(form);data.set('photo',source);const j=await api('jobs',{method:'POST',body:data});selected=j.id;await refresh();$('latest').scrollIntoView({behavior:'smooth',block:'start'})}catch(e){notice(e.message)}finally{$('generate').disabled=false}};
function workCard(w){const d=node('div',null,'card');const img=node('img');img.src=w.url;img.alt=w.title;d.append(node('strong',w.title),img);
 if(!w.saved)d.append(action('收藏这张',async()=>{await post('save/'+w.id);await refresh()}));
 const link=node('a','下载 JPG','download');link.href=w.url+'?download=1';d.append(link);return d}
function jobCard(j){const d=node('article',null,'job');d.append(node('h3',({id:'证件照',pair:'双风格对照',cloud:'本地 AI 棚拍照'}[j.kind])+' · '+j.state));
 d.append(node('small',new Date(j.created*1000).toLocaleString()+' · 任务 '+j.id));
 if(j.error)d.append(node('p',j.error));if(j.state==='失败'&&!j.retries)d.append(action('重试一次',async()=>{await post('retry/'+j.id);await refresh()}));
 const cards=node('div',null,'cards');j.works.forEach(w=>cards.append(workCard(w)));d.append(cards);
 d.append(action('删除本次任务及照片',async()=>{if(confirm('删除本次任务及其全部照片？')){await post('delete/'+j.id);await refresh()}},'link'));return d}
async function refresh(){
 const rev=++version;clearTimeout(timer);const list=await api('jobs');if(rev!==version||!current)return;jobs=list;
 const latest=jobs.find(j=>j.id===selected)||jobs[0];$('latest').replaceChildren(...(latest?[node('h2','最近一次制作'),jobCard(latest)]:[]));
 const saved=jobs.flatMap(j=>j.works.filter(w=>w.saved));const grid=node('div',null,'cards');saved.forEach(w=>grid.append(workCard(w)));
 $('saved').replaceChildren(saved.length?grid:node('p','这里会显示证件照和你收藏的写真。'));$('history').replaceChildren(...jobs.map(jobCard));
 const pending=jobs.some(j=>['排队中','处理中'].includes(j.state));timer=setTimeout(()=>refresh().catch(e=>notice(e.message)),pending?800:240000)
}
async function admin(){const [templates,log]=await Promise.all([api('templates'),api('monitor')]);$('templates').replaceChildren(...templates.map(t=>{
 const d=node('div',null,'adminrow');d.append(node('strong',t.title+' · '+(t.active?'已上架':'已下架')),action(t.active?'下架':'上架',async()=>{await api('templates/'+t.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({active:!t.active})});await admin()}));return d}));
 $('monitor').replaceChildren(node('p',log.states.map(s=>s.state+' '+s.n).join('　')||'暂无任务'),...log.audit.map(a=>node('p',new Date(a.created*1000).toLocaleString()+'　'+a.action)))}
api('me').then(r=>account(r.user)).catch(e=>notice(e.message));
