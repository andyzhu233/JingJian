import {actions,actionText,badge,blank,cleanupCard,icon,number,outcome,outcomes,
        sources,summary,time} from './admin-view.js'

const tabs={overview:'数据概览',cleanup:'照片清理',audit:'操作日志'}
const legacyPanels={settings:'health',templates:'templates',users:'users',jobs:'jobs'}
const tabURL=key=>'#admin'+(key==='overview'?'':'/'+key)

function table(headers,rows,emptyText){
 if(!rows.length)return blank(emptyText)
 return `<table class="mgr-table"><thead><tr>${headers.map(h=>`<th scope="col">${h}</th>`).join('')}</tr></thead>
 <tbody>${rows.map(row=>`<tr>${row.map((cell,i)=>`<td data-label="${headers[i]}">${cell}</td>`).join('')}</tr>`).join('')}</tbody></table>`
}
export function pages(data){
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
   <div class="mgr-health-counts"><span>待重试 <b>${number(c.failed)}</b></span><span>到期满 24 小时仍待清理 <b>${number(c.overdue_24h)}</b></span><span>累计逾期后清理 <b>${number(c.late_cleaned_24h??0)}</b></span></div>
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
export function createAdmin({root,api,dialog,show,note,esc,login,openPanel}){
 let tab,owner,revision=0,page=1,action='',result='',timer,writing=false
 const local=sel=>root.querySelector(sel)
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
  tab=Object.hasOwn(tabs,section)?section:'overview'
  page=1
  action=result=''
  root.innerHTML=`<div class="mgr-head"><h2>数据与清理</h2>
     <div><small id="mgrTime"></small>
      <button id="backToPanel" class="mgr-link">管理员后台</button>
      <a id="mgrPerformance" href="/api/v1/admin/performance" rel="noopener" target="_blank" title="新窗口打开本机并发实测报告">压测报告${icon('arrow')}</a>
      <button id="mgrRefresh" title="刷新当前页面">${icon('refresh')}刷新</button></div></div>
   <div class="mgr-tabs" role="navigation" aria-label="后台导航">${Object.entries(tabs).map(([key,title])=>
    `<a href="${tabURL(key)}" ${key===tab?'aria-current="page"':''}>${title}</a>`).join('')}</div>
   <div id="mgrContent" aria-busy="true"><div class="mgr-empty" role="status">正在读取数据…</div></div>`
  local('#mgrRefresh').onclick=refresh
  local('#backToPanel').onclick=()=>openPanel()
  refresh()
  if(Object.hasOwn(legacyPanels,section)){
   history.replaceState(null,'','#admin')
   openPanel(legacyPanels[section])
  }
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
  if(action)params.set('action',action)
  if(result)params.set('outcome',result)
  const read=path=>api('admin/'+path)
  try{
   const queries={
    overview:['overview','health','audit?page_size=3'],
    cleanup:['overview','cleanup/runs?'+params],audit:['audit?'+params]
   }
   const payload=await Promise.all(queries[tab].map(read))
   if(id!==revision)return
   const views={overview:summary,cleanup:cleanupPage,audit:auditPage}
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
 function confirmCleanup(cleanup){
  if(writing)return
  const actor=owner
  show('立即检查到期照片？',`<p>当前有 ${number(cleanup.expired_waiting)} 条已到期记录，${number(cleanup.pending)} 个文件待处理。只清理已到期或已撤销且不再使用的文件。删除后无法恢复。</p>
   <div class="row"><button id="mgrCancel" class="outline">取消</button>
   <button id="mgrConfirm" class="primary">确认清理</button></div>`)
  const cancel=dialog.querySelector('#mgrCancel'),button=dialog.querySelector('#mgrConfirm')
  cancel.onclick=()=>dialog.close()
  cancel.focus()
  button.onclick=async()=>{
   if(writing||actor!==owner)return
   writing=cancel.disabled=button.disabled=true
   button.textContent='正在清理…'
   try{
    const r=await api('admin/cleanup/run',{confirm:'expired-only'})
    if(owner!==actor)return
    if(dialog.open&&button.isConnected)dialog.close()
    page=1
    note(`已检查 · 清理 ${r.removed} 个文件，${r.held} 个占用中，${r.failed} 个待重试`)
   }catch(err){
    if(actor===owner){
     note(err.message||'操作失败，请重试')
     if(button.isConnected){cancel.disabled=button.disabled=false;button.textContent='确认清理'}
    }
   }finally{
    writing=false
    if(owner===actor)await refresh()
   }
  }
 }
 function bind(payload){
  root.querySelectorAll('[data-page]').forEach(b=>b.onclick=()=>{page=Number(b.dataset.page);refresh()})
  if(tab==='audit'){
   local('#mgrAction').onchange=local('#mgrResult').onchange=()=>{
    action=local('#mgrAction').value;result=local('#mgrResult').value;page=1;refresh()
   }
  }
  const cleanup=local('[data-run-cleanup]')
  if(cleanup)cleanup.onclick=()=>confirmCleanup(payload[0].cleanup)
 }
 return {open,clear,refresh}
}
