from pathlib import Path
import os, sys, sqlite3, secrets, time, json, threading, logging, re
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/"webdeps"))
from flask import Flask, request, session, jsonify, abort, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import HTTPException
from itsdangerous import URLSafeTimedSerializer,BadSignature
from imaging import load_photo,id_photo,lighting_preview,portrait,jpg
from local_studio import make_studio, model_ready
from PIL import ImageOps

DATA=Path(os.environ.get("PHOTO_DATA",ROOT/"data"))
DATA.mkdir(parents=True,exist_ok=True)
secret=DATA/"session.key"
if not secret.exists():secret.write_bytes(secrets.token_bytes(32))
app=Flask(__name__)
app.config.update(SECRET_KEY=secret.read_bytes(),MAX_CONTENT_LENGTH=11*1024*1024,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Strict")
sign=URLSafeTimedSerializer(app.secret_key,salt="photo")
pool=ThreadPoolExecutor(max_workers=1)
studio_pool=ThreadPoolExecutor(max_workers=1)
preview_lock=threading.Lock()
@contextmanager
def db():
    c=sqlite3.connect(DATA/"studio.sqlite",timeout=20)
    c.row_factory=sqlite3.Row
    c.execute("pragma foreign_keys=on")
    try:
        with c:yield c
    finally:c.close()

def init():
    with db() as c:
        c.executescript("""
        pragma journal_mode=WAL;
        pragma secure_delete=ON;
        create table if not exists users(id integer primary key,name text unique,hash text,admin integer default 0);
        create table if not exists templates(id text primary key,title text,active integer default 1);
        create table if not exists jobs(id integer primary key,owner integer references users(id),kind text,opts text,source blob,state text,error text,created real,retries integer default 0);
        create table if not exists works(id integer primary key,job integer references jobs(id) on delete cascade,title text,picture blob,saved integer);
        create table if not exists audit(id integer primary key,actor integer,action text,created real);
        """)
        c.executemany("insert or ignore into templates(id,title) values(?,?)",[("id","标准证件照"),("candy","糖彩画布"),("mosaic","琉璃镶嵌")])
        c.execute("insert or ignore into templates(id,title) values('cloud','本地 AI 棚拍照')")
        c.execute("update templates set title='本地 AI 棚拍照' where id='cloud' and title='AI 棚拍照'")
        c.execute("update jobs set state='失败',error='服务重启，请检查任务记录' where state in ('排队中','处理中')")
        if not c.execute("select id from users where admin=1").fetchone():
            pw=secrets.token_urlsafe(12)
            c.execute("insert into users(name,hash,admin) values(?,?,1)",("studio-admin",generate_password_hash(pw,method="pbkdf2:sha256:600000")))
            (DATA/"管理员登录.txt").write_text("studio-admin\n"+pw,encoding="utf-8")
def purge():
    with db() as c:c.execute("delete from jobs where created < ?",(time.time()-7*86400,))
def upkeep():
    while True:
        purge()
        time.sleep(900)
@app.before_request
def protect():
    if request.method!="GET" and request.headers.get("X-Studio")!="1":abort(403)
    if request.path.startswith("/api/") and request.path not in ["/api/auth","/api/me"] and not session.get("id"):abort(401)
@app.after_request
def headers(r):
    r.headers["Cache-Control"]="no-store"
    r.headers["X-Content-Type-Options"]="nosniff"
    return r
@app.errorhandler(HTTPException)
def http_error(e):return jsonify(error={401:"请先登录",403:"没有操作权限",404:"记录不存在或已删除",413:"图片超过大小上限"}.get(e.code,e.description)),e.code
@app.get("/")
def home():return app.send_static_file("index.html")
def user():
    with db() as c:
        row=c.execute("select id,name,admin from users where id=?",(session.get("id"),)).fetchone()
    return dict(row) if row else None
@app.get("/api/me")
def me():return jsonify(user=user(),features=["local-studio"])
attempts={}
attempt_lock=threading.Lock()
@app.post("/api/auth")
def auth():
    body=request.get_json()
    name=str(body.get("name","")).strip(); pw=str(body.get("pw","")); mode=body.get("mode")
    if not 2<=len(name)<=32 or not 8<=len(pw)<=128:abort(400,"账号限 2–32 字，密码限 8–128 位")
    with attempt_lock:
        now=time.time(); key=(request.remote_addr,name)
        recent=[t for t in attempts.get(key,[]) if now-t<60]
        if len(recent)>=10:abort(429,"请一分钟后再试")
        attempts[key]=recent+[now]
    with db() as c:
        if mode=="register":
            try:c.execute("insert into users(name,hash) values(?,?)",(name,generate_password_hash(pw,method="pbkdf2:sha256:600000")))
            except sqlite3.IntegrityError:abort(409,"账号已存在")
        row=c.execute("select * from users where name=?",(name,)).fetchone()
        if not row or not check_password_hash(row["hash"],pw):abort(401,"账号或密码有误")
    session.clear();session["id"]=row["id"]
    return me()
@app.post("/api/logout")
def logout():session.clear();return jsonify(ok=True)
@app.get("/api/templates")
def templates():
    with db() as c:return jsonify([dict(r) for r in c.execute("select * from templates order by rowid")])
@app.post("/api/templates/<key>")
def toggle(key):
    if not user()["admin"]:abort(403)
    enabled=int(bool(request.json["active"]))
    with db() as c:
        if not c.execute("update templates set active=? where id=?",(enabled,key)).rowcount:abort(404)
        c.execute("insert into audit(actor,action,created) values(?,?,?)",(session["id"],key+(" 上架" if enabled else " 下架"),time.time()))
    return jsonify(ok=True)
@app.get("/api/monitor")
def monitor():
    if not user()["admin"]:abort(403)
    with db() as c:return jsonify(states=[dict(r) for r in c.execute("select state,count(*) as n from jobs group by state")],audit=[dict(r) for r in c.execute("select action,created from audit order by id desc limit 12")])

def run_job(jid):
    with db() as c:
        c.execute("begin immediate")
        row=c.execute("select * from jobs where id=? and state='排队中'",(jid,)).fetchone()
        if not row:return
        c.execute("update jobs set state='处理中' where id=?",(jid,))
    # A photo may be deleted while its portrait is being rendered. SQLite can
    # reuse the numeric ID, so publish only to this exact in-progress job.
    task = (jid, row["owner"], row["created"])
    try:
        opt=json.loads(row["opts"])
        # Match preview detection at all strengths. The lighter copy is used
        # only to recover landmarks, never as the source of the rendered RGB.
        photo,face=load_photo(row["source"], retry_dark=row["kind"] == "id")
        results=[]
        stored_opts=row["opts"]
        if row["kind"]=="cloud":
            studio=make_studio(photo,face,background=opt["background"])
            small=ImageOps.fit(studio,(295,413),centering=(0.5,0.35))
            results=[("AI 棚拍胸像",jpg(studio),1),("一寸棚拍照",jpg(small),1)]
        elif row["kind"]=="id":
            title = {"tie":"证件照 · 领带西装合成", "blazer":"证件照 · 敞领西装合成"}.get(opt.get("outfit"), "证件照")
            if "lighting" in opt:
                strength = opt.get("lighting_strength", 100) if opt["lighting"] == "auto" else 0
                title += f" · 补光 {strength}%" if strength else " · 原光"
            rendered=id_photo(photo,face,opt)
            warning=rendered.info.get("framing_warning")
            if isinstance(warning,str) and warning:
                stored_opts=json.dumps({**opt,"framing_warning":warning})
            results.append((title,jpg(rendered,opt["kb"]),1))
        else:
            for key,title in opt["styles"]:results.append((title,jpg(portrait(photo,key)),0))
        with db() as c:
            if not c.execute("update jobs set state='完成',source=NULL,opts=? where id=? and owner=? and created=? and state='处理中'",(stored_opts,*task)).rowcount:return
            c.executemany("insert into works(job,title,picture,saved) values(?,?,?,?)",[(jid,*item) for item in results])
    except Exception as e:
        logging.exception("job %d",jid)
        message = str(e) if isinstance(e,ValueError) else "图片无法处理，请检查文件或模型。"
        with db() as c:
            c.execute("update jobs set state='失败',error=? where id=? and owner=? and created=? and state='处理中'", (message, *task))
def require_photo_consent():
    if request.form.get("consent")!="yes":abort(400,"请确认照片使用授权")

def read_uploaded_photo():
    photo=request.files.get("photo")
    if not photo:abort(400,"请选择照片")
    data=photo.read(10*1024*1024+1)
    if not data or len(data)>10*1024*1024:abort(400,"照片须在 10 MB 内")
    return data

@app.post("/api/id-light-preview")
def preview_id_light():
    if not preview_lock.acquire(blocking=False):
        abort(429,"正在生成补光预览，请稍后再试")
    try:
        require_photo_consent()
        data=read_uploaded_photo()
        with db() as c:
            if not c.execute("select 1 from templates where id='id' and active=1").fetchone():
                abort(409,"证件照模板已下架")
        try:
            png=lighting_preview(data)
        except ValueError as e:
            abort(400,str(e))
        except Exception:
            logging.exception("ID lighting preview failed")
            abort(500,"无法生成补光预览，请稍后再试")
        return app.response_class(png,mimetype="image/png")
    finally:
        preview_lock.release()

@app.post("/api/jobs")
def submit():
    require_photo_consent()
    kind=request.form.get("kind")
    if kind not in ("id","pair","cloud"):abort(400,"无效的任务类型")
    data=read_uploaded_photo()
    with db() as c:
        c.execute("begin immediate")
        active={r["id"]:r["title"] for r in c.execute("select * from templates where active=1")}
        if kind=="cloud":
            if "cloud" not in active:abort(409,"棚拍模板已下架")
            if not model_ready():abort(503,"本地棚拍调光模型尚未就绪")
            color=request.form.get("studio_bg","blue")
            if color not in ("blue","white"):abort(400,"无效棚拍底色")
            opt={"backend":"local-relight","background":color}
        elif kind=="id":
            if "id" not in active:abort(409,"证件照模板已下架")
            try:
                opt={k:int(request.form[k]) for k in ("w","h","kb")}
                opt.update({k:float(request.form[k]) for k in ("zoom","x","y")})
                opt["color"]=request.form["color"]
                opt["lighting"]=request.form.get("lighting","auto")
                if opt["lighting"] not in ("auto","off"):
                    abort(400,"无效的光线校正选项")
                if opt["lighting"] == "auto":
                    strength=request.form.get("lighting_strength","100")
                    if not re.fullmatch(r"[0-9]{1,3}",strength) or int(strength)>200:
                        abort(400,"补光强度须为 0–200 的整数")
                    opt["lighting_strength"]=int(strength)
                opt["outfit"]=request.form.get("outfit","original")
                if opt["outfit"] not in ("original","tie","blazer"):
                    raise ValueError()
                if opt["outfit"] != "original":
                    opt["collar_y"]=float(request.form.get("collar_y",0))
                    opt["outfit_scale"]=float(request.form.get("outfit_scale",1))
                    if not (-.20<=opt["collar_y"]<=.20 and .8<=opt["outfit_scale"]<=1.2):
                        raise ValueError()
                if not (100<=opt["w"]<=1200 and 100<=opt["h"]<=1600 and 0<=opt["kb"]<=2048 and .65<=opt["zoom"]<=1.8 and all(-.5<=opt[k]<=.5 for k in ("x","y")) and opt["color"] in ("#ffffff","#438edb","#cd3544")):raise ValueError()
            except (KeyError,ValueError):abort(400,"服装、裁剪或输出规格无效")
        else:
            if not all(k in active for k in ("candy","mosaic")):abort(409,"双风格需要两个已上架的写真模板")
            opt={"styles":[(k,active[k]) for k in ("candy","mosaic")]}
        if c.execute("select count(*) from jobs where state in ('排队中','处理中')").fetchone()[0]>=10:abort(429,"队列已满，请稍后提交")
        jid=c.execute("insert into jobs(owner,kind,opts,source,state,created) values(?,?,?,?,?,?)",(session["id"],kind,json.dumps(opt),data,"排队中",time.time())).lastrowid
    (studio_pool if kind=="cloud" else pool).submit(run_job,jid)
    return jsonify(id=jid),202
@app.get("/api/jobs")
def jobs():
    with db() as c:
        result=[]
        for r in c.execute("select id,kind,state,error,created,retries,opts from jobs where owner=? and created>=? order by id desc",(session["id"],time.time()-7*86400)):
            j=dict(r);j["works"]=[]
            opts=j.pop("opts")
            if j["kind"]=="id" and j["state"]=="完成":
                warning=json.loads(opts or "{}").get("framing_warning")
                if warning:j["framing_warning"]=warning
            for out in c.execute("select id,title,saved from works where job=?",(r["id"],)):
                item=dict(out);item["url"]="/api/image/"+sign.dumps([session["id"],out["id"]]);j["works"].append(item)
            result.append(j)
        return jsonify(result)
@app.get("/api/image/<token>")
def picture(token):
    try:owner,wid=sign.loads(token,max_age=600)
    except BadSignature:abort(403)
    if owner!=session["id"]:abort(403)
    with db() as c:r=c.execute("select picture,title from works join jobs on jobs.id=works.job where works.id=? and jobs.owner=? and jobs.created>=?",(wid,owner,time.time()-7*86400)).fetchone()
    if not r:abort(404)
    return send_file(BytesIO(r["picture"]),mimetype="image/jpeg",as_attachment="download" in request.args,download_name=r["title"]+".jpg")
@app.post("/api/save/<int:wid>")
def save(wid):
    with db() as c:
        if not c.execute("update works set saved=1 where id=? and job in (select id from jobs where owner=?)",(wid,session["id"])).rowcount:abort(404)
    return jsonify(ok=True)
@app.post("/api/delete/<int:jid>")
def delete(jid):
    with db() as c:
        if not c.execute("delete from jobs where id=? and owner=?",(jid,session["id"])).rowcount:abort(404)
    return jsonify(ok=True)
@app.post("/api/retry/<int:jid>")
def retry(jid):
    with db() as c:
        row=c.execute("select kind from jobs where id=? and owner=?",(jid,session["id"])).fetchone()
        if not row:abort(404)
        if row["kind"]=="cloud" and not model_ready():abort(503,"本地棚拍调光模型尚未就绪")
        if not c.execute("update jobs set state='排队中',retries=1,error=NULL where id=? and owner=? and state='失败' and retries=0",(jid,session["id"])).rowcount:
            abort(409,"只有首次失败的任务可以重试一次")
    (studio_pool if row["kind"]=="cloud" else pool).submit(run_job,jid)
    return jsonify(ok=True)
if __name__=="__main__":
    init();threading.Thread(target=upkeep,daemon=True).start()
    app.run(host="127.0.0.1",port=int(os.environ.get("PHOTO_PORT",8766)),threaded=True)
