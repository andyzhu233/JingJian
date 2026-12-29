// The dashboard receives aggregate data only. No user media URLs are requested.
const paths={
 refresh:'M21 6v6h-6 M3 18v-6h6 M5 7a8 8 0 0 1 15.5 4.5 M3.5 12.5A8 8 0 0 0 19 17',
 arrow:'M4 12h16m-6-6 6 6-6 6',
 people:'M15 21v-2c0-3-2-5-6-5s-6 2-6 5v2 M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M17 4a3.5 3.5 0 0 1 0 7 M18 15c2 .6 3 2 3 5',
 camera:'M3 7h4l2-3h6l2 3h4v13H3z M16 13a4 4 0 1 0-8 0 4 4 0 1 0 8 0',
 check:'M21 12a9 9 0 1 1-9-9c1 0 2 .15 3 .5 M8 11l4 4 9-10',
 disk:'M3 14h18v6H3z M3 14 6 4h12l3 10 M16 17h1 M12 17h.5',
 clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l3 2',
 lock:'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3',
 photo:'M3 4h18v16H3z M3 17l5-5 4 4 3-4 6 6 M16 8h.1',
 switch:'M8 6h8a6 6 0 0 1 0 12H8A6 6 0 0 1 8 6 M18 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
 log:'M8 4h12v17H4V4h4 M9 2h6v4H9z M8 11h8 M8 15h6',
 scan:'M9 4H4v5 M4 15v5h5 M15 20h5v-5 M20 9V4h-5 M3 12h18'
}
export const icon=name=>paths[name]?`<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`:`<svg aria-hidden="true"><use href="#${name}"/></svg>`
export const number=n=>n==null?'—':Number(n).toLocaleString('zh-CN')
export function size(bytes){
 const units=['B','KB','MB','GB','TB']
 let i=0
 while(bytes>=1024&&i<units.length-1){bytes/=1024;i++}
 return Number(bytes.toFixed(2))+' '+units[i]
}
const pad=n=>String(n).padStart(2,'0')
export function time(iso,kind='stamp'){
 if(!iso)return '—'
 const d=new Date(iso)
 if(!Number.isFinite(d.valueOf()))return '—'
 const date=pad(d.getMonth()+1)+'-'+pad(d.getDate())
 const hour=pad(d.getHours())+':'+pad(d.getMinutes())
 if(kind==='clock')return hour+':'+pad(d.getSeconds())
 return (kind==='full'?d.getFullYear()+'-':'')+date+' '+hour
}
export const actions={'admin.login':'管理员登录','job.cancel':'取消排队','account.status':'账号禁用与解禁','template.create':'新建模板','template.update':'编辑模板','template.restore':'恢复模板','template.availability':'模板上下架','cleanup.run':'手动清理','tryon.switch':'虚拟试穿接单','portrait.switch':'AI 写真接单'}
export const outcomes={succeeded:'成功',failed:'失败',pending:'处理中',unknown:'待核实',running:'执行中',partial:'部分失败',interrupted:'已中断'}
export const sources={startup:'启动检查',scheduled:'定时清理',manual:'手动清理'}
export function badge(label,tone='muted'){
 return `<span class="mgr-badge ${tone}">${label}</span>`
}
export function outcome(status){
 return badge(outcomes[status]||'待核实',status==='succeeded'?'good':['failed','partial','interrupted'].includes(status)?'danger':'amber')
}
export function actionText(event){
 if(event.action==='account.status')return event.after_value?'解禁账号':'禁用账号'
 if(event.action==='template.availability')return event.after_value?'上架模板':'下架模板'
 if(event.action==='portrait.switch'||event.action==='tryon.switch')
  return (event.after_value?'允许':'暂停')+actions[event.action]
 return actions[event.action]||'管理操作'
}
export const link=(path,label='查看全部')=>`<a class="mgr-link" href="#admin/${path}">${label}${icon('arrow')}</a>`
export const blank=msg=>`<div class="mgr-empty">${msg}</div>`
export function services(health){
 const portrait=health.portrait,tryon=health.tryon,photo=health.id_photo
 const portraitReady=portrait.configured&&portrait.budget_ready
 const gpu=health.gpu_worker.status
 return [
  {label:'智能证件照',glyph:'id',description:'本机 Hivision · CPU 制作',ready:photo.ready,mock:photo.mock,missing:'缺少模型'},
  {label:'智能构图',glyph:'id',description:'人脸定位、抠图与正装素材',ready:photo.studio?.original&&photo.studio.tie&&photo.studio.blazer,mock:photo.mock,missing:photo.studio?.original?'正装不完整':'缺少模型'},
  {label:'虚拟试穿',glyph:'shirt',description:'本机 GPU · 上装试穿',key:'tryon',enabled:tryon.enabled,ready:gpu==='ok',
   mock:tryon.mock,missing:gpu==='unconfigured'?'未配置':'服务离线'},
  {label:'AI 写真',glyph:'magic',description:'阿里云百炼 · 按账户配置计费',key:'portrait',enabled:portrait.enabled,ready:portraitReady,
   mock:portrait.mock,missing:portrait.configured?'未设预算':'未配置'}
 ]
}
export function serviceBadge(service){
 if(service.enabled===false)return badge('暂停接单','amber')
 if(service.mock)return badge('模拟模式','amber')
 return service.ready?badge('已就绪','good'):badge(service.missing)
}

function metric(key,glyph,title,value,foot){
 return `<div class="mgr-metric">
   <div>${icon(glyph)}${title}</div>
   <strong data-summary="${key}">${value}</strong><small>${foot}</small></div>`
}
function aperture(days){
 const blades=Array.from({length:7},(_,i)=>`<g transform="rotate(${i*360/7} 100 100)">
   <path d="M100 8A92 92 0 0 1 172 43L137 62 70 55Z"/>
   <path d="M100 8 70 55" fill="none" stroke="currentColor" stroke-width="1.1"/>
  </g>`).join('')
 return `<div class="mgr-aperture" aria-label="新照片和作品保留 ${days} 天">
  <svg aria-hidden="true" viewBox="0 0 200 200"><circle cx="100" cy="100" r="98" stroke-dasharray="1 4"/>${blades}
  <circle cx="100" cy="100" r="49" stroke-width=".7"/></svg>
  <div><b>${number(days)}</b> 天<span>保留期</span></div></div>`
}
export function cleanupCard(c,full=false){
 const latest=c.latest
 const auto=c.running?'正在清理':c.auto_running?'自动清理已启用':'自动清理已停止'
 const counts=[['即将到期',c.expiring_24h,'未来 24 小时到期的照片和作品'],['已到期',c.expired_waiting,'已禁止访问，等待移除的记录'],['待处理',c.pending,'已进入文件清理队列，含待重试和占用'],['已清理',c.cleaned,'已处理的文件清理单，包括已不存在的文件']]
 return `<section class="mgr-life">
  <div class="mgr-life-inner">
   <div class="mgr-life-info">
    <div class="mgr-title"><h3>照片生命周期</h3><span class="mgr-live ${c.auto_running?'':'stopped'}">${auto}</span></div>
    <p><span class="mgr-mobile-life">保留 ${c.retention_days} 天。</span>每 ${c.interval_seconds/60} 分钟检查一次，每批最多处理 ${c.batch_size} 条。</p>
    <div class="mgr-counts">${counts.map(([label,value,info])=>`<div title="${info}"><b>${number(value)}</b><span>${label}</span></div>`).join('')}</div>
   </div>
   ${aperture(c.retention_days)}
  </div>
  <div class="mgr-life-foot">
   <span>${icon('clock')}${latest?'上次检查 '+time(latest.finished_at)+' · '+(outcomes[latest.outcome]||'待核实'):'等待首次检查'}</span>
   <div>${full?'':'<a href="#admin/cleanup">查看记录</a>'}
    <button class="mgr-run" data-run-cleanup ${c.running?'disabled':''}>${icon('scan')}${c.running?'正在清理':'立即清理'}</button>
   </div>
  </div>
 </section>`
}
function chart(days){
 const total=days.reduce((n,d)=>n+d.count,0)
 if(!total)return `<section class="mgr-box mgr-chart">
  <div class="mgr-title"><h3>近七日制作量</h3><small>北京时间</small></div>
  <div class="mgr-first"><span>${icon('camera')}</span>
   <div>近七天还没有真实制作记录<small>完成一次制作后，刷新即可查看趋势。</small></div>
   <a class="mgr-link" href="#id_photo">去创作台${icon('arrow')}</a>
  </div></section>`
 const max=Math.max(...days.map(d=>d.count))
 return `<section class="mgr-box mgr-chart">
   <div class="mgr-title"><h3>近七日制作量</h3><small>共 ${number(total)} 次 · 北京时间</small></div>
   <div class="mgr-bars" role="list">${days.map((d,i)=>
     `<div role="listitem" aria-label="${d.date}，制作 ${d.count} 次" title="${d.date} · ${d.count} 次">
       <div class="mgr-track"><b>${number(d.count)}</b><i style="height:${Math.round(72*d.count/max)}%"></i></div>
       <span>${i===6?'今天':d.date.slice(5).replace('-','/')}</span></div>`).join('')}</div>
 </section>`
}
export function summary(data,health,history){
 const p=data.production, c=data.cleanup
 return `<div class="mgr-totals">
  ${metric('users','people','注册用户',number(data.users),'不含管理员账号')}
  ${metric('jobs','camera','累计制作',number(p.total),p.mock?'另有 '+number(p.mock)+' 次模拟任务':'制作中 '+number(p.processing)+' 次')}
  ${metric('success','check','制作成功率',p.success_rate==null?'—':p.success_rate+'%',p.success_rate==null?'暂无已完成的制作':number(p.succeeded)+' 次成功 · '+number(p.failed)+' 次失败')}
  ${metric('storage','disk','图片存储',size(data.storage_bytes),number(data.photos)+' 张照片 · '+number(data.works)+' 件作品')}
 </div>
 ${c.failed||c.overdue_24h||p.uncertain?`<p class="mgr-alert">待重试 ${number(c.failed)} 项，超时未清理 ${number(c.overdue_24h)} 项，状态待核实的制作任务 ${number(p.uncertain)} 项。</p>`:''}
 <div class="mgr-columns">
  ${cleanupCard(c)}
  <section class="mgr-box mgr-health">
   <div class="mgr-title"><h3>制作服务</h3>${link('settings','服务设置')}</div>
   ${services(health).map(s=>`<div class="mgr-service">${icon(s.glyph)}<span>${s.label}</span>${serviceBadge(s)}</div>`).join('')}
  </section>
  ${chart(p.days)}
  <section class="mgr-box mgr-recent">
   <div class="mgr-title"><h3>最近操作</h3>${link('audit')}</div>
   ${history.items.length?history.items.map(i=>`<div class="mgr-event">${outcome(i.outcome)}<span>${actionText(i)}</span><small>${time(i.created_at)}</small></div>`).join(''):blank('还没有操作记录')}
  </section>
 </div>`
}
