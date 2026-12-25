// Run with Playwright and an installed Chromium browser. Uses a temporary database.
const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
(async()=>{
 const root=__dirname, data=fs.mkdtempSync(path.join(os.tmpdir(),'campus-photo-test-'));
 const server=spawn(process.env.PHOTO_PYTHON||'python',['app.py'],{cwd:root,env:{...process.env,PHOTO_PORT:'18764',PHOTO_DATA:data},windowsHide:true,stdio:'ignore'});
 let browser;
 try{
  const url='http://127.0.0.1:18764/';
  for(let i=0;i<90;i++){try{if((await fetch(url)).ok)break}catch{}await new Promise(r=>setTimeout(r,500))}
  browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||'chrome',headless:true});
  const page=await browser.newPage(), jsErrors=[];page.on('pageerror',e=>jsErrors.push(e.message));
  await page.goto(url);await page.locator('[name=name]').fill('验收学生');await page.locator('[name=pw]').fill('course-test-123');await page.getByText('注册并进入').click();
  await page.getByText('使用演示人像').click();await page.locator('#caption').filter({hasText:'演示人像.jpg'}).waitFor();
  await page.locator('[name=consent]').check();
  const previews=page.locator('#outfits img'),photos=new Set();
  assert.equal(await previews.count(),2);await previews.evaluateAll(images=>Promise.all(images.map(img=>img.decode())));
  const lighting=page.getByRole('combobox',{name:'光线校正'}),strength=page.locator('#lightingStrength');
  async function checkStrength(value){
   assert.equal(await strength.isHidden(),value===null);
   assert.equal(await strength.isDisabled(),value===null);
   assert.equal(await page.locator('#create').evaluate(form=>new FormData(form).get('lighting_strength')),value);
   if(value!==null)assert.equal(await page.locator('#lightingValue').textContent(),value+'%');
  }
  async function idPhoto(outfit,collar=null,scale=null,light='auto',level='100'){
   // Chromium may omit file data from the network trace. Inspect the form
   // fields at submission and check the saved strength on the server below.
   await page.locator('#create').evaluate(form=>form.addEventListener('formdata',e=>{
    form.dataset.lastFields=JSON.stringify(['outfit','collar_y','outfit_scale','lighting','lighting_strength'].map(k=>e.formData.get(k)));
   },{once:true}));
   const submitted=page.waitForResponse(r=>r.url()===url+'api/jobs' && r.request().method()==='POST');
   await page.locator('#generate').click();const response=await submitted;assert.equal(response.status(),202);
   const fields=JSON.parse(await page.locator('#create').getAttribute('data-last-fields'));
   assert.deepEqual(fields,[outfit,collar,scale,light,level]);
   const {id}=await response.json(),job=page.locator('#latest .job').filter({hasText:'任务 '+id});
   await job.locator('h3').filter({hasText:/完成|失败/}).waitFor({timeout:90000});
   const [latest]=await (await page.request.get(url+'api/jobs')).json();
   assert.equal(latest.id,id);assert.equal(latest.state,'完成',latest.error);assert.equal(latest.works.length,1);
   assert.ok(latest.works[0].title.endsWith(+level?'补光 '+level+'%':'原光'));
   const img=job.locator('img');await img.evaluate(el=>el.decode());
   assert.deepEqual(await img.evaluate(el=>[el.naturalWidth,el.naturalHeight]),[295,413]);
   const jpg=await page.request.get(url.slice(0,-1)+latest.works[0].url);assert.ok(jpg.ok());
   photos.add((await jpg.body()).toString('base64'));
  }
  await checkStrength('100');await idPhoto('tie','0','1');
  let previewUploads=0;
  page.on('request',r=>{if(r.url()===url+'api/id-light-preview')previewUploads++});
  const preview=page.locator('#lightComparison');
  await page.locator('[name=consent]').uncheck();
  await page.locator('#showLightingPreview').click();
  await page.locator('#notice').filter({hasText:'授权'}).waitFor();
  assert.equal(previewUploads,0);
  await page.locator('[name=consent]').check();
  await page.locator('#showLightingPreview').click();await preview.waitFor();
  const previewImage=id=>page.locator(id).evaluate(c=>c.toDataURL());
  const unlit=await previewImage('#beforeLight'), automatic=await previewImage('#afterLight');
  await strength.scrollIntoViewIfNeeded();
  const {x,y,width,height}=await strength.boundingBox();
  await page.mouse.move(x+width/2,y+height/2);await page.mouse.down();
  await page.mouse.move(x+width*.75,y+height/2,{steps:5});await page.mouse.up();
  const dragged=await strength.inputValue();assert.ok(+dragged>100 && +dragged<200);await checkStrength(dragged);
  await strength.press('Home');await checkStrength('0');
  assert.equal(await previewImage('#afterLight'),unlit);
  await page.locator('#resetLighting').click();await checkStrength('100');
  assert.equal(await previewImage('#afterLight'),automatic);
  await strength.press('End');await checkStrength('200');
  assert.notEqual(await previewImage('#afterLight'),automatic);
  assert.equal(previewUploads,1,'dragging uses local preview frames');
  assert.equal((await (await page.request.get(url+'api/jobs')).json()).length,1,'preview creates no job');
  await strength.press('ArrowLeft');await checkStrength('195');
  await lighting.selectOption('off');await checkStrength(null);
  await lighting.selectOption('auto');await checkStrength('195');
  assert.ok(await preview.isHidden());
  await page.locator('[value=blazer]').check();await idPhoto('blazer','0','1','auto','195');
  await page.locator('#suitAdjust summary').click();
  await page.locator('#collarY').press('End');await page.locator('#outfitScale').press('Home');
  await idPhoto('blazer','0.2','0.8','auto','195');
  await page.locator('[value=original]').check();assert.ok(await page.locator('#suitAdjust').isHidden());
  await lighting.selectOption('off');await idPhoto('original',null,null,'off',null);
  assert.equal(photos.size,4,'All outfits and the adjusted blazer must produce different JPGs');
  await lighting.selectOption('auto');
  for(const mode of ['cloud','pair']){
   await page.locator('[value='+mode+']').check();
   await checkStrength(null);
   assert.ok(await page.locator('[name=lighting]').isHidden());
   assert.equal(await page.locator('#create').evaluate(form=>new FormData(form).has('lighting')),false);
   await page.locator('[value=id]').check();await checkStrength('195');
  }
  await page.locator('[value=pair]').check();
  await page.locator('#generate').click();await page.locator('#latest h3').filter({hasText:'双风格对照 · 完成'}).waitFor({timeout:90000});
  assert.equal(await page.locator('#latest .card').count(),2);
  await page.locator('#latest .card button').first().click();await page.getByRole('button',{name:'我的作品',exact:true}).click();await page.locator('#saved img').nth(photos.size).waitFor();
  const jobs=await (await page.request.get(url+'api/jobs')).json();const pair=jobs[0],file=pair.works[0].url;
  const bytes=await Promise.all(pair.works.map(async w=>Buffer.from(await (await page.request.get(url.slice(0,-1)+w.url)).body())));assert.ok(!bytes[0].equals(bytes[1]));
  const second=await browser.newContext();await second.request.post(url+'api/auth',{headers:{'X-Studio':'1'},data:{name:'验收同学',pw:'different-pass',mode:'register'}});
  assert.equal((await second.request.get(url.slice(0,-1)+file)).status(),403);
  assert.equal((await second.request.post(url+'api/delete/'+pair.id,{headers:{'X-Studio':'1'}})).status(),404);
  assert.equal((await second.request.get(url+'api/monitor')).status(),403);
  const admin=await browser.newPage();await admin.goto(url);const [name,pw]=fs.readFileSync(path.join(data,'管理员登录.txt'),'utf8').trim().split(/\r?\n/);
  await admin.locator('[name=name]').fill(name);await admin.locator('[name=pw]').fill(pw);await admin.getByRole('button',{name:'登录',exact:true}).click();await admin.getByText('模板管理',{exact:true}).first().click();
  const item=admin.locator('.adminrow').filter({hasText:'糖彩画布'});await item.getByRole('button',{name:'下架'}).click();await item.getByText('糖彩画布 · 已下架').waitFor();
  await page.getByRole('button',{name:'制作台',exact:true}).click();await page.locator('#generate').click();await page.locator('#notice').filter({hasText:'已上架'}).waitFor();
  await item.getByRole('button',{name:'上架'}).click();await item.getByText('糖彩画布 · 已上架').waitFor();
  await page.request.post(url+'api/delete/'+pair.id,{headers:{'X-Studio':'1'}});assert.equal((await page.request.get(url.slice(0,-1)+file)).status(),404);
  await page.getByRole('button',{name:'退出'}).click();
  await page.locator('[name=name]').fill('验收学生');await page.locator('[name=pw]').fill('course-test-123');
  await page.getByRole('button',{name:'登录',exact:true}).click();await strength.waitFor();await checkStrength('100');
  assert.deepEqual(jsErrors,[]);console.log('PASS: browser registration, sample upload, ID outfits, lighting strength, adjustments and dimensions, two distinct model outputs, collection, ownership, deletion, template switching and submission gate.');
 }finally{if(browser)await browser.close();server.kill();await new Promise(r=>setTimeout(r,500));fs.rmSync(data,{recursive:true,force:true,maxRetries:4,retryDelay:200})}
})().catch(e=>{console.error(e);process.exitCode=1});
