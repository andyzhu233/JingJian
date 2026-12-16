const $=s=>document.querySelector(s), dialog=$('dialog'), body=$('#body'), form=$('#editor')
const modes={id_photo:'智能证件照',virtual_tryon:'虚拟试穿',portrait:'AI 写真'}
const names={standard:'标准证件照',transparent:'透明底 PNG',print_layout:'六寸排版',portrait:'AI 写真',tryon:'虚拟试穿',mock_preview:'模拟预览'}
const states={running:'制作中',queued:'等待处理',succeeded:'已完成',failed:'制作失败',cancelled:'已取消',unknown:'待核对'}
const styles=['商务精英','复古胶片','时尚杂志','新中式']
const esc=s=>String(s).replace(/[<>&"']/g,c=>`&#${c.charCodeAt()};`)
const url=(type,id)=>`/api/v1/${type}/${id}/file`
let session={},templates=[],caps={},route,person,timer,poll,rev=0,pending
function note(msg){
 if(dialog.open){$('#error').textContent=msg;return}
 $('#toast').textContent=msg
 $('#toast').hidden=false
 clearTimeout(timer)
 timer=setTimeout(()=>$('#toast').hidden=true,4000)
}
function show(title,content,large=false){
 clearTimeout(poll)
 $('#title').textContent=title
 $('#error').textContent=''
 body.innerHTML=content
 dialog.classList.toggle('large',large)
 if(!dialog.open)dialog.showModal()
 dialog.scrollTop=0
}
$('#close').onclick=()=>dialog.close()
dialog.onclose=()=>clearTimeout(poll)
$('#guide').onclick=()=>show('使用指南',`<h4>选择照片</h4><p>注册或登录后上传有权使用的照片。建议使用光线均匀、头顶留白、双肩完整的正面单人照。</p><h4>开始创作</h4><p>证件照可换底色和尺寸。试穿可选上装或上传服装图片。写真可选择风格或描述画面。标注模拟的功能只返回原图预览。</p><h4>查看成片</h4><p>在「我的作品」下载成片、查看制作记录，或另存至照片库继续使用。</p>`)
window.onunhandledrejection=e=>note(e.reason.message||'操作失败，请稍后重试')
async function api(path,data,key){
 const headers={}
 if(data)headers['X-CSRF-Token']=session.csrf_token
 if(key)headers['Idempotency-Key']=key
 if(data && !(data instanceof FormData)){
   headers['Content-Type']='application/json'
   data=JSON.stringify(data)
 }
 const r=await fetch('/api/v1/'+path,{method:data?'POST':'GET',body:data,headers,credentials:'same-origin'})
 const res=await r.json()
 if(!r.ok){
   if(['INVALID_CSRF','UNAUTHENTICATED'].includes(res.error?.code)){dialog.close();await restore()}
   throw Error(res.error?.message||'连接失败')
 }
 return res
}
async function restore(next){
 session=next||await api('auth/session')
 person=pending=null
 templates=[]
 caps={}
 $('#account').innerHTML=session.user?`<span>${esc(session.user.username)}</span>`:'登录 / 注册'
 if(session.user){
   const data=await api('templates?page_size=100')
   templates=data.items
   caps=data.capabilities
 }
 render()
}
function login(register=false){
 show(register?'注册镜间账号':'登录镜间',`<form id="auth"><label>用户名<input required name="username" maxlength="80" autocomplete="username"></label>
 <label>密码<input required type="password" name="password" minlength="${register?8:1}" maxlength="256" autocomplete="${register?'new':'current-password'}" placeholder="${register?'至少 8 个字符':'请输入密码'}"></label>
 <button class="primary wide">${register?'创建账号':'登录'}</button></form><button id="switch" class="wide link">${register?'已有账号，去登录':'没有账号？立即注册'}</button>`)
 $('#switch').onclick=()=>login(!register)
 $('#auth input').focus()
 $('#auth').onsubmit=async e=>{
   e.preventDefault()
   const b=e.submitter,fields=Object.fromEntries(new FormData(e.target))
   b.disabled=true
   try{
     fields.username=fields.username.trim()
     const data=await api(register?'auth/register':'auth/login',fields)
     dialog.close()
     await restore(data)
   }finally{b.disabled=false}
 }
}
$('#account').onclick=()=>{
 if(!session.user)return login()
 show(session.user.username,`<a class="outline wide" href="#photos">我的照片库</a><button class="primary wide" id="logout">退出登录</button>`)
 $('dialog a').onclick=()=>dialog.close()
 $('#logout').onclick=async()=>{
  const data=await api('auth/logout',{})
  dialog.close()
  location.hash='home'
  await restore(data)
 }
}
function render(){
 rev++
 route=location.hash.slice(1).split('/')[0]
 const studio=Object.hasOwn(modes,route),library=['works','photos','jobs'].includes(route)
 if(!studio&&!library&&route!=='styles')route='home'
 $('#home').hidden=route!=='home'
 $('#studio').hidden=!studio
 $('#library').hidden=!library
 $('#styles').hidden=studio||library
 $('#all').hidden=route==='styles'
 document.querySelectorAll('nav a,.tabs a').forEach(a=>{
   const active=a.closest('nav')?(studio?'id_photo':library?'works':route):route
   a.classList.toggle('active',a.hash==='#'+active)
 })
 const cards=styles.map((name,i)=>`<a class="poster" href="#portrait/${i}"><i style="--x:${i%2*100}%;--y:${i>1?100:0}%"></i><strong>${name}</strong></a>`)
 if(route==='styles')cards.push('<a class="poster soft" href="#portrait/soft"><strong>柔光棚拍</strong></a>','<a class="poster custom" href="#portrait/custom"><svg><use href="#magic"/></svg>自定义写真</a>')
 $('#posters').innerHTML=cards.join('')
 if(studio)setup()
 if(library){
  if(session.user)list(route)
  else{
   $('#items').innerHTML='<div class="empty"><svg><use href="#picture"/></svg>登录后查看照片、成片与制作记录<button class="primary" id="login">登录 / 注册</button></div>'
   $('#login').onclick=()=>login()
  }
 }
}
window.onhashchange=()=>{dialog.close();render();window.scrollTo(0,0)}
function setup(){
 const cap=caps[route]
 $('#toolTitle').textContent=modes[route]
 const warning=!session.user?'登录后可上传和制作照片':!cap?.available?'功能暂未启用，请检查服务配置。':cap.mock?'模拟模式 · 只返回原图预览，不运行生成模型，不产生云端费用。':''
 $('#notice').hidden=!warning
 $('#notice').textContent=warning
 $('#submit').disabled=!!session.user&&!cap?.available
 $('#submit span').textContent=cap?.mock?'运行模拟预览':'开始制作'
 if(route==='id_photo')idOptions()
 else templateOptions(cap)
 selectPhoto(person)
}
function idOptions(){
 const colors={'蓝底':'#438edb','白底':'#ffffff','红底':'#ce3437','浅蓝':'#a4d6fa','浅灰':'#dedede'}
 $('#settings').innerHTML=`<label>照片规格</label><div class="options">${['一寸','二寸','自定义'].map((s,i)=>`<label><input type="radio" name="preset" value="${i}" ${i?'':'checked'}><span>${s}</span></label>`).join('')}</div>
 <div class="fields"><label>宽度 (px)<input type="number" min="1" max="8000" required id="width" value="295" readonly></label><label>高度 (px)<input type="number" min="1" max="8000" id="height" required value="413" readonly></label></div>
 背景颜色<div class="swatches">${Object.entries(colors).map(([k,v])=>`<button type="button" title="${k}" aria-label="${k}" data-color="${v}" style="background:${v}"></button>`).join('')}<input type="color" id="bg" title="自定义颜色" value="#438edb"></div>
 <div class="fields"><label>分辨率 (DPI)<input type="number" min="1" max="1200" value="300" required id="dpi"></label><label>JPEG 上限 (KB)<input type="number" min="1" id="kb" placeholder="不限"></label></div>
 <label><input type="checkbox" checked id="alpha">同时导出透明底 PNG</label><label><input type="checkbox" id="print">生成六寸打印排版</label>`
 $('.options').onchange=()=>{
  const size=[[295,413],[413,579]][form.elements.preset.value]
  $('#width').readOnly=$('#height').readOnly=!!size
  if(size)[$('#width').value,$('#height').value]=size
  else $('#width').focus()
 }
 const mark=()=>document.querySelectorAll('[data-color]').forEach(b=>b.classList.toggle('selected',b.dataset.color===$('#bg').value))
 document.querySelectorAll('[data-color]').forEach(b=>b.onclick=()=>{$('#bg').value=b.dataset.color;mark()})
 $('#bg').oninput=mark
 mark()
}
function templateOptions(cap){
 const portrait=route==='portrait',chosen=location.hash.split('/')[1]
 const options=templates.filter(t=>t.type===(portrait?'portrait_style':'garment'))
 if(!session.user&&portrait)[...styles,'柔光棚拍'].forEach((name,i)=>options.push({name,id:String(i)}))
 $('#settings').innerHTML=`<label>${portrait?'写真风格':'选择上装'}<select id="template">${options.map(t=>`<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('')}<option value="">${portrait?'自定义写真':'上传服装图片'}</option></select></label><div class="ref"></div>`+(portrait?
 `<label>画面描述<textarea id="prompt" rows="3" maxlength="8000"></textarea></label><label>生成张数<input id="count" type="number" min="1" max="${cap?.mock?1:6}" required value="1"></label>
 ${cap?.execution==='cloud'&&cap.available?'<p id="cost"></p><label><input id="consent" type="checkbox" required>同意将所选人像、参考图及描述发送至阿里云百炼（北京）生成写真，费用由配置的账号承担。</label>':''}`:
 `<div id="clothes"><label>服装图片<input type="file" id="garment" accept="image/png,image/jpeg,image/webp"></label><label>服装图类型<select id="category"><option value="flat-lay">平铺图</option><option value="model">模特着装图</option></select></label></div>`)
 const select=$('#template')
 if(portrait&&chosen){
  const prefix=chosen==='soft'?'柔光棚拍':styles[chosen]
  select.value=options.find(t=>prefix&&t.name.startsWith(prefix))?.id||''
 }
 function update(){
  const t=options.find(x=>x.id===select.value)
  $('.ref').innerHTML=t?.preview_url?`<img src="${esc(t.preview_url)}" alt="参考图"><small>模板参考图</small>`:''
  if(portrait){
   $('#prompt').required=!t
   $('#prompt').placeholder=t?'可选，补充画面细节':'请描述想要的场景、服饰与光线'
   if($('#cost')){
    $('#cost').textContent='预计费用约 ¥'+((cap.input_microyuan*(t?.asset_file_id?2:1)+cap.output_microyuan*$('#count').value)/1e6).toFixed(4)
    $('#consent').checked=false
   }
  }else{
   $('#clothes').hidden=!!t
   $('#garment').required=!t
  }
 }
 select.onchange=update
 if(portrait)$('#count').oninput=update
 update()
}

function selectPhoto(p){
 person=p
 $('#drop').hidden=!!p
 $('#source').hidden=$('#replace').hidden=!p
 if(p)$('#source').src=url('photos',p.id)
 else $('#source').removeAttribute('src')
}
async function upload(file){
 if(file.size>20971520)throw Error('照片不能超过 20 MB')
 const data=new FormData()
 data.append('file',file)
 return api('photos',data)
}
async function choose(file){
 if(!session.user)return login()
 if(!file)return
 const id=session.user.id
 $('#replace').disabled=$('#choose').disabled=true
 try{
  const photo=await upload(file)
  if(session.user?.id===id)selectPhoto(photo)
 }finally{$('#replace').disabled=$('#choose').disabled=false}
}
$('#choose').onclick=$('#replace').onclick=()=>session.user?$('#file').click():login()
$('#file').onchange=e=>{choose(e.target.files[0]);e.target.value=''}
$('#pick').onclick=()=>session.user?list('photos',1,true):login()
const canvas=$('.canvas')
canvas.ondragover=e=>{e.preventDefault();canvas.classList.add('drag')}
canvas.ondragleave=()=>canvas.classList.remove('drag')
canvas.ondrop=e=>{e.preventDefault();canvas.ondragleave();choose(e.dataTransfer.files[0])}
form.onsubmit=async e=>{
 e.preventDefault()
 if(!session.user)return login()
 if(!person)return note('请先上传或选择人物照片')
 const seq=rev,request={type:route,inputs:[{role:'person',photo_id:person.id}],params:{}}
 $('#submit').disabled=true
 try{
  if(route==='id_photo'){
   request.params={width:+$('#width').value,height:+$('#height').value,dpi:+$('#dpi').value,background:$('#bg').value,max_file_kb:+$('#kb').value||null,export_transparent:$('#alpha').checked,generate_print_layout:$('#print').checked}
  }else{
   request.template_id=$('#template').value||null
   if(route==='portrait'){
    request.params.n=+$('#count').value
    const text=$('#prompt').value.trim()
    if(text)request.params.prompt=text
    if($('#consent')?.checked)request.consent_version=caps.portrait.consent_version
   }else if(!request.template_id){
    request.params.garment_photo_type=$('#category').value
    const garment=await upload($('#garment').files[0])
    if(seq!==rev)return
    request.inputs.push({role:'garment',photo_id:garment.id})
   }
  }
  const signature=JSON.stringify(request)
  if(pending?.signature!==signature)pending={signature,key:crypto.randomUUID()}
  const job=await api('jobs',request,pending.key)
  pending=null
  if(seq===rev)progress(job)
 }finally{if(seq===rev)$('#submit').disabled=false}
}
function thumbnail(type,p){
 const name=type==='photos'?p.name:names[p.kind]||'作品'
 return `<div><button class="thumb" data-item="${p.id}"><img loading="lazy" src="${url(type,p.id)}" alt="${esc(name)}"></button><span class="caption">${esc(name)}</span>${p.width?`<small>${p.width} × ${p.height} px</small>`:''}</div>`
}
function progress(job,start=Date.now()){
 const waiting=['queued','running'].includes(job.status)
 show(`${modes[job.type]} · ${states[job.status]}`,`
 ${job.mock?'<p class="hint">模拟任务，仅返回原图预览。</p>':''}
 ${waiting?'<p>可关闭窗口，稍后在「制作记录」查看进度。</p><progress></progress>':''}
 ${job.error?`<p>${esc(job.error.message||job.error)}</p>`:''}
 ${job.status==='unknown'?'<p>请先核对云端受理情况，避免重复付费。</p>':''}
 ${job.warnings.filter(s=>!s.includes('Mock')).map(s=>`<p>${esc(s)}</p>`).join('')}
 <div class="picker">${job.works.map(w=>thumbnail('works',w)).join('')}</div>
 ${job.works.length?'<p>点击图片查看大图或下载。</p>':''}
 <a href="#works" class="outline wide">查看作品库</a>`,true)
 body.querySelector('a').onclick=()=>dialog.close()
 body.querySelectorAll('[data-item]').forEach((b,i)=>b.onclick=()=>detail('works',job.works[i],()=>progress(job)))
 if(waiting){
  const marker=$('progress')
  poll=setTimeout(async()=>{
   const result=await api('jobs/'+job.id)
   if(dialog.open&&marker.isConnected)progress(result,start)
  },Date.now()-start<30000?2000:5000)
 }
}
function detail(type,p,back){
 const work=type==='works',name=work?names[p.kind]||'作品':p.name,src=url(type,p.id)
 show(name,`<img class="preview" src="${src}" alt="照片预览"><div class="row">
 ${back?'<button id="back">返回结果</button>':''}
 <a class="primary" href="${src}" download="${esc(name)}">下载</a>
 <button class="outline" id="again">${work?'另存到照片库':'用于创作'}</button></div>`,true)
 if(back)$('#back').onclick=back
 $('#again').onclick=async e=>{
  if(!work){
   selectPhoto(p)
   location.hash='id_photo'
   dialog.close()
   return
  }
  const b=e.currentTarget
  b.disabled=true
  try{await api('works/'+p.id+'/save-as-photo',{});b.textContent='已存入照片库'}
  catch(err){b.disabled=false;throw err}
 }
}
async function list(type,page=1,pick=false){
 const seq=rev
 if(pick)show('选择人物照片','',true)
 const target=pick?body:$('#items')
 target.innerHTML='<p>正在加载…</p>'
 const data=await api(`${type}?page_size=12&page=${page}`)
 if(seq!==rev||(pick&&$('#title').textContent!=='选择人物照片'))return
 if(!data.total){
  target.innerHTML=`<div class="empty">还没有${{photos:'照片',works:'作品',jobs:'制作记录'}[type]}<a class="outline" href="#id_photo">开始创作</a></div>`
  target.querySelector('a').onclick=()=>dialog.close()
  return
 }
 const pages=Math.ceil(data.total/12)
 target.innerHTML=`<div class="${type==='jobs'?'':'gallery'}">${data.items.map(p=>type==='jobs'?
 `<button class="record" data-item="${p.id}">${modes[p.type]}${p.mock?' · 模拟':''}<small>${new Date(p.created_at).toLocaleString()}</small>${states[p.status]}</button>`:thumbnail(type,p)).join('')}</div>
 ${pages>1?`<div class="row pagination"><button id="prev" ${page===1?'disabled':''}>上一页</button>${page} / ${pages}<button id="next" ${page===pages?'disabled':''}>下一页</button></div>`:''}`
 target.querySelectorAll('[data-item]').forEach((b,i)=>b.onclick=async()=>{
  const item=data.items[i]
  if(pick){selectPhoto(item);dialog.close()}
  else if(type==='jobs')progress(await api('jobs/'+item.id))
  else detail(type,item)
 })
 if(pages>1){
  target.querySelector('#prev').onclick=()=>list(type,page-1,pick)
  target.querySelector('#next').onclick=()=>list(type,page+1,pick)
 }
}
render()
restore().catch(()=>note('连接服务失败，请刷新页面重试'))
