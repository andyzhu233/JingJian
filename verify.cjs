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
  await page.locator('[name=consent]').check();await page.locator('#generate').click();let finished=page.locator('#latest h3').filter({hasText:'完成'});
  await finished.waitFor({timeout:90000});let first=await (await page.request.get(url+'api/jobs')).json();
  assert.equal(first[0].works.length,1);const img=page.locator('#latest img');await img.evaluate(el=>el.decode());assert.deepEqual(await img.evaluate(el=>[el.naturalWidth,el.naturalHeight]),[295,413]);
  await page.locator('[value=pair]').check();await page.locator('#generate').click();await page.locator('#latest h3').filter({hasText:'双风格对照 · 完成'}).waitFor({timeout:90000});
  assert.equal(await page.locator('#latest .card').count(),2);
  await page.locator('#latest .card button').first().click();await page.getByRole('button',{name:'我的作品',exact:true}).click();await page.locator('#saved img').nth(1).waitFor();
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
  assert.deepEqual(jsErrors,[]);console.log('PASS: browser registration, sample upload, ID dimensions, two distinct model outputs, collection, ownership, deletion, template switching and submission gate.');
 }finally{if(browser)await browser.close();server.kill();await new Promise(r=>setTimeout(r,500));fs.rmSync(data,{recursive:true,force:true,maxRetries:4,retryDelay:200})}
})().catch(e=>{console.error(e);process.exitCode=1});
