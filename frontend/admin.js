import {actions,actionText,badge,blank,cleanupCard,icon,number,outcome,outcomes,
        serviceBadge,services,size,sources,summary,time} from './admin-view.js'

import {createTemplateManager} from './template-manager.js'
const tabs={overview:'数据概览',users:'用户列表',templates:'模板管理',cleanup:'照片清理',settings:'服务设置',audit:'操作日志'}
const tabURL=key=>'#admin'+(key==='overview'?'':'/'+key)

function table(headers,rows,emptyText){
 if(!rows.length)return blank(emptyText)
 return `<table class="mgr-table"><thead><tr>${headers.map(h=>`<th scope="col">${h}</th>`).join('')}</tr></thead>
 <tbody>${rows.map(row=>`<tr>${row.map((cell,i)=>`<td data-label="${headers[i]}">${cell}</td>`).join('')}</tr>`).join('')}</tbody></table>`
}
function pages(data){
 const count=Math.ceil(data.total/data.page_size)
 return `<div class="mgr-pages"><small>共 ${number(data.total)} 条</small>
  ${count>1?`<div><button data-page="${data.page-1}" ${data.page===1?'disabled':''}>上一页</button>
  <span>${data.page} / ${count}</span>
  <button data-page="${data.page+1}" ${data.page>=count?'disabled':''}>下一页</button></div>`:''}</div>`
}
function options(dict,selected){
 return Object.entries(dict).map(([key,name])=>`<option value="${key}" ${selected===key?'selected':''}>${name}</option>`).join('')
}
function cleanupPage(data,runs){
 const c=data.cleanup
 return `<div class="mgr-columns">
  ${cleanupCard(c,true)}
  <section class="mgr-box mgr-rules"><div class="mgr-title"><h3>清理规则</h3>${badge('有效照片受保护','good')}</div>
   <p>「即将到期」统计未来 24 小时内到期的照片和作品。到期后立即停止访问。</p>
   <p>另存的副本或进行中的任务仍在使用的文件会保留。删除失败会自动重试。</p>
   <div class="mgr-health-counts"><span>待重试 <b>${number(c.failed)}</b></span><span>超过 24 小时 <b>${number(c.overdue_24h)}</b></span></div>
  </section>
 </div>
 <section class="mgr-box mgr-history"><h3>清理记录</h3>
  <p class="mgr-help">到期数按照片和作品计。已清理数按处理完成的文件计，同一文件只算一次，包含此前已不存在的文件。</p>
  ${table(['检查时间','触发方式','执行状态','到期','已清理','占用','失败'],
    runs.items.map(r=>[time(r.finished_at||r.started_at,'full'),sources[r.source],outcome(r.outcome),
     number(r.expired),number(r.removed),number(r.held),number(r.failed)]),'尚无清理记录')}
  ${pages(runs)}
 </section>`
}
function settingsPage(health){
 return `<div class="mgr-settings">
  <section class="mgr-box"><h3>制作服务</h3>
   <p class="mgr-help">接单开关控制用户能否提交新任务。打开后仍需对应的模型或云端配置。</p>
   ${services(health).map(s=>`<div class="mgr-setting">
    <div class="mgr-emblem">${icon(s.glyph)}</div>
    <div class="mgr-setting-info"><strong>${s.label}</strong><small>${s.description}</small></div>
    ${serviceBadge(s)}
    ${s.key?`<button role="switch" data-service="${s.key}" aria-checked="${s.enabled}" aria-label="${s.label}接单">
      <span>${s.enabled?'允许接单':'已暂停'}</span><i></i></button>`:'<small>本机服务</small>'}
   </div>`).join('')}
  </section>
  <section class="mgr-box mgr-system"><h3>系统状态</h3>
   <div class="mgr-service">${icon('switch')}任务调度${health.backend.scheduler_running?badge('运行中','good'):badge('未运行','danger')}</div>
   <div class="mgr-service">${icon('disk')}数据库${health.sqlite.status==='ok'?badge('正常','good'):badge('不可用','danger')}</div>
   <div class="mgr-service">${icon('shirt')}试穿服务${health.gpu_worker.status==='ok'?badge('已连接','good'):badge(health.gpu_worker.status==='unconfigured'?'未配置':'未连接')}</div>
   <div class="mgr-service">${icon('magic')}百炼凭据${health.portrait.configured?badge('已配置','good'):badge('未配置')}</div>
  </section>
 </div>`
}

export function createAdmin({root,api,dialog,show,note,esc,login,changed}){
 let tab,owner,revision=0,page=1,search='',action='',result='',timer,writing=false
 const local=sel=>root.querySelector(sel)
 const catalog=createTemplateManager({root,api,dialog,show,note,esc,confirm,pages,time,
  isActive:()=>tab==='templates'&&!!owner,
  reset:()=>{page=1;return refresh()},
  saved:async()=>{page=1;await changed();await refresh()}
 })
 function clear(){
  ++revision
  clearTimeout(timer)
  tab=owner=null
  root.hidden=true
  root.replaceChildren()
 }
 function open(user,section){
  clear()
  root.hidden=false
  if(!user?.is_admin){
   root.innerHTML=`<div class="empty">${icon('lock')}<strong>${user?'此账号没有管理权限':'请使用管理员账号登录'}</strong>
    ${user?'<a class="outline" href="#home">返回首页</a>':'<button id="mgrLogin" class="primary">管理员登录</button>'}</div>`
   if(!user)local('#mgrLogin').onclick=()=>login()
   return
  }
  owner=user
  catalog.resetFilters()
  tab=Object.hasOwn(tabs,section)?section:'overview'
  page=1
  search=action=result=''
  root.innerHTML=`<div class="mgr-head"><h2>管理后台 <em>Studio Admin</em></h2>
     <div><small id="mgrTime"></small>
      <a id="mgrPerformance" href="/api/v1/admin/performance" rel="noopener" target="_blank" title="新窗口打开本机并发实测报告">压测报告${icon('arrow')}</a>
      <button id="mgrRefresh" title="刷新当前页面">${icon('refresh')}刷新</button></div></div>
   <div class="mgr-tabs" role="navigation" aria-label="后台导航">${Object.entries(tabs).map(([key,title])=>
    `<a href="${tabURL(key)}" ${key===tab?'aria-current="page"':''}>${title}</a>`).join('')}</div>
   <div id="mgrContent" aria-busy="true"><div class="mgr-empty" role="status">正在读取数据…</div></div>`
  local('#mgrRefresh').onclick=refresh
  refresh()
 }
 function usersPage(data){
  return `<section class="mgr-box"><div class="mgr-title"><h3>用户列表</h3>
   <form id="mgrFind"><input type="search" aria-label="查找用户" placeholder="按用户名查找" maxlength="80" value="${esc(search)}">
   <button class="primary">查找</button>${search?'<button type="button" class="outline" id="mgrReset">全部</button>':''}</form></div>
   <p class="mgr-help">禁用后会撤销该用户的全部登录会话。照片和作品仍按原期限保留，解禁后需要重新登录。</p>
   ${table(['用户名','状态','注册时间','累计制作','有效照片','有效作品','图片占用','账号操作'],
     data.items.map((u,i)=>[`<strong>${esc(u.username)}</strong>`,badge(u.enabled?'正常':'已禁用',u.enabled?'good':'danger'),time(u.created_at,'full'),number(u.jobs),number(u.photos),number(u.works),size(u.storage_bytes),
       `<button class="mgr-member ${u.enabled?'block':''}" data-access="${i}">${u.enabled?'禁用':'解禁'}</button>`]),
     search?'未找到匹配的用户':'还没有普通用户注册')}${pages(data)}</section>`
 }
 function auditPage(data){
  const filters=Object.fromEntries(['succeeded','failed','pending','unknown'].map(k=>[k,outcomes[k]]))
  return `<section class="mgr-box"><div class="mgr-title"><h3>操作日志</h3>
   <div class="mgr-filters">
    <select id="mgrAction" aria-label="操作类型"><option value="">全部操作</option>${options(actions,action)}</select>
    <select id="mgrResult" aria-label="操作结果"><option value="">全部结果</option>${options(filters,result)}</select>
   </div></div>
   <p class="mgr-help">按发生时间倒序显示。自动清理结果见「照片清理」。</p>
   ${table(['操作时间','操作人','操作内容','对象','变更与原因','结果'],data.items.map(e=>{
     const state=v=>e.action==='account.status'?(v?'正常':'禁用'):e.action==='template.availability'?(v?'上架':'下架'):(v?'允许':'暂停')
     const difference=e.before_value==null?'':state(e.before_value)+' → '+state(e.after_value)
     const target=e.target_name?esc(e.target_name):e.target_id?'#'+esc(e.target_id.slice(0,8)):'—'
     const details=(difference||e.revision?'':'—')+difference+(e.revision?' v'+number(e.revision):'')+(e.reason?'<small class="mgr-reason">'+esc(e.reason)+'</small>':'')
     return [time(e.created_at,'full'),e.actor_id===owner.id?esc(owner.username):'管理员 '+esc(e.actor_id.slice(0,6)),actionText(e),target,'<span>'+details+'</span>',outcome(e.outcome)]
   }),'没有符合条件的操作')}${pages(data)}</section>`
 }

 async function refresh(){
  if(!owner)return
  const id=++revision, box=local('#mgrContent')
  clearTimeout(timer)
  local('#mgrRefresh').disabled=true
  box.setAttribute('aria-busy','true')
  const params=new URLSearchParams({page,page_size:8})
  if(search)params.set('q',search)
  if(action)params.set('action',action)
  if(result)params.set('outcome',result)
  const read=path=>api('admin/'+path)
  try{
   const queries={
    overview:['overview','health','audit?page_size=3'],users:['users?'+params],
    cleanup:['overview','cleanup/runs?'+params],settings:['health'],audit:['audit?'+params]
   }
   const payload=tab==='templates'?[await catalog.load(page)]:await Promise.all(queries[tab].map(read))
   if(id!==revision)return
   const views={overview:summary,users:usersPage,templates:catalog.view,cleanup:cleanupPage,settings:settingsPage,audit:auditPage}
   box.innerHTML=views[tab](...payload)
   local('#mgrTime').textContent='更新于 '+time(payload[0].as_of||new Date(),'clock')
   bind(payload)
   if(payload[0].cleanup?.running)timer=setTimeout(refresh,1800)
  }catch(err){
   if(id!==revision)return
   box.innerHTML=`<div class="mgr-empty" role="alert">${esc(err.message||'无法读取管理数据')}<button class="outline" id="mgrRetry">重新加载</button></div>`
   local('#mgrRetry').onclick=refresh
  }finally{
   if(id===revision){
    local('#mgrRefresh').disabled=false
    box.setAttribute('aria-busy','false')
   }
  }
 }
 function confirm(title,description,label,write,notifyServices=false,reasonRequired=false){
  if(writing)return
  const actor=owner
  show(title,`<p>${esc(description)}</p>
   ${reasonRequired?'<label>操作原因<textarea id="mgrReason" maxlength="160" required rows="2" placeholder="请简要说明原因，勿填写密码或敏感信息"></textarea></label>':''}
   <div class="row"><button id="mgrCancel" class="outline">取消</button>
   <button id="mgrConfirm" class="primary ${label==='确认禁用'?'mgr-warn':''}">${esc(label)}</button></div>`)
  const cancel=dialog.querySelector('#mgrCancel'),button=dialog.querySelector('#mgrConfirm')
  cancel.onclick=()=>dialog.close()
  const reason=dialog.querySelector('#mgrReason')
  if(reason)reason.focus()
  else cancel.focus()
  button.onclick=async()=>{
   if(writing||actor!==owner)return
   if(reason&&!reason.value.trim()){note('请填写操作原因');reason.focus();return}
   writing=cancel.disabled=button.disabled=true
   button.textContent='正在处理…'
   try{
    const feedback=await write(reason?.value.trim())
    if(owner!==actor)return
    if(dialog.open&&button.isConnected)dialog.close()
    note(feedback)
    if(notifyServices)await changed().catch(()=>note('开关已更新，请刷新创作台'))
    await refresh()
   }catch(err){
    if(actor===owner){
     note(err.message||'操作失败，请重试')
     if(button.isConnected){cancel.disabled=button.disabled=false;button.textContent=label}
     await refresh()
    }
   }finally{writing=false}
  }
 }
 function bind(payload){
  root.querySelectorAll('[data-page]').forEach(b=>b.onclick=()=>{page=Number(b.dataset.page);refresh()})
  if(tab==='templates')catalog.bind(payload[0])
  if(tab==='users'){
   root.querySelectorAll('[data-access]').forEach(b=>b.onclick=()=>{
    const member=payload[0].items[+b.dataset.access]
    const verb=member.enabled?'禁用':'解禁'
    confirm(verb+'账号？','账号「'+member.username+'」'+(member.enabled?'的所有登录会话将立即失效。此操作不会删除照片。':'将可以重新登录。旧会话不会恢复。'),
      '确认'+verb,async reason=>{
        const response=await api('admin/users/'+encodeURIComponent(member.id)+'/status',{enabled:!member.enabled,reason},undefined,'PUT')
        return response.changed?'已'+verb+'账号'+(member.enabled?'，撤销 '+response.revoked_sessions+' 个会话':''):'账号状态已更新'
      },false,true)
   })
   local('#mgrFind').onsubmit=e=>{e.preventDefault();search=local('#mgrFind input').value.trim();page=1;refresh()}
   if(local('#mgrReset'))local('#mgrReset').onclick=()=>{search='';page=1;refresh()}
  }
  if(tab==='audit'){
   local('#mgrAction').onchange=local('#mgrResult').onchange=()=>{
    action=local('#mgrAction').value;result=local('#mgrResult').value;page=1;refresh()
   }
  }
  const cleanup=local('[data-run-cleanup]')
  if(cleanup)cleanup.onclick=()=>{
   const c=payload[0].cleanup
   confirm('立即检查到期照片？',`当前有 ${c.expired_waiting} 条已到期记录，${c.pending} 个文件待处理。只清理已到期或已撤销且不再使用的文件。删除后无法恢复。`,'确认清理',async()=>{
    const r=await api('admin/cleanup/run',{confirm:'expired-only'})
    page=1
    return `已检查 · 清理 ${r.removed} 个文件，${r.held} 个占用中，${r.failed} 个待重试`
   })
  }
  if(tab==='settings'){
   for(const s of services(payload[0]).filter(s=>s.key)){
    const b=local('[data-service="'+s.key+'"]')
    b.onclick=()=>{
     const label=s.enabled?'暂停接单':'允许接单'
     confirm(s.label+' · '+label+'？',s.enabled?'暂停后，用户将无法提交新的制作任务。':'此开关只允许提交任务。缺少模型或服务配置时，仍无法生成图片。',label,async()=>{
      await api('admin/'+s.key+'-switch',{enabled:!s.enabled},undefined,'PUT')
      return s.label+'已'+label
     },true)
    }
   }
  }
 }
 return {open,clear,refresh}
}
