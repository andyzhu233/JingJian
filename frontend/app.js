import {createAdmin} from './admin.js'
const $=s=>document.querySelector(s), dialog=$('dialog'), body=$('#body'), form=$('#editor')
const modes={id_photo:'智能证件照',virtual_tryon:'虚拟试穿',portrait:'AI 写真'}
const names={standard:'标准证件照',transparent:'透明底 PNG',print_layout:'六寸排版',portrait:'AI 写真',tryon:'虚拟试穿',mock_preview:'模拟预览'}
const states={running:'制作中',queued:'等待处理',succeeded:'制作完成',failed:'制作失败',cancelled:'已取消',unknown:'待核对'}
const styles=['商务精英','复古胶片','时尚杂志','新中式']
const esc=s=>String(s).replace(/[<>&"']/g,c=>`&#${c.charCodeAt()};`)
const url=(type,id)=>`/api/v1/${type}/${id}/file`
let session={},templates=[],caps={},route,person,timer,rev=0,pending
function note(msg){
 if(dialog.open){$('#error').textContent=msg;return}
 $('#toast').textContent=msg
 $('#toast').hidden=false
 clearTimeout(timer)
 timer=setTimeout(()=>$('#toast').hidden=true,4000)
}
function show(title,content,large=false){
 dialog.classList.remove('profile')
 $('#title').textContent=title
 $('#error').textContent=''
 body.innerHTML=content
 dialog.classList.toggle('large',large)
 if(!dialog.open)dialog.showModal()
 dialog.scrollTop=0
}
$('#close').onclick=()=>dialog.close()
// 任务跟随当前账号，不依赖进度弹窗是否打开。
const tracking=new Map()
const notices=[]
const busy=job=>['queued','running'].includes(job.status)
const storageKey=()=> 'jingjian.jobs.'+session.user.id
let noticeTimer
function remember(){
 try{sessionStorage.setItem(storageKey(),JSON.stringify([...tracking.keys()]))}catch{}
}
function displayNotice(){
 if(!notices.length || dialog.open || document.hidden || !$('#completion').hidden)return
 const job=notices.shift()
 const box=$('#completion')
 box.querySelector('span').textContent=modes[job.type]+'制作完成'+(job.mock?'（模拟）':'')
 box.hidden=false
 function dismiss(){
  clearTimeout(noticeTimer)
  box.hidden=true
  displayNotice()
 }
 box.querySelector('.view').onclick=()=>{progress(job);dismiss()}
 box.querySelector('.dismiss').onclick=dismiss
 noticeTimer=setTimeout(dismiss,8000)
}
dialog.addEventListener('close',displayNotice)
document.addEventListener('visibilitychange',displayNotice)
function track(id,delay=2000){
 if(tracking.has(id))return
 const entry={start:Date.now()}
 tracking.set(id,entry)
 remember()
 async function check(){
  let job
  try{job=await api('jobs/'+encodeURIComponent(id))}
  catch(err){
   if(tracking.get(id)!==entry)return
   if(err.status===404){tracking.delete(id);remember();return}
   entry.timer=setTimeout(check,10000)
   return
  }
  if(tracking.get(id)!==entry)return
  const open=dialog.open && $('dialog .job-progress')?.dataset.job===id
  if(busy(job)){
   if(open)$('#title').textContent=modes[job.type]+' · '+states[job.status]
   entry.timer=setTimeout(check,Date.now()-entry.start<30000?2000:5000)
   return
  }
  tracking.delete(id)
  remember()
  if(open)progress(job)
  if(dialog.open && dialog.classList.contains('profile'))loadProfile()
  if(job.status==='succeeded' && (!open || document.hidden)){
   notices.push(job)
   displayNotice()
  }
  if(route==='jobs'||(route==='works'&&job.status==='succeeded'))list(route,libraryPage)
 }
 entry.timer=setTimeout(check,delay)
}
function resetTracking(){
 for(const item of tracking.values())clearTimeout(item.timer)
 tracking.clear()
 notices.length=0
 clearTimeout(noticeTimer)
 $('#completion').hidden=true
}
async function resumeTracking(){
 const owner=session.user
 let ids=[]
 try{ids=JSON.parse(sessionStorage.getItem(storageKey())||'[]')}catch{}
 if(Array.isArray(ids))for(const id of ids)track(id,0)
 const data=await api('jobs?page_size=100')
 if(session.user===owner)for(const job of data.items)if(busy(job))track(job.id)
}
$('#guide').onclick=()=>show('使用指南',`<h4>选择照片</h4><p>注册或登录后上传有权使用的照片。建议使用光线均匀、头顶留白、双肩完整的正面单人照。</p><h4>开始创作</h4><p>证件照可换底色和尺寸。试穿可选上装或上传服装图片。写真可选择风格或描述画面。标注模拟的功能只返回原图预览。</p><h4>查看成片</h4><p>在「我的作品」下载成片、查看制作记录，或另存至照片库继续使用。</p>`)
window.onunhandledrejection=e=>note(e.reason.message||'操作失败，请稍后重试')
async function api(path,data,key,method=data?'POST':'GET'){
 const headers={}
 if(method!=='GET')headers['X-CSRF-Token']=session.csrf_token
 if(key)headers['Idempotency-Key']=key
 if(data && !(data instanceof FormData)){
   headers['Content-Type']='application/json'
   data=JSON.stringify(data)
 }
 const r=await fetch('/api/v1/'+path,{method,body:data,headers,credentials:'same-origin'})
 if(r.status===204)return
 const res=await r.json()
 if(!r.ok){
   if(['INVALID_CSRF','UNAUTHENTICATED'].includes(res.error?.code)){dialog.close();await restore()}
   throw Object.assign(Error(res.error?.message||'连接失败'),{
    status:r.status,code:res.error?.code,retryAfter:res.error?.retry_after
   })
 }
 return res
}
// All tabs on this origin share the login cookie. Never keep the old photo grid
// on screen while waiting for the replacement session.
const sessionEvents=typeof BroadcastChannel==='function'?new BroadcastChannel('jingjian.session'):null
let sessionRevision=0
const admin=createAdmin({
 root:$('#adminPanel'), api, dialog, show, note, esc, login,
 changed:async()=>{
  sessionEvents?.postMessage('services')
  await refreshServices()
 }
})
async function catalogData(){
 const data=await api('templates?page_size=100')
 for(let i=2;i<=Math.ceil(data.total/100);i++){
  const more=await api('templates?page_size=100&page='+i)
  data.items.push(...more.items)
 }
 return data
}
async function refreshServices(){
 const owner=session.user
 if(!owner)return
 const data=await catalogData()
 if(owner!==session.user)return
 const changed=JSON.stringify(templates)!==JSON.stringify(data.items)
 templates=data.items
 caps=data.capabilities
 if(changed&&route!=='admin')render()
 else if(Object.hasOwn(modes,route))showService(caps[route])
}
sessionEvents?.addEventListener('message',event=>{
 if(event.data==='services'){
  refreshServices().catch(()=>note('请刷新页面查看服务状态'))
  if(route==='admin')admin.refresh()
  return
 }
 restore().catch(()=>note('登录状态已改变，请刷新后重试'))
})
async function restore(next){
 const current=++sessionRevision
 rev++
 resetTracking()
 admin.clear()
 session={}
 pending=null
 selectPhoto(null)
 dialog.close()
 body.replaceChildren()
 $('#items').replaceChildren()
 $('#settings').replaceChildren()
 $('#toast').hidden=true
 $('#account').classList.remove('signed-in')
 $('#account').textContent='登录 / 注册'
 templates=[]
 caps={}
 const restored=next||await api('auth/session')
 if(current!==sessionRevision)return
 session=restored
 if(next)sessionEvents?.postMessage('changed')
 $('#account').classList.toggle('signed-in',!!session.user)
 $('#account').innerHTML=session.user?avatar(session.user)+`<span>${esc(session.user.username)}</span><svg viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>`:'登录 / 注册'
 if(session.user){
   const data=await catalogData()
   if(current!==sessionRevision)return
   templates=data.items
   caps=data.capabilities
   resumeTracking().catch(()=>note('暂时无法读取制作记录'))
 }
 render()
}
// Cookies are invalidated server-side at suspension. Clear cached previews in idle tabs too.
let checkingSession=false
async function checkSession(){
 if(!session.user||checkingSession||document.hidden)return
 const current=sessionRevision,owner=session.user
 checkingSession=true
 try{
  const data=await api('auth/session')
  if(current!==sessionRevision)return
  if(data.user?.id!==owner.id||data.csrf_token!==session.csrf_token){
   await restore(data)
   if(!data.user)note('登录已失效，请重新登录')
  }
 }catch{ /* A temporary connection error is not a logout. */ }
 finally{checkingSession=false}
}
setInterval(checkSession,5000)
document.addEventListener('visibilitychange',checkSession)
window.addEventListener('focus',checkSession)
const blockedUntil=new Map()
let loginClock
dialog.addEventListener('close',()=>clearInterval(loginClock))
function login(register=false){
 clearInterval(loginClock)
 show(register?'注册镜间账号':'登录镜间',`<form id="auth"><label>用户名<input required name="username" maxlength="80" autocomplete="username"></label>
 <label>密码<input required type="password" name="password" minlength="${register?8:1}" maxlength="256" autocomplete="${register?'new':'current-password'}" placeholder="${register?'至少 8 个字符':'请输入密码'}"></label>
 <button class="primary wide">${register?'创建账号':'登录'}</button></form><button id="switch" class="wide link">${register?'已有账号，去登录':'没有账号？立即注册'}</button>`)
 $('#switch').onclick=()=>login(!register)
 $('#auth input').focus()
 const credentials=$('#auth'),username=credentials.elements.username,submit=credentials.querySelector('button')
 let sending=false,counting=false
 function updateDelay(){
  const until=blockedUntil.get(username.value.trim())||0
  const seconds=register?0:Math.max(0,Math.ceil((until-Date.now())/1000))
  submit.disabled=sending||seconds>0
  if(seconds>0){
   counting=true
   submit.textContent=Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0')+' 后可登录'
   $('#error').textContent='连续登录失败次数过多，暂时限制此账号登录。'+(seconds>=60?'约 '+Math.ceil(seconds/60)+' 分钟后可重试。':'请在倒计时结束后重试。')
  }else if(counting){
   counting=false;submit.textContent='登录';$('#error').textContent=''
  }
 }
 username.oninput=()=>{$('#error').textContent='';updateDelay()}
 loginClock=setInterval(()=>{if(credentials.isConnected)updateDelay();else clearInterval(loginClock)},1000)
 credentials.onsubmit=async e=>{
   e.preventDefault()
   if(sending||submit.disabled)return
   const fields=Object.fromEntries(new FormData(e.target))
   sending=submit.disabled=true
   try{
     fields.username=fields.username.trim()
     const data=await api(register?'auth/register':'auth/login',fields)
     blockedUntil.delete(fields.username)
     dialog.close()
     await restore(data)
   }catch(err){
    if(err.code==='LOGIN_LIMITED')blockedUntil.set(fields.username,Date.now()+1000*err.retryAfter)
    if(credentials.isConnected)note(err.message)
   }finally{sending=false;if(credentials.isConnected)updateDelay()}
 }
}
function avatar(user){
 const initial=Array.from(user.username)[0].toUpperCase()
 return `<b class="avatar" aria-hidden="true">${esc(initial)}</b>`
}
const profileStats=[['photos','照片库'],['works','作品库'],['jobs','制作记录']]
function openProfile(){
 const user=session.user
 if(!user)return login()
 show('个人中心',`
  <div class="profile-cover">
   <div class="profile-name">${avatar(user)}<div><strong>${esc(user.username)}</strong>
    <small><svg><use href="#camera"/></svg>${user.is_admin?'管理员':'镜间用户'}</small></div></div>
  </div>
  <div class="profile-content">
   <div class="stats">${profileStats.map(([key,name])=>`<a href="#${key}"><b data-total="${key}">—</b>${name}</a>`).join('')}</div>
   <div class="recent-title"><strong>最近作品</strong><a href="#works">查看全部</a></div>
   <div class="recent" aria-live="polite"><small>正在加载作品…</small></div>
   <div class="profile-tools">
    <a class="primary" href="#id_photo"><svg><use href="#magic"/></svg>开始创作</a>
    <a class="outline" href="#styles"><svg><use href="#picture"/></svg>浏览风格</a>
   </div>
   ${user.is_admin?'<a id="adminEntry" href="#admin"><svg><use href="#camera"/></svg>管理后台<svg viewBox="0 0 24 24"><path d="m9 5 7 7-7 7"/></svg></a>':''}
   <div class="profile-footer">
    <button id="profile-help"><svg><use href="#help"/></svg>使用指南</button>
    <button id="logout"><svg viewBox="0 0 24 24"><path d="M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5M9 12h12m-4-4 4 4-4 4"/></svg>退出登录</button>
   </div>
  </div>`)
 dialog.classList.add('profile')
 body.querySelectorAll('a').forEach(a=>a.onclick=()=>dialog.close())
 $('#profile-help').onclick=()=>$('#guide').click()
 $('#logout').onclick=async e=>{
  const btn=e.currentTarget
  btn.disabled=true
  try{
   const data=await api('auth/logout',{})
   dialog.close()
   body.replaceChildren()
   location.hash='home'
   await restore(data)
  }finally{btn.disabled=false}
 }
 loadProfile()
}
$('#account').onclick=openProfile

async function loadProfile(){
 const recent=$('.recent')
 const owner=session.user
 const results=await Promise.allSettled(profileStats.map(([key])=>api(key+'?page_size='+(key==='works'?4:1))))
 if(!recent.isConnected||owner!==session.user||!dialog.open)return
 results.forEach((res,i)=>{
  if(res.status==='fulfilled')$(`[data-total="${profileStats[i][0]}"]`).textContent=res.value.total.toLocaleString()
 })
 if(results.some(r=>r.status==='rejected')){
  recent.innerHTML='<button class="link">部分内容加载失败，点击重试</button>'
  recent.querySelector('button').onclick=loadProfile
  return
 }
 const works=results[1].value.items
 if(!works.length){
  recent.innerHTML='<div class="first-work"><svg><use href="#camera"/></svg><span>还没有作品，来拍第一张吧</span></div>'
  return
 }
 recent.innerHTML=works.map(w=>`<button class="thumb"><img src="${url('works',w.id)}" alt="${esc(names[w.kind]||'作品')}"></button>`).join('')
 recent.querySelectorAll('button').forEach((btn,i)=>btn.onclick=()=>detail('works',works[i],openProfile))
}
function render(){
 rev++
 route=location.hash.slice(1).split('/')[0]
 const studio=Object.hasOwn(modes,route),library=['works','photos','jobs'].includes(route)
 const management=route==='admin'
 if(!studio&&!library&&!management&&route!=='styles')route='home'
 $('#homePage').hidden=route!=='home'
 $('#studio').hidden=!studio
 $('#library').hidden=!library
 $('#stylesPage').hidden=studio||library||management
 if(management)admin.open(session.user,location.hash.split('/')[1])
 else admin.clear()
 $('#all').hidden=route==='styles'
 document.querySelectorAll('nav a,.tabs a').forEach(a=>{
   const active=a.closest('nav')?(studio?'id_photo':library?'works':route):route
   a.classList.toggle('active',a.hash==='#'+active)
 })
 const examples=styles.map((name,i)=>`<a class="poster" href="#portrait/${i}"><i style="--x:${i%2*100}%;--y:${i>1?100:0}%"></i><strong>${name}</strong></a>`)
 const soft='<a class="poster soft" href="#portrait/soft"><strong>柔光棚拍</strong></a>'
 let cards=route==='styles'?[...examples,soft]:examples
 if(session.user){
  cards=templates.filter(t=>t.type==='portrait_style').map(t=>{
   const index=styles.findIndex(name=>t.name.startsWith(name))
   if(t.version===1&&index!==-1&&t.id==='4ca523c2-1c89-45c0-bbd3-7bcc1a33101'+index)return examples[index]
   if(t.version===1&&t.id==='4ca523c2-1c89-45c0-bbd3-7bcc1a331004')return soft
   const image=t.preview_url?`<img loading="lazy" alt="" src="${esc(t.preview_url)}">`:'<svg><use href="#magic"/></svg>'
   return `<a class="poster managed-style" href="#portrait/${esc(t.id)}">${image}<strong>${esc(t.name)}</strong></a>`
  })
  if(route==='home')cards=cards.slice(0,4)
 }
 if(route==='styles'||!cards.length)cards.push('<a class="poster custom" href="#portrait/custom"><svg><use href="#magic"/></svg>自定义写真</a>')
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
function showService(cap){
 $('#toolTitle').textContent=modes[route]
 const unavailable={
  id_photo:'本机证件照模型尚未就绪，请检查 Hivision 文件。',
  virtual_tryon:'本机 GPU 试穿服务尚未就绪，当前可以浏览上装模板。',
  portrait:'云端写真尚未启用，当前可以浏览风格。生成写真需配置阿里云百炼并开启服务。'
 }
 const warning=!session.user?'登录后可上传和制作照片':cap?.enabled===false?modes[route]+'已暂停接单，请稍后再试。':!cap?.available?unavailable[route]:cap.mock?'模拟模式 · 只返回原图预览，不运行生成模型，不产生云端费用。':''
 $('#notice').hidden=!warning
 $('#notice').textContent=warning
 $('#submit').disabled=!!session.user&&!cap?.available
 $('#submit span').textContent=$('#submit').disabled?'暂不可用':cap?.mock?'运行模拟预览':'开始制作'
}
function setup(){
 const cap=caps[route]
 showService(cap)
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
 const presets=templates.filter(t=>t.type==='id_photo')
 if(!presets.length)return
 $('#settings').insertAdjacentHTML('afterbegin',`<label>证件照模板<select id="idTemplate"><option value="">手动设置规格</option>
 ${presets.map(t=>`<option value="${esc(t.id)}">${esc(t.name)} · v${t.version}</option>`).join('')}</select></label><div class="ref" id="presetSample"></div>`)
 const preset=$('#idTemplate')
 const clearPreset=()=>{preset.value='';$('#presetSample').replaceChildren()}
 $('.options').addEventListener('change',clearPreset)
 preset.onchange=()=>{
  const t=presets.find(t=>t.id===preset.value)
  if(!t){clearPreset();$('#width').readOnly=$('#height').readOnly=false;form.elements.preset.value='2';return}
  const p=t.params
  form.elements.preset.value='2'
  $('#width').readOnly=$('#height').readOnly=false
  $('#width').value=p.width||295;$('#height').value=p.height||413
  $('#dpi').value=p.dpi||300;$('#kb').value=p.max_file_kb||''
  $('#bg').value=p.background||'#438edb'
  $('#alpha').checked=p.export_transparent??true
  $('#print').checked=p.generate_print_layout??false
  $('#presetSample').innerHTML=t.preview_url?`<img src="${esc(t.preview_url)}" alt="证件照示例"><small>规格示例</small>`:''
  mark()
 }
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
  select.value=options.find(t=>t.id===chosen)?.id||options.find(t=>prefix&&t.name.startsWith(prefix))?.id||''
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
 const apply=()=>{
  if(portrait)$('#count').value=cap?.mock?1:(options.find(t=>t.id===select.value)?.params?.n||1)
  update()
 }
 select.onchange=apply
 if(portrait)$('#count').oninput=update
 apply()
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
 }catch(err){
  if(session.user?.id===id)note(err.message)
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
 const owner=session.user
 const seq=rev,request={type:route,inputs:[{role:'person',photo_id:person.id}],params:{}}
 $('#submit').disabled=true
 try{
  if(route==='id_photo'){
   request.template_id=$('#idTemplate')?.value||null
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
  if(request.template_id)request.template_version=templates.find(t=>t.id===request.template_id)?.version
  const signature=JSON.stringify(request)
  if(pending?.signature!==signature)pending={signature,key:crypto.randomUUID()}
  const job=await api('jobs',request,pending.key)
  if(owner!==session.user)return
  pending=null
  if(busy(job))track(job.id)
  if(seq===rev)progress(job)
  else if(job.status==='succeeded'){notices.push(job);displayNotice()}
 }catch(err){
  if(owner!==session.user||seq!==rev)return
  if(err.code==='TEMPLATE_CHANGED'||(err.status===404&&request.template_id)){
   pending=null
   await refreshServices()
   note('照片或模板已变更，请重新选择后再提交。')
  }else if(err.status===404){
   pending=null
   if(person?.id===request.inputs[0].photo_id)selectPhoto(null)
   note('照片已到期或已删除，请重新选择。')
  }else note(err.message)
 }finally{if(seq===rev)$('#submit').disabled=!!session.user&&!caps[route]?.available}
}
function expiry(p){
 if(!p.expires_at)return ''
 const d=new Date(p.expires_at)
 if(!Number.isFinite(d.getTime()))return ''
 const pad=n=>String(n).padStart(2,'0')
 const due=(d.getMonth()+1)+'月'+d.getDate()+'日 '+pad(d.getHours())+':'+pad(d.getMinutes())
 return `<time class="expiry" datetime="${d.toISOString()}">${due} 到期</time>`
}
function mediaName(type,p){
 if(type==='works')return names[p.kind]||'作品'
 // Saved copies use the original work kind as their library name.
 return Object.hasOwn(names,p.name)?names[p.name]:p.name||'照片'
}
function thumbnail(type,p){
 const name=mediaName(type,p)
 return `<div><button class="thumb" data-item="${p.id}"><img loading="lazy" src="${url(type,p.id)}" alt="${esc(name)}"></button><span class="caption">${esc(name)}</span>${p.width?`<small>${p.width} × ${p.height} px</small>`:''}${expiry(p)}</div>`
}
function progress(job){
 const waiting=busy(job)
 if(waiting)track(job.id)
 show(`${modes[job.type]} · ${states[job.status]}`,`
 ${job.template_version?`<small>本次制作使用的模板版本为 v${job.template_version}</small>`:''}
 ${job.mock?'<p class="hint">模拟任务，仅返回原图预览。</p>':''}
 ${waiting?`<p>可以关闭此弹窗，制作完成后会在站内提醒你。</p><div class="job-progress" role="progressbar" aria-labelledby="title" data-job="${esc(job.id)}"></div>`:''}
 ${job.error?`<p>${esc(job.error.message||job.error)}</p>`:''}
 ${job.status==='unknown'?'<p>请先核对云端受理情况，避免重复付费。</p>':''}
 ${job.warnings.filter(s=>!s.includes('Mock')).map(s=>`<p>${esc(s)}</p>`).join('')}
 <div class="picker">${job.works.map(w=>thumbnail('works',w)).join('')}</div>
 ${job.works.length?'<p>点击图片查看大图或下载。</p>':job.status==='succeeded'?'<p>本次作品已到期或已删除。</p>':''}
 <a href="#works" class="outline wide">查看作品库</a>`,true)
 body.querySelector('a').onclick=()=>dialog.close()
 body.querySelectorAll('[data-item]').forEach((b,i)=>b.onclick=()=>detail('works',job.works[i],()=>progress(job)))
}
function detail(type,p,back){
 const work=type==='works',name=mediaName(type,p),src=url(type,p.id)
 show(name,`<img class="preview" src="${src}" alt="照片预览"><div class="row">
 ${back?`<button id="back">${back===openProfile?'返回个人中心':'返回结果'}</button>`:''}
 <a class="primary" href="${src}" download="${esc(name)}">下载</a>
 <button class="outline" id="again">${work?'另存到照片库':'用于创作'}</button></div>
 <div class="media-info">${expiry(p)||'<small>未设置到期时间</small>'}
 <button class="danger" id="remove">删除${work?'作品':'照片'}</button></div>`,true)
 $('#remove').onclick=()=>confirmRemoval(type,p,back)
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
function confirmRemoval(type,p,back){
 const label=type==='works'?'作品':'照片'
 const keep=type==='works'?'已另存到照片库的副本会保留。':'已生成的作品会保留。'
 const owner=session.user
 show('删除这张'+label+'？',`<p>删除后无法恢复。${keep}</p>
   <div class="row"><button class="outline" id="cancelRemove">取消</button>
   <button class="primary" id="confirmRemove">确认删除</button></div>`)
 const cancel=$('#cancelRemove'),confirm=$('#confirmRemove')
 cancel.onclick=()=>{detail(type,p,back);$('#remove').focus()}
 cancel.focus()
 confirm.onclick=async()=>{
   confirm.disabled=cancel.disabled=true
   try{
     await api(type+'/'+encodeURIComponent(p.id),undefined,undefined,'DELETE')
   }catch(err){
     if(err.status!==404){
       confirm.disabled=cancel.disabled=false
       throw err
     }
   }
   if(owner!==session.user)return
   if(type==='photos'&&person?.id===p.id){selectPhoto(null);pending=null}
   if(confirm.isConnected&&dialog.open){dialog.close();note(label+'已移除')}
   if(route===type)await list(type,libraryPage)
 }
}
let libraryPage=1,libraryRequest=0
async function list(type,page=1,pick=false){
 const request=pick?null:++libraryRequest
 if(!pick)libraryPage=page
 const seq=rev
 if(pick)show('选择人物照片','',true)
 const target=pick?body:$('#items')
 target.innerHTML='<p>正在加载…</p>'
 const data=await api(`${type}?page_size=12&page=${page}`)
 if(seq!==rev||(!pick&&request!==libraryRequest)||(pick&&$('#title').textContent!=='选择人物照片'))return
 if(!data.total){
  target.innerHTML=`<div class="empty">还没有${{photos:'照片',works:'作品',jobs:'制作记录'}[type]}<a class="outline" href="#id_photo">开始创作</a></div>`
  target.querySelector('a').onclick=()=>dialog.close()
  return
 }
 const pages=Math.ceil(data.total/12)
 if(page>pages)return list(type,pages,pick)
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
