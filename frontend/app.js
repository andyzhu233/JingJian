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
   if(open)updateProgress(job)
   const row=document.getElementById('stage-'+id)
   if(row)row.textContent=phase(job)
   entry.timer=setTimeout(check,open&&job.type==='virtual_tryon'?1200:Date.now()-entry.start<30000?2000:5000)
   return
  }
  tracking.delete(id)
  remember()
  if(job.type==='portrait')refreshBudget()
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
   throw Object.assign(Error(res.error?.message||'连接失败'),{status:r.status})
 }
 return res
}
async function restore(next){
 resetTracking()
 session=next||await api('auth/session')
 person=pending=budget=null
 version++;budgetVersion++;uploading=submitting=false
 templates=[]
 caps={}
 $('#account').classList.toggle('signed-in',!!session.user)
 $('#account').innerHTML=session.user?avatar(session.user)+`<span>${esc(session.user.nickname||session.user.username)}</span><svg viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>`:'登录 / 注册'
 if(session.user){
   const data=await api('templates?page_size=100')
   templates=data.items
   caps=data.capabilities
   resumeTracking().catch(()=>note('暂时无法读取制作记录'))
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
function avatar(user){
 if(user.avatar)return `<img class="avatar" alt="" src="${esc(user.avatar)}">`
 const initial=Array.from(user.nickname||user.username)[0].toUpperCase()
 return `<b class="avatar" aria-hidden="true">${esc(initial)}</b>`
}
const profileStats=[['photos','照片库'],['works','作品库'],['jobs','制作记录']]
function openProfile(){
 const user=session.user
 if(!user)return login()
 show('个人中心',`
  <div class="profile-cover">
   <div class="profile-name">${avatar(user)}<div><strong>${esc(user.nickname||user.username)}</strong>
    <small><svg><use href="#camera"/></svg>${user.is_admin?'管理员':'镜间用户'}</small></div></div>
  </div>
  <div class="profile-content">
   <div class="stats">${profileStats.map(([key,name])=>`<a href="#${key}"><b data-total="${key}">—</b>${name}</a>`).join('')}</div>
   <div class="actions"><button id="profileEdit">编辑资料与密码</button>${user.is_admin?'<button id="manage">管理员后台</button>':''}</div>
   <section class="usage"><div id="usage">正在读取今日用量…</div>${user.is_admin?'<div id="official">正在同步百炼账单…</div>':''}<button id="billing">消费明细与趋势 →</button></section>
   <div class="recent-title"><strong>最近作品</strong><a href="#works">查看全部</a></div>
   <div class="recent" aria-live="polite"><small>正在加载作品…</small></div>
   <div class="profile-tools">
    <a class="primary" href="#id_photo"><svg><use href="#magic"/></svg>开始创作</a>
    <a class="outline" href="#styles"><svg><use href="#picture"/></svg>浏览风格</a>
   </div>
   <div class="profile-footer">
    <button id="profile-help"><svg><use href="#help"/></svg>使用指南</button>
    <button id="logout"><svg viewBox="0 0 24 24"><path d="M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5M9 12h12m-4-4 4 4-4 4"/></svg>退出登录</button>
   </div>
  </div>`)
 dialog.classList.add('profile')
 body.querySelectorAll('a').forEach(a=>a.onclick=()=>dialog.close())
 $('#profileEdit').onclick=editProfile
 if(user.is_admin)$('#manage').onclick=()=>adminPanel()
 $('#billing').onclick=()=>billingView()
 pollBilling()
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

function editProfile(){
 const owner=session.user
 show('编辑个人资料',`
 <form id="personal">
 <label>昵称<input name="nickname" maxlength="32" value="${esc(owner.nickname||'')}" placeholder="${esc(owner.username)}"></label>
 <label>新头像 · 5 MB 以内<input type="file" name="file" accept="image/png,image/jpeg,image/webp"></label>
 ${owner.avatar?'<label><input type="checkbox" name="clear">恢复默认头像</label>':''}
 <button class="primary">保存资料</button></form>
 <form id="security"><strong>修改密码</strong>
 <label>当前密码<input type="password" name="current" required maxlength="256" autocomplete="current-password"></label>
 <label>新密码<input type="password" name="replacement" required minlength="8" maxlength="256" placeholder="至少 8 位" autocomplete="new-password"></label>
 <button class="outline">更新密码并退出其他设备</button></form>`)
 for(const form of body.querySelectorAll('form'))form.onsubmit=async e=>{
  e.preventDefault()
  const fields=new FormData(form),button=form.querySelector('button')
  button.disabled=true
  try{
   if(form.id==='security'){
    const next=await api('auth/password',Object.fromEntries(fields))
    if(session.user!==owner)return
    session.csrf_token=next.csrf_token
   }else{
    const file=fields.get('file')
    if(file.size){
     if(fields.has('clear'))return note('请选择上传新头像或恢复默认头像其中一项')
     const upload=new FormData()
     upload.append('file',file)
     Object.assign(owner,await api('auth/avatar',upload))
     if(session.user!==owner)return
    }
    Object.assign(owner,await api('auth/profile',{nickname:fields.get('nickname'),clear_avatar:fields.has('clear')},null,'PATCH'))
    if(session.user!==owner)return
    $('#account .avatar').outerHTML=avatar(owner)
    $('#account span').textContent=owner.nickname||owner.username
   }
   if(form.isConnected&&dialog.open){dialog.close();note(form.id==='security'?'密码已更新':'个人资料已保存')}
  }finally{button.disabled=false}
 }
}
async function adminPanel(tab='health',page=1){
 const labels={health:'系统状态',users:'用户',templates:'模板',jobs:'任务'}
 show('管理员后台',`<div class="actions">${Object.entries(labels).map(([k,v])=>`<button data-tab="${k}" class="${tab===k?'primary':'outline'}">${v}</button>`).join('')}</div><div id="panel">正在加载…</div>`,true)
 const panel=$('#panel')
 body.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>adminPanel(b.dataset.tab))
 const data=await api(tab==='templates'?`templates?include_unavailable=true&page=${page}&page_size=20`:`admin/${tab}?page=${page}`)
 if(!panel.isConnected)return
 panel.replaceChildren()
 function row(label,action,path,payload,method){
  const line=document.createElement('div')
  line.className='admin-line'
  line.textContent=label
  panel.append(line)
  if(!action)return
  const b=document.createElement('button')
  b.className='outline'
  b.textContent=action
  line.append(b)
  b.onclick=async()=>{
   if(!confirm(`确定${action}？\n${label}`))return
   b.disabled=true
   try{
    await api(path,payload,null,method)
    if(tab==='templates'||tab==='health'){
     const current=await api('templates?page_size=100')
     templates=current.items
     caps=current.capabilities
     render()
    }
    if(panel.isConnected&&dialog.open)adminPanel(tab,page)
   }finally{b.disabled=false}
  }
 }
 if(tab==='health'){
  const {backend,sqlite,gpu_worker:gpu,portrait:p}=data
  row(`任务调度 · ${backend.scheduler_running?'运行中':'已停止'}`)
  row(`数据库 · ${sqlite.status==='ok'?'正常':'连接失败'}`)
  row(`试穿服务 · ${gpu.status!=='ok'?'离线':gpu.busy?'忙碌':gpu.model_loaded?'已加载':'待机'}`)
  row(`${p.model} · ${p.configured?'已配置':'未配置'} · ${p.enabled?'已开启':'已关闭'}`,p.enabled?'关闭写真':'开启写真','admin/portrait-switch',{enabled:!p.enabled},'PUT')
  return
 }
 for(const item of data.items){
  const id=encodeURIComponent(item.id)
  if(tab==='users')row(`${item.username} ${item.nickname||''} · ${item.is_admin?'管理员':item.disabled?'已停用':'正常'}`,item.is_admin?'':item.disabled?'启用账号':'停用账号',`admin/users/${id}/enabled`,{enabled:item.disabled},'PUT')
  if(tab==='templates')row(`${item.name} · ${item.available?'已上架':'已下架'}`,item.available?'下架':'上架',`admin/templates/${id}/availability`,{available:!item.available},'PATCH')
  if(tab==='jobs')row(`${item.username} · ${modes[item.type]} · ${phase(item)}\n${new Date(item.created_at).toLocaleString()}`,item.status==='queued'?'取消排队':'',`admin/jobs/${id}/cancel`,{},'POST')
 }
 if(!data.total)panel.textContent='暂无记录'
 for(const n of [page-1,page+1])if(n>0&&(n-1)*20<data.total){
  const b=document.createElement('button')
  b.textContent=n<page?'上一页':'下一页'
  b.onclick=()=>adminPanel(tab,n)
  panel.append(b)
 }
}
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
 if($('#cost'))refreshBudget()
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
 if(!portrait&&options.length){
  const ref=$('.ref')
  select.parentElement.hidden=true
  ref.className='wardrobe'
  ref.innerHTML=`<div class="wardrobe-title">选择上装<small>${options.length} 款可试穿</small></div>
   <div class="garments" role="group" aria-label="选择上装">
    ${options.map(t=>`<button type="button" data-outfit="${esc(t.id)}" title="${esc(t.name)}"><img src="${esc(t.preview_url)}" alt=""><span>${esc(t.name.split(' · ')[0])}</span></button>`).join('')}
    <button type="button" data-outfit=""><svg aria-hidden="true"><use href="#upload"/></svg><span>自己上传</span></button>
   </div>
   <button type="button" class="outfit-zoom"></button>`
  for(const btn of ref.querySelectorAll('[data-outfit]'))btn.onclick=()=>{
   select.value=btn.dataset.outfit
   update()
  }
  $('.outfit-zoom').onclick=()=>{
   const t=options.find(x=>x.id===select.value)
   if(t)show(t.name,`<img class="preview" src="${esc(t.preview_url)}" alt="${esc(t.name)}">`,true)
  }
  select.value=options.find(t=>t.name==='松绿棒球服')?.id||select.value
 }
 if(portrait&&chosen){
  const prefix=chosen==='soft'?'柔光棚拍':styles[chosen]
  select.value=options.find(t=>prefix&&t.name.startsWith(prefix))?.id||''
 }
 function update(){
  const t=options.find(x=>x.id===select.value)
  if(portrait)$('.ref').innerHTML=t?.preview_url?`<img src="${esc(t.preview_url)}" alt="参考图"><small>模板参考图</small>`:''
  if(portrait){
   $('#prompt').required=!t
   $('#prompt').placeholder=t?'可选，补充画面细节':'请描述想要的场景、服饰与光线'
   if($('#cost')){
    resetConsent()
    syncSubmit()
   }
  }else{
   for(const b of document.querySelectorAll('[data-outfit]'))b.setAttribute('aria-pressed',b.dataset.outfit===select.value)
   const zoom=$('.outfit-zoom')
   if(zoom){
    zoom.hidden=!t
    zoom.textContent=t?'查看'+t.name.split(' · ')[0]+'大图 ↗':''
   }
   $('#clothes').hidden=!!t
   $('#garment').required=!t
  }
 }
 select.onchange=update
 if(portrait){$('#count').oninput=update;$('#prompt').oninput=resetConsent}
 update()
}

let uploading=false,submitting=false,version=0,budgetVersion=0,budget
const money=n=>'¥'+(n/1e6).toFixed(4)
function resetConsent(){if($('#consent'))$('#consent').checked=false}
async function refreshBudget(){
 const ticket=++budgetVersion
 let data
 try{data=await api('jobs/budget')}catch{}
 if(ticket!==budgetVersion)return
 budget=data
 syncSubmit()
 if($('#usage'))$('#usage').textContent=data?
  `今日 API 预估 · 个人 ${money(data.personal)}，预留 ${money(data.held)}\n全站已用 ${money(data.spent)}，预留 ${money(data.reserved)}\n剩余 ${money(data.remaining)} / ${money(data.daily)}（北京 00:00 重置）`:'暂时无法读取预算'
}
const billMoney=n=>n==null?'—':'¥'+(n/1e6).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:6})
const chinaTime=iso=>new Date(iso).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})
function billingView(official=session.user.is_admin,page=1){
 show('消费明细与趋势',`<div class="actions">
 <button id="myBills" class="${official?'outline':'primary'}">个人预估</button>
 ${session.user.is_admin?`<button id="cloudBills" class="${official?'primary':'outline'}">百炼官方账单</button>`:''}
 <button id="backProfile">返回个人中心</button></div>
 <div class="usage" id="usage"></div>
 <section id="ledger" data-source="${official?'official':'personal'}" data-page="${page}">正在同步…</section>
 <small class="bill-tip">北京时间 · 每 5 秒刷新 · ${official?'账号下百炼已出账应付金额，含其他应用。出账通常延迟 2–10 分钟，可能更久。':'按任务提交日统计，趋势只含已结算预估，预留单独列示。'}</small>`,true)
 $('#backProfile').onclick=openProfile
 $('#myBills').onclick=()=>billingView(false)
 if($('#cloudBills'))$('#cloudBills').onclick=()=>billingView(true)
 pollBilling()
}
function renderBills(box,data,official){
 if(data.status==='missing'){
  box.textContent='尚未配置阿里云账单凭据，请在服务器 .env 配置只读 RAM AccessKey，保存后自动重试。'
  return
 }
 if(!data.days?.length){box.textContent='账单配置读取失败，请检查 .env';return}
 const today=data.days.at(-1)
 const warning=data.status==='error'?'账单同步失败，请检查网络、凭据和权限。仅显示已有缓存，稍后重试。':''
 const label=official?'百炼今日已出账应付':'个人今日预估'
 const total=today.amount==null?(warning?'暂不可用':'暂无匹配账单'):billMoney(today.amount)
 const sync=official&&today.synced?' · 同步于 '+chinaTime(today.synced):''
 if(box.id==='official'){
  box.textContent=`${label} ${total}${sync}${warning?' · '+warning:''}`
  return
 }
 const max=Math.max(1,...data.days.map(d=>Math.abs(d.amount||0)))
 const labels={reserved:'已预留',settled:'预估结算',released:'已释放',unknown:'待核对'}
 const pages=Math.ceil(data.total/10)
 const selected=box.querySelector('[data-selected]')?.dataset.selected||today.day
 box.innerHTML=`<div class="bill-heading">${label}<strong>${total}</strong></div>
 ${warning?`<p>${warning}</p>`:''}<small>近 7 天 · 点击柱形查看金额${sync}</small>
 <div class="bill-chart">${data.days.map(d=>`<button data-day="${esc(d.day)}" title="${esc(d.day)} ${billMoney(d.amount)}">
 <span><i class="${d.amount==null?'absent':d.amount<0?'refund':''}" style="height:${100*Math.abs(d.amount||0)/max}%"></i></span>
 ${esc(d.day.slice(5).replace('-','/'))}</button>`).join('')}</div>
 <div class="bill-day"></div>
 <div class="bill-heading">近 7 天明细<small>共 ${data.total} 条</small></div>
 ${data.items.map(item=>`<div class="bill-line"><div>${esc(item.model||'百炼')}
 <small>${official?esc(item.day)+(item.usage!=null?' · '+esc(item.usage)+esc(item.unit||''):''):chinaTime(item.created_at)+' · '+esc(labels[item.state]||item.state)+' · '+esc(item.job_id.slice(0,8))}</small></div>
 <b>${billMoney(item.held||item.amount)}</b></div>`).join('')||'<p>暂无可展示的记录</p>'}
 ${pages>1?`<div class="row"><button id="billPrev" ${data.page<=1?'disabled':''}>上一页</button>${data.page} / ${pages}<button id="billNext" ${data.page>=pages?'disabled':''}>下一页</button></div>`:''}`
 const select=day=>{
  const result=box.querySelector('.bill-day')
  result.dataset.selected=day.day
  result.textContent=day.day+' · '+(day.amount==null?'暂无数据':billMoney(day.amount))
  for(const b of box.querySelectorAll('[data-day]'))b.setAttribute('aria-pressed',b.dataset.day===day.day)
 }
 box.querySelectorAll('[data-day]').forEach((b,i)=>b.onclick=()=>select(data.days[i]))
 select(data.days.find(d=>d.day===selected)||today)
 if(pages>1){
  $('#billPrev').onclick=()=>billingView(official,data.page-1)
  $('#billNext').onclick=()=>billingView(official,data.page+1)
 }
}
async function pollBilling(){
 if(!session.user||document.hidden)return
 if(!submitting&&((route==='portrait'&&$('#cost'))||(dialog.open&&$('#usage'))))refreshBudget()
 if(!dialog.open)return
 const box=$('#ledger')||$('#official')
 if(!box||box.dataset.busy)return
 const official=box.id==='official'||box.dataset.source==='official'
 const path=official?'official?history='+(box.id==='ledger'):'personal?history=false'
 box.dataset.busy='1'
 try{
  const data=await api('billing/'+path+'&page='+(box.dataset.page||1))
  if(dialog.open&&box.isConnected)renderBills(box,data,official)
 }catch{
  if(box.isConnected)box.textContent='暂时无法同步消费明细，将自动重试。'
 }finally{delete box.dataset.busy}
}
setInterval(pollBilling,5000)
document.addEventListener('visibilitychange',pollBilling)
function syncSubmit(){
 const locked=uploading||submitting
 for(const id of ['#choose','#replace','#pick'])$(id).disabled=locked
 if(!Object.hasOwn(modes,route))return
 const cap=caps[route]
 let blocked=locked||!!session.user&&!cap?.available
 if(route==='portrait'&&$('#cost')){
  const t=templates.find(t=>t.id===$('#template').value)
  const input=cap.input_microyuan*(t?.asset_file_id?2:1),price=cap.output_microyuan
  const max=budget?Math.max(0,Math.min(6,Math.floor((Math.min(budget.per_job,budget.remaining)-input)/price))):0
  const field=$('#count'),n=+field.value,ok=Number.isInteger(n)&&n>=1&&n<=max
  field.max=max
  field.setCustomValidity(ok?'':max?`请输入 1 至 ${max} 张`:'预算暂不可用')
  $('#cost').textContent=budget?`${ok?'预计 '+money(input+price*n):'当前张数不可用'} · 单次上限 ${money(budget.per_job)} · 今日剩余 ${money(budget.remaining)} · 最多 ${max} 张`:'预算暂不可用，请刷新重试'
  blocked||=!ok
 }
 $('#submit').disabled=blocked
 $('#submit span').textContent=uploading?'正在更换照片…':submitting?'正在提交…':cap?.mock?'运行模拟预览':'开始制作'
}
function selectPhoto(p){
 person=p
 resetConsent()
 syncSubmit()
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
 if(!file||uploading||submitting)return
 const token=++version
 uploading=true
 selectPhoto(null)
 try{
  const photo=await upload(file)
  if(token===version)selectPhoto(photo)
 }finally{if(token===version){uploading=false;syncSubmit()}}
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
 syncSubmit()
 if($('#submit').disabled)return
 if(!person)return note('请先上传或选择人物照片')
 const owner=session.user
 const seq=rev,request={type:route,inputs:[{role:'person',photo_id:person.id}],params:{}}
 submitting=true
 syncSubmit()
 try{
  if(route==='id_photo'){
   request.params={width:+$('#width').value,height:+$('#height').value,dpi:+$('#dpi').value,background:$('#bg').value,max_file_kb:+$('#kb').value||null,export_transparent:$('#alpha').checked,generate_print_layout:$('#print').checked}
  }else{
   request.template_id=$('#template').value||null
   if(route==='portrait'){
    request.params.n=+$('#count').value
    const text=$('#prompt').value.trim()
    if(text)request.params.prompt=text
    if($('#consent')){
     await refreshBudget()
     if(owner!==session.user||seq!==rev||person?.id!==request.inputs[0].photo_id)return
     if(!$('#consent').checked||request.params.n!==+$('#count').value||!$('#count').checkValidity()||
        text!==$('#prompt').value.trim()||request.template_id!==($('#template').value||null))return note('请核对预算、照片和授权后重新提交')
     request.consent_version=caps.portrait.consent_version
     resetConsent()
    }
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
  if(owner!==session.user)return
  pending=null
  if(busy(job))track(job.id)
  if(seq===rev)progress(job)
  else if(job.status==='succeeded'){notices.push(job);displayNotice()}
 }finally{if(owner===session.user){submitting=false;syncSubmit();if(request.consent_version)refreshBudget()}}
}
function thumbnail(type,p){
 const name=type==='photos'?p.name:names[p.kind]||'作品'
 return `<div><button class="thumb" data-item="${p.id}"><img loading="lazy" src="${url(type,p.id)}" alt="${esc(name)}"></button><span class="caption">${esc(name)}</span>${p.width?`<small>${p.width} × ${p.height} px</small>`:''}</div>`
}
function phase(job){
 if(!busy(job))return states[job.status]
 if(job.step==='gpu_polling'&&job.sample_step){
  const total=job.params?.num_timesteps||30
  return job.sample_step>=total?`采样完成 ${total}/${total} · 正在输出`:`试穿生成 · 第 ${job.sample_step} / ${total} 步`
 }
 return ({queued:'等待处理',preparing:'准备素材',gpu_submitting:'提交至试穿模型',gpu_polling:'等待模型采样',submitting:'提交云端',polling:'云端生成中',downloading:'下载成片'})[job.step]||states[job.status]
}
function updateProgress(job){
 $('#title').textContent=modes[job.type]+' · '+states[job.status]
 $('#phase').textContent=phase(job)
 if(job.sample_step){
  const bar=$('.job-progress'),total=job.params?.num_timesteps||30
  bar.classList.add('measured')
  bar.style.setProperty('--sample',Math.min(100,job.sample_step*100/total)+'%')
  bar.setAttribute('aria-valuemax',total)
  bar.setAttribute('aria-valuenow',job.sample_step)
 }
}
function progress(job){
 const waiting=busy(job)
 if(waiting)track(job.id)
 show(`${modes[job.type]} · ${states[job.status]}`,`
 ${job.mock?'<p class="hint">模拟任务，仅返回原图预览。</p>':''}
 ${waiting?`<p>可以关闭此弹窗，制作完成后会在站内提醒你。</p><strong id="phase" aria-live="polite"></strong><div class="job-progress" role="progressbar" aria-labelledby="title" data-job="${esc(job.id)}"></div>`:''}
 ${job.error?`<p>${esc(job.error.message||job.error)}</p>`:''}
 ${job.status==='unknown'?'<p>请先核对云端受理情况，避免重复付费。</p>':''}
 ${job.warnings.filter(s=>!s.includes('Mock')).map(s=>`<p>${esc(s)}</p>`).join('')}
 <div class="picker">${job.works.map(w=>thumbnail('works',w)).join('')}</div>
 ${job.works.length?'<p>点击图片查看大图或下载。</p>':''}
 <a href="#works" class="outline wide">查看作品库</a>`,true)
 if(waiting)updateProgress(job)
 body.querySelector('a').onclick=()=>dialog.close()
 body.querySelectorAll('[data-item]').forEach((b,i)=>b.onclick=()=>detail('works',job.works[i],()=>progress(job)))
}
function detail(type,p,back){
 const work=type==='works',name=work?names[p.kind]||'作品':p.name,src=url(type,p.id)
 show(name,`<img class="preview" src="${src}" alt="照片预览"><div class="row">
 ${back?`<button id="back">${back===openProfile?'返回个人中心':'返回结果'}</button>`:''}
 <a class="primary" href="${src}" download="${esc(name)}">下载</a>
 <button class="outline" id="again">${work?'另存到照片库':'用于创作'}</button></div>
 <div class="actions">${work?'<button id="compare">原图与成片对比</button>':''}<button class="remove" id="remove">删除${work?'作品':'照片'}</button></div>`,true)
 if(back)$('#back').onclick=back
 $('#remove').onclick=async e=>{
  if(!confirm('确定从库中删除这张'+(work?'作品':'照片')+'？操作无法撤销，其他任务引用的文件会保留。'))return
  const button=e.currentTarget
  button.disabled=true
  try{
   await api(type+'/'+p.id,undefined,null,'DELETE')
   if(!work&&person?.id===p.id)selectPhoto(null)
   if(button.isConnected)dialog.close()
   if(['jobs',type].includes(route))await list(route,libraryPage)
   note('已从库中删除')
  }finally{button.disabled=false}
 }
 if(work)$('#compare').onclick=async e=>{
  const button=e.currentTarget
  const original=await api(`works/${p.id}/source`)
  if(!button.isConnected||!dialog.open)return
  if(!original.photo_id)return note('照片库中已没有对应原图')
  show('原图与成片对比',`<div class="comparison"><div>原图<img src="${url('photos',original.photo_id)}" alt="原图"></div><div>成片<img src="${src}" alt="成片"></div></div><button class="outline wide" id="return">返回作品</button>`,true)
  $('#return').onclick=()=>detail(type,p,back)
 }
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
 if(!data.items.length&&page>1)return list(type,page-1,pick)
 if(!data.total){
  target.innerHTML=`<div class="empty">还没有${{photos:'照片',works:'作品',jobs:'制作记录'}[type]}<a class="outline" href="#id_photo">开始创作</a></div>`
  target.querySelector('a').onclick=()=>dialog.close()
  return
 }
 const pages=Math.ceil(data.total/12)
 target.innerHTML=`<div class="${type==='jobs'?'':'gallery'}">${data.items.map(p=>type==='jobs'?
 `<button class="record" data-item="${p.id}">${modes[p.type]}${p.mock?' · 模拟':''}<small>${new Date(p.created_at).toLocaleString()}</small><span id="stage-${p.id}">${phase(p)}</span></button>`:thumbnail(type,p)).join('')}</div>
 ${pages>1?`<div class="row pagination"><button id="prev" ${page===1?'disabled':''}>上一页</button>${page} / ${pages}<button id="next" ${page===pages?'disabled':''}>下一页</button></div>`:''}`
 target.querySelectorAll('[data-item]').forEach((b,i)=>b.onclick=async()=>{
  const item=data.items[i]
  if(pick){if(!uploading&&!submitting)selectPhoto(item);dialog.close()}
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
