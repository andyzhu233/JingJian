import {icon,badge,blank} from './admin-view.js'

const kinds={id_photo:'证件照',portrait_style:'写真风格',garment:'试穿上装'}
const glyphs={id_photo:'id',portrait_style:'magic',garment:'shirt'}
const allowedColor=value=>/^#[0-9a-f]{6}$/i.test(value)?value:'#438edb'
const unit=(n,label)=>Number(n).toLocaleString('zh-CN')+label

export function createTemplateManager({root,api,dialog,show,note,esc,confirm,pages,time,isActive,reset,saved}){
 let kind='',previewUrl='',generation=0
 const local=q=>root.querySelector(q)
 const field=id=>dialog.querySelector('#'+id)
 const release=()=>{if(previewUrl){URL.revokeObjectURL(previewUrl);previewUrl=''}}
 dialog.addEventListener('close',release)
 const choices=(value,all=false)=>(all?'<option value="">所有类型</option>':'')+Object.entries(kinds).map(([k,n])=>
  `<option value="${k}" ${value===k?'selected':''}>${n}</option>`).join('')
 function description(t){
  const p=t.params
  if(t.type==='id_photo')return [p.width||295,'×',p.height||413,'px',p.dpi||300,'DPI'].join(' ')
  if(t.type==='garment')return p.garment_photo_type==='model'?'模特着装图':'平铺服装图'
  return p.prompt||'写真风格'
 }
 function preview(t){
  if(t.preview_url)return `<img loading="lazy" src="${esc(t.preview_url)}" alt="${esc(t.name)}参考图">`
  if(t.type==='id_photo'){
   const color=allowedColor(t.params.background)
   const [r,g,b]=color.slice(1).match(/../g).map(c=>parseInt(c,16))
   return `<span class="tpl-id-icon" style="--sample:${color};color:${r*.299+g*.587+b*.114>165?'#255751':'#fff'}">${icon('id')}</span>`
  }
  return icon(glyphs[t.type])
 }
 async function load(page){
  const q=new URLSearchParams({page,page_size:12,include_unavailable:true})
  if(kind)q.set('type',kind)
  return api('templates?'+q)
 }
 function view(data){
  return `<section class="mgr-box tpl-board">
   <div class="mgr-title"><h3>模板管理</h3>
    <div class="tpl-controls"><select aria-label="模板类型" id="tplFilter">${choices(kind,true)}</select>
     <button id="newTemplate" class="primary"><span aria-hidden="true">＋</span>新建模板</button></div></div>
   <p class="mgr-help">新模板保存为草稿，上架后用户可选。修改会生成新版本，已提交的任务仍使用当时的配置。</p>
   ${data.items.length?`<div class="tpl-grid">${data.items.map((t,i)=>`
    <article class="tpl-card" data-tpl="${i}">
     <div class="tpl-body">
      <div class="tpl-thumbnail">${preview(t)}</div>
      <div class="tpl-copy">
       <div class="tpl-kind">${kinds[t.type]} <span class="tpl-version">v${t.version}</span></div>
       <h4>${esc(t.name)}</h4>
       <span class="tpl-brief" title="${esc(description(t))}">${esc(description(t))}</span>
      </div>
     </div>
     <div class="tpl-actions">
      ${badge(t.available?'已上架':'未上架',t.available?'good':'muted')}
      <button data-edit>编辑</button><button data-history>历史</button>
      <button data-publish class="${t.available?'':'tpl-on'}">${t.available?'下架':'上架'}</button>
     </div>
    </article>`).join('')}</div>`:blank('还没有这类模板，点击「新建模板」添加')}
   ${pages(data)}</section>`
 }
 function editor(t){
  if(!isActive())return
  const p=t?.params||{}, editing=!!t
  release()
  show(editing?'编辑模板 · v'+t.version:'新建模板',`
   <form id="tplEditor">
    <div class="tpl-pair">
     <label>模板名称<input id="tplName" required maxlength="80" placeholder="例如，校园报名照" value="${esc(t?.name||'')}"></label>
     <label>模板类型<select id="tplType" ${editing?'disabled':''}>${choices(t?.type||kind||'id_photo')}</select></label>
    </div>
    <div id="tplParams"></div>
    <div class="tpl-asset">
     <div class="tpl-thumbnail" id="tplSample"></div>
     <div><label><span id="tplImageLabel">参考图</span>
     <input id="tplImage" type="file" accept="image/jpeg,image/png,image/webp"></label>
     <small>支持 JPG、PNG、WebP，最多 20 MB。仅使用已获授权、可供用户查看的素材。</small>
     <button type="button" id="tplClear" hidden>移除参考图</button></div>
    </div>
    <small id="tplPublishTip">${editing?(t.available?'上架中的模板保存后立即更新。':'保存后仍为下架状态。'):'草稿仅管理员可见，需要另行上架。'}</small>
    <div class="row"><button class="outline" type="button" id="tplCancel">取消</button>
     <button type="submit" class="primary">${editing?'保存新版本':'保存草稿'}</button></div>
   </form>`,true)
  const form=field('tplEditor'),selector=field('tplType'),upload=field('tplImage')
  let remove=false
  const numeric=(title,id,initial,max)=>`<label>${title}<input type="number" id="${id}" value="${initial}" min="1" max="${max}" required></label>`
  function picture(){
   release()
   const type=selector.value,file=upload.files[0],fallback=!remove&&t?.preview_url
   if(file)previewUrl=URL.createObjectURL(file)
   const src=previewUrl||fallback
   field('tplSample').innerHTML=src?`<img src="${esc(src)}" alt="参考图预览">`:
    preview({type,params:{background:field('tplBackground')?.value}})
   field('tplClear').hidden=!src
   upload.required=type==='garment'&&!fallback
   field('tplImageLabel').textContent=type==='garment'?'服装参考图（必填）':type==='portrait_style'?'风格图（可选，作为第二张参考图）':'规格示例图（可选，仅用于展示）'
  }
  function parameters(){
   const type=selector.value
   const target=field('tplParams')
   if(type==='id_photo'){
    target.innerHTML=`<div class="tpl-pair">${numeric('宽度 (px)','tplWidth',p.width||295,8000)}${numeric('高度 (px)','tplHeight',p.height||413,8000)}
      ${numeric('分辨率 (DPI)','tplDpi',p.dpi||300,1200)}
      <label>背景颜色<input id="tplBackground" type="color" value="${allowedColor(p.background)}"></label></div>
      <label>JPEG 上限 (KB)<input id="tplSizeLimit" type="number" min="1" value="${p.max_file_kb||''}" placeholder="不限"></label>`
    field('tplBackground').oninput=picture
   }else if(type==='garment'){
    target.innerHTML=`<label>服装图类型<select id="tplGarment"><option value="flat-lay">平铺图</option><option value="model">模特着装图</option></select></label>`
    field('tplGarment').value=p.garment_photo_type||'flat-lay'
   }else{
    target.innerHTML=`<label>风格提示词<textarea required id="tplPrompt" rows="4" maxlength="8000" placeholder="人物特征、场景、光线和构图">${esc(p.prompt||'')}</textarea></label>
     <div class="tpl-pair"><label>图片尺寸（宽*高）<input required id="tplSize" maxlength="11" value="${esc(p.size||'1024*1024')}"></label>
      ${numeric('默认张数','tplN',p.n||1,6)}</div>
     <label>需要避免的内容（可选）<textarea maxlength="8000" id="tplNegative" rows="2">${esc(p.negative_prompt||'')}</textarea></label>`
   }
   picture()
  }
  selector.onchange=parameters
  upload.onchange=()=>{
   const file=upload.files[0]
   if(file?.size>20971520){upload.value='';note('图片不能超过 20 MB')}
   else if(file){remove=false;field('error').textContent=''}
   picture()
  }
  field('tplClear').onclick=()=>{upload.value='';remove=true;picture()}
  field('tplCancel').onclick=()=>dialog.close()
  parameters()
  field('tplName').focus()
  form.onsubmit=async e=>{
   e.preventDefault()
   const name=field('tplName').value.trim(),type=selector.value
   if(!name)return note('请输入模板名称')
   const params={...p}
   if(type==='id_photo'){
    Object.assign(params,{width:+field('tplWidth').value,height:+field('tplHeight').value,dpi:+field('tplDpi').value,
      background:field('tplBackground').value,max_file_kb:+field('tplSizeLimit').value||null})
   }else if(type==='garment')params.garment_photo_type=field('tplGarment').value
   else{
    Object.assign(params,{prompt:field('tplPrompt').value.trim(),negative_prompt:field('tplNegative').value.trim(),
      size:field('tplSize').value.trim().replace(/[×xX]/g,'*'),n:+field('tplN').value})
    if(!params.prompt)return note('请填写风格提示词')
   }
   const data=new FormData()
   data.set('spec',JSON.stringify({name,type,params,expected_version:t?.version,remove_image:remove}))
   if(upload.files[0])data.set('image',upload.files[0])
   const button=form.querySelector('button[type=submit]')
   if(button.disabled)return
   button.disabled=true
   try{
    const result=await api('admin/templates'+(t?'/'+t.id:''),data,undefined,editing?'PUT':'POST')
    if(!isActive())return
    if(form.isConnected&&dialog.open)dialog.close()
    if(kind&&kind!==type)kind=type
    note(editing?'已保存版本 v'+result.version:'草稿已保存，上架后即可使用')
    await saved()
   }catch(err){if(form.isConnected&&dialog.open)note(err.message)}
   finally{button.disabled=false}
  }
 }
 async function history(t,page=1){
  const revision=++generation
  const path='admin/templates/'+t.id+'/versions'
  show('版本历史','<p>正在读取版本…</p>',true)
  const marker=field('body').firstElementChild
  try{
   const list=await api(path+'?page='+page+'&page_size=5')
   if(!isActive()||revision!==generation||!dialog.open||!marker.isConnected)return
   show('版本历史',`<p>恢复旧版会创建新版本，并保留当前上下架状态。</p>
    <div class="tpl-list">${list.items.map(v=>`<div class="tpl-past">
     <div class="tpl-thumbnail">${preview(v)}</div>
     <div class="tpl-past-info"><strong>v${v.version}　${esc(v.name)}</strong>
      <small>${time(v.created_at,'full')}${v.restored_from?' · 从 v'+v.restored_from+' 恢复':''}</small>
      <details><summary>查看配置</summary><p>${esc(description(v))}</p>
      ${v.type==='id_photo'?`<small>底色 ${esc(v.params.background||'#438EDB')}　${v.params.max_file_kb?unit(v.params.max_file_kb,' KB'):'大小不限'}</small>`:''}
      ${v.type==='portrait_style'?`<small>${esc(v.params.size||'1024*1024')}，${v.params.n||1} 张</small><p>${esc(v.params.negative_prompt||'')}</p>`:''}
      </details></div>
     ${v.version===list.total?badge('当前版本','good'):`<button class="outline" data-restore="${v.version}">恢复</button>`}</div>`).join('')}</div>
    ${pages(list)}`,true)
   dialog.querySelectorAll('[data-page]').forEach(b=>b.onclick=()=>history(t,+b.dataset.page))
   dialog.querySelectorAll('[data-restore]').forEach(b=>b.onclick=()=>{
    const v=Number(b.dataset.restore)
    confirm('恢复至 v'+v+' 的配置？','将从这版配置和参考图创建 v'+(list.total+1)+'，已提交任务不受影响。','确认恢复',async()=>{
     const next=await api(path+'/'+v+'/restore',{expected_version:list.total})
     return '已恢复为新版本 v'+next.version
    },true)
   })
  }catch(err){if(marker.isConnected&&dialog.open)note(err.message)}
 }
 function bind(data){
  local('#newTemplate').onclick=()=>editor()
  local('#tplFilter').onchange=e=>{kind=e.target.value;reset()}
  root.querySelectorAll('[data-tpl]').forEach(card=>{
   const t=data.items[+card.dataset.tpl]
   card.querySelector('[data-edit]').onclick=()=>editor(t)
   card.querySelector('[data-history]').onclick=()=>history(t)
   card.querySelector('[data-publish]').onclick=()=>{
    const verb=t.available?'下架':'上架'
    confirm(verb+'模板？','「'+t.name+'」'+(t.available?'下架后不能用于新任务，已提交的任务不受影响。':'及其示例图将对登录用户可见，请确认有权发布。'),'确认'+verb,async()=>{
     await api('admin/templates/'+t.id+'/availability',{available:!t.available,expected_version:t.version},undefined,'PATCH')
     return '模板已'+verb
    },true)
   }
  })
 }
 return {view,load,bind,resetFilters(){kind='';++generation;release()}}
}
