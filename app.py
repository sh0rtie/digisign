"""Enkel signage-server for treningssenteret.

Kjør:  set ADMIN_PASSWORD=hemmelig  &&  python app.py      (cmd)
Visning (på skjermene):  http://<maskin>:8080/display
Admin (via Teleport):    http://<maskin>:8080/admin

Videoer: YouTube-lenker . Timeplan: Google Calendar
(hemmelig iCal-adresse) eller manuell tekst som reserve.
"""
import copy
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from datetime import time as dtime
from functools import wraps
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events
from flask import (Flask, Response, abort, jsonify, redirect,
                   render_template_string, request, send_from_directory)

BASE = Path(__file__).parent
DATA_DIR = Path(os.environ.get("SIGNAGE_DATA", BASE / "data"))
DB = DATA_DIR / "db.json"
LOGO_DIR = DATA_DIR / "logo"
LOGO_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
LOGO_POS = [("top-left", "Øverst til venstre"), ("top-center", "Øverst midten"),
            ("top-right", "Øverst til høyre"), ("bottom-left", "Nederst til venstre"),
            ("bottom-center", "Nederst midten"), ("bottom-right", "Nederst til høyre")]
PASSWORD = os.environ.get("ADMIN_PASSWORD", "endre-meg")
TZ = os.environ.get("SIGNAGE_TZ", "Europe/Oslo")
DAYS = ["Mandag", "Tirsdag", "Onsdag", "Torsdag", "Fredag", "Lørdag", "Søndag"]
DEFAULT = {"videos": [], "messages": [], "schedule": "", "schedule_seconds": 20,
           "shuffle": False, "calendar_url": "", "calendar_days": 3,
           "logo_file": "", "logo_pos": "bottom-right", "logo_transparency": 50,
           "logo_size": 10, "volume": 50, "captions": False}

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGO_DIR.mkdir(parents=True, exist_ok=True)
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # logo maks 10 MB


# ---------- lagring ----------
def load():
    d = copy.deepcopy(DEFAULT)
    if DB.exists():
        d.update(json.loads(DB.read_text(encoding="utf-8")))
    d["videos"] = [v for v in d["videos"] if v.get("kind") == "youtube"]
    return d


def save(d):
    tmp = DB.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DB)  # atomisk, tåler strømbrudd


def auth(f):
    @wraps(f)
    def wrapper(*a, **k):
        c = request.authorization
        if not c or c.password != PASSWORD:
            return Response("Logg inn", 401,
                            {"WWW-Authenticate": 'Basic realm="Signage admin"'})
        return f(*a, **k)
    return wrapper


# ---------- YouTube ----------
YT_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|embed/|shorts/|live/))([\w-]{11})")


def yt_id(s):
    s = s.strip()
    if re.fullmatch(r"[\w-]{11}", s):
        return s
    m = YT_RE.search(s)
    return m.group(1) if m else None


def yt_check(vid):
    """Returnerer (tittel, feilmelding). Feiler stille hvis YouTube ikke nås."""
    url = ("https://www.youtube.com/oembed?format=json&url="
           + quote(f"https://www.youtube.com/watch?v={vid}"))
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            return json.load(r).get("title", vid), None
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return vid, "kan ikke bygges inn (eieren har sperret det)"
        if e.code == 404:
            return vid, "fant ikke videoen"
    except Exception:
        pass
    return vid, None


# ---------- timeplan ----------
def parse_schedule(text):
    """Manuell reserve: linjer 'Mandag;06:00;Spinning' -> [[dag, tid, navn]]"""
    rows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) >= 3 and all(parts[:3]):
            rows.append(parts[:3])
    return rows


_cal = {"url": None, "cal": None, "at": 0.0}


def day_label(day, today):
    if day == today:
        return "I dag"
    if day == today + timedelta(days=1):
        return "I morgen"
    return f"{DAYS[day.weekday()]} {day.day}.{day.month}."


def to_dt(x, tz):
    if isinstance(x, datetime):
        return x.astimezone(tz) if x.tzinfo else x.replace(tzinfo=tz)
    return None


def calendar_rows(d):
    """Rader fra Google Calendar (iCal), eller None hvis ikke satt opp / utilgjengelig."""
    url = d["calendar_url"]
    if not url:
        return None
    if _cal["url"] != url:
        _cal.update(url=url, cal=None, at=0.0)
    if time.time() - _cal["at"] > 300:  # hent på nytt maks hvert 5. minutt
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "signage"})
            with urllib.request.urlopen(req, timeout=10) as r:
                _cal["cal"] = icalendar.Calendar.from_ical(r.read())
        except Exception as e:
            print("Kalenderfeil (bruker siste vellykkede kopi):", e)
        _cal["at"] = time.time()
    if _cal["cal"] is None:
        return None
    tz = ZoneInfo(TZ)
    now = datetime.now(tz)
    start = datetime.combine(now.date(), dtime.min, tz)
    end = start + timedelta(days=max(1, d["calendar_days"]))
    rows = []
    for e in recurring_ical_events.of(_cal["cal"]).between(start, end):
        if str(e.get("STATUS", "")).upper() == "CANCELLED":
            continue
        s = e["DTSTART"].dt
        sdt = to_dt(s, tz)
        if sdt is None:  # heldagshendelse
            day, t, key = s, "Hele dagen", datetime.combine(s, dtime.min, tz)
        else:
            en = to_dt(e["DTEND"].dt, tz) if "DTEND" in e else None
            if (en or sdt) < now:  # allerede ferdig i dag
                continue
            day, t, key = sdt.date(), sdt.strftime("%H:%M"), sdt
        name = str(e.get("SUMMARY", "")).strip() or "(uten tittel)"
        rows.append((key, [day_label(day, now.date()), t, name]))
    rows.sort(key=lambda r: r[0])
    return [r[1] for r in rows]


# ---------- API for visningen ----------
@app.get("/api/playlist")
def playlist():
    d = load()
    today = date.today().isoformat()
    videos = [{"id": v["ref"], "title": v.get("title", "")}
              for v in d["videos"] if v.get("enabled", True)]
    messages = [{"title": m["title"], "text": m["text"], "seconds": m["seconds"]}
                for m in d["messages"]
                if (not m["start"] or m["start"] <= today)
                and (not m["end"] or today <= m["end"])]
    rows = calendar_rows(d)
    if rows is None:
        rows = parse_schedule(d["schedule"])
    logo = None
    if d["logo_file"]:
        logo = {"src": f"/logo/{d['logo_file']}", "pos": d["logo_pos"],
                "opacity": round((100 - d["logo_transparency"]) / 100, 2),
                "size": d["logo_size"]}
    payload = {"shuffle": d["shuffle"], "videos": videos,
               "messages": messages, "rows": rows, "logo": logo,
               "volume": d["volume"], "captions": d["captions"]}
    payload["version"] = hashlib.md5(
        json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return jsonify(payload)


@app.get("/logo/<path:name>")
def logo_file(name):
    r = send_from_directory(LOGO_DIR, name)
    # SVG kan inneholde skript: tillat bare bruk som <img>
    r.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return r


# ---------- fjernstyring av avspilling ----------
CMDS = {"play", "pause", "resume", "stop", "next", "prev", "mute", "unmute"}
_lock = threading.Lock()
ctl = {"seq": int(time.time()), "cmds": [], "stopped": False, "muted": False,
       "status": {}}


@app.post("/admin/control")
@auth
def control():
    body = request.get_json(silent=True) or {}
    cmd, vid = body.get("cmd"), body.get("id")
    if cmd not in CMDS:
        abort(400)
    if cmd == "play" and not (isinstance(vid, str) and re.fullmatch(r"[\w-]{11}", vid)):
        abort(400)
    with _lock:
        ctl["seq"] += 1
        ctl["cmds"] = (ctl["cmds"] + [{"seq": ctl["seq"], "cmd": cmd, "id": vid}])[-20:]
        if cmd == "stop":
            ctl["stopped"] = True
        elif cmd in ("play", "resume", "next", "prev"):
            ctl["stopped"] = False
        elif cmd == "mute":
            ctl["muted"] = True
        elif cmd == "unmute":
            ctl["muted"] = False
    return jsonify(ok=True)


@app.get("/api/control")
def api_control():
    after = request.args.get("after", type=int, default=0)
    with _lock:
        return jsonify(seq=ctl["seq"], stopped=ctl["stopped"], muted=ctl["muted"],
                       cmds=[c for c in ctl["cmds"] if c["seq"] > after])


@app.post("/api/status")
def api_status():
    b = request.get_json(silent=True) or {}
    with _lock:
        ctl["status"] = {
            "state": str(b.get("state", ""))[:20],
            "id": str(b.get("id") or "")[:20],
            "title": str(b.get("title") or "")[:200],
            "pos": int(b.get("pos") or 0),
            "total": int(b.get("total") or 0),
            "video_ok": bool(b.get("videoOk", True)),
            "muted": bool(b.get("muted", False)),
            "blocked": bool(b.get("blocked", False)),
            "volume": int(b.get("volume") or 0),
            "at": time.time(),
        }
    return jsonify(ok=True)


@app.get("/admin/status")
@auth
def admin_status():
    with _lock:
        s = dict(ctl["status"])
    s["age"] = round(time.time() - s["at"], 1) if s.get("at") else None
    return jsonify(s)


# ---------- visning ----------
DISPLAY = """<!doctype html><html lang="no"><head><meta charset="utf-8">
<title>Skjerm</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
html,body{margin:0;height:100%;background:#000;color:#fff;overflow:hidden;
 font-family:system-ui,sans-serif;cursor:none}
#layout{display:grid;height:100%;gap:1.2vw;padding:1.2vw;box-sizing:border-box}
.with-video{grid-template-columns:2fr 1fr;--fs:1.5vw}
.no-video{grid-template-columns:1fr;--fs:2.2vw}
.no-video #video{display:none}
.solo #side{display:none}.solo{grid-template-columns:1fr}
#video{position:relative;background:#000;border-radius:1vw;overflow:hidden;min-height:0}
#player{position:absolute;inset:0;width:100%;height:100%}
#side{display:flex;gap:1.2vw;min-height:0;min-width:0}
.with-video #side{flex-direction:column}.no-video #side{flex-direction:row}
.panel{background:linear-gradient(135deg,#0f172a,#1e3a8a);border-radius:1vw;
 padding:2vw;box-sizing:border-box;overflow:hidden;min-height:0;min-width:0;
 display:flex;flex-direction:column}
#sched{flex:3}#msg{flex:2;justify-content:center}
.hidden{display:none}
#logo{position:fixed;display:none;z-index:10;pointer-events:none;height:auto}
.panel h2{font-size:calc(var(--fs)*1.4);margin:0 0 1vw;color:#fbbf24}
#msg h2{font-size:calc(var(--fs)*1.9);color:#fff;margin:0 0 1vw}
#msg p{font-size:calc(var(--fs)*1.3);margin:0;white-space:pre-line}
.scroll{overflow:hidden;flex:1;min-height:0}
.cols{display:flex;gap:2vw}
.with-video .cols{flex-direction:column}.no-video .cols{flex-direction:row}
.day{flex:1;margin-bottom:1vw}
.day h3{font-size:calc(var(--fs)*1.1);margin:0 0 .5vw;color:#93c5fd}
.row{font-size:var(--fs);margin:.4vw 0}.row b{color:#fbbf24;margin-right:1vw}
</style></head><body>
<div id="layout" class="no-video">
 <section id="video"><div id="player"></div></section>
 <section id="side"><div id="msg" class="panel hidden"></div><div id="sched" class="panel hidden"></div></section>
</div>
<img id="logo" alt="">
<script>
const $=id=>document.getElementById(id);
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e};
const layout=$('layout');
let data={videos:[],messages:[],rows:[],shuffle:false},version=null,order=[],pos=0;
let state='playing',lastSeq=null,booted=false,muted=false,forcedMute=false,startTimer=null;
let player=null,playerPromise=null,ytApi=null,videoOk=true,errStreak=0,stallTimer=null;
let msgTimer=null,msgIdx=-1,scrollTimer=null;
const cur=()=>order[pos];
function shuffled(a){a=[...a];for(let i=a.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[a[i],a[j]]=[a[j],a[i]];}return a}

/* ---------- layout og infopaneler ---------- */
function renderLayout(){
  const showVideo=order.length>0&&state!=='stopped'&&videoOk;
  const sideEmpty=!data.rows.length&&!data.messages.length;
  layout.className=(showVideo?'with-video':'no-video')+(showVideo&&sideEmpty?' solo':'');
  if(!order.length&&player){try{player.stopVideo()}catch(e){}}
}
function autoScroll(w){
  clearInterval(scrollTimer);let wait=80;
  scrollTimer=setInterval(()=>{
    if(w.scrollHeight<=w.clientHeight+2)return;
    if(wait>0){wait--;return;}
    w.scrollTop+=2;
    if(w.scrollTop+w.clientHeight>=w.scrollHeight-2){wait=80;w.scrollTop=0;}
  },50);
}
function renderSchedule(){
  const p=$('sched');
  if(!data.rows.length){p.classList.add('hidden');return;}
  p.classList.remove('hidden');
  const wrap=el('div','scroll'),cols=el('div','cols'),days={};
  data.rows.forEach(([dag,tid,navn])=>{
    if(!days[dag]){days[dag]=el('div','day');days[dag].append(el('h3','',dag));cols.append(days[dag]);}
    const r=el('div','row');r.append(el('b','',tid),document.createTextNode(navn));days[dag].append(r);
  });
  wrap.append(cols);p.replaceChildren(el('h2','','Timeplan'),wrap);autoScroll(wrap);
}
function cycleMsg(){
  clearTimeout(msgTimer);
  const p=$('msg');
  if(!data.messages.length){
    if(data.rows.length){p.classList.add('hidden');}
    else{p.classList.remove('hidden');p.replaceChildren(el('h2','','Velkommen'));}
    return;
  }
  p.classList.remove('hidden');
  msgIdx=(msgIdx+1)%data.messages.length;
  const m=data.messages[msgIdx];
  p.replaceChildren(el('h2','',m.title),el('p','',m.text));
  msgTimer=setTimeout(cycleMsg,m.seconds*1000);
}

function renderLogo(){
  const l=$('logo'),g=data.logo;
  if(!g){l.style.display='none';return;}
  if(!l.src.endsWith(g.src))l.src=g.src;
  l.onerror=()=>{l.style.display='none'};
  l.style.display='block';l.style.opacity=g.opacity;l.style.width=g.size+'vw';
  l.style.top=l.style.bottom=l.style.left=l.style.right='auto';l.style.transform='none';
  const [v,h]=g.pos.split('-');
  l.style[v]='2vw';
  if(h==='center'){l.style.left='50%';l.style.transform='translateX(-50%)';}
  else l.style[h]='2vw';
}

/* ---------- YouTube ---------- */
function loadYT(){
  if(ytApi)return ytApi;
  ytApi=new Promise((res,rej)=>{
    if(window.YT&&YT.Player)return res();
    window.onYouTubeIframeAPIReady=res;
    const s=document.createElement('script');s.src='https://www.youtube.com/iframe_api';
    s.onerror=rej;document.head.append(s);
  });
  return ytApi;
}
function ensurePlayer(){
  if(playerPromise)return playerPromise;
  playerPromise=loadYT().then(()=>new Promise(res=>{
    player=new YT.Player('player',{width:'100%',height:'100%',
      playerVars:{controls:0,rel:0,modestbranding:1,playsinline:1,disablekb:1,
        cc_load_policy:data.captions?1:0,origin:location.origin},
      events:{onReady:()=>{applyAudio();noCaptions();res();},onStateChange:onYT,onError:onYTError}});
  }));
  return playerPromise;
}
function playCurrent(){
  renderLayout();
  const v=cur();
  clearTimeout(stallTimer);
  if(!v||state==='stopped'||!videoOk)return;
  ensurePlayer().then(()=>{
    if(state==='stopped')return;
    applyAudio();
    player.loadVideoById(v.id);
    stallTimer=setTimeout(next,30000); // hvis videoen ikke kommer i gang
    clearTimeout(startTimer);
    startTimer=setTimeout(()=>{ // ikke i gang etter 4 s: trolig blokkert lyd, spill uten lyd i stedet
      if(state!=='playing'||forcedMute||muted||!data.volume)return;
      forcedMute=true;applyAudio();try{player.playVideo()}catch(e){}report();
    },4000);
    report();
  }).catch(()=>{
    videoOk=false;renderLayout();ytApi=null;playerPromise=null;
    setTimeout(()=>{videoOk=true;if(state==='playing')playCurrent();},60000);
  });
}
function applyAudio(){
  if(!player)return;
  try{
    if(muted||forcedMute||!data.volume)player.mute();
    else{player.unMute();player.setVolume(data.volume);}
  }catch(e){}
}
function noCaptions(){ // teksting av (uoffisiell, men utbredt metode)
  if(!player||data.captions)return;
  try{player.unloadModule('captions')}catch(e){}
  try{player.unloadModule('cc')}catch(e){}
}
function resetPlayer(){
  clearTimeout(stallTimer);clearTimeout(startTimer);
  if(player){try{player.destroy()}catch(e){}}
  player=null;playerPromise=null;
  const d=document.createElement('div');d.id='player';$('video').replaceChildren(d);
}
// ett klikk/tastetrykk på siden gir nettleseren lov til å spille av med lyd
['click','keydown'].forEach(t=>document.addEventListener(t,()=>{
  if(forcedMute){forcedMute=false;applyAudio();report();}
}));
function onYT(e){
  if(e.data===YT.PlayerState.PLAYING){
    errStreak=0;clearTimeout(stallTimer);clearTimeout(startTimer);noCaptions();
    const dur=player.getDuration();
    if(dur>0)stallTimer=setTimeout(next,(dur+15)*1000); // sikkerhetsnett; ingen for direktesendinger
  }else if(e.data===YT.PlayerState.ENDED){next();}
}
function onYTError(){
  errStreak++;
  if(errStreak>=Math.max(1,order.length)){ // alt feiler: skjul video og prøv igjen om 5 min
    errStreak=0;videoOk=false;renderLayout();clearTimeout(stallTimer);
    setTimeout(()=>{videoOk=true;if(state==='playing')playCurrent();},300000);
  }else next();
}
function advance(dir){
  if(!order.length)return;
  const lastId=cur().id;
  pos+=dir;
  if(pos>=order.length){
    pos=0;
    if(data.shuffle){order=shuffled(order);
      if(order.length>1&&order[0].id===lastId)[order[0],order[1]]=[order[1],order[0]];}
  }
  if(pos<0)pos=order.length-1;
  playCurrent();
}
const next=()=>{if(state==='playing')advance(1)};

/* ---------- kommandoer fra admin ---------- */
function handle(c){
  if(c.cmd==='play'){
    const i=order.findIndex(v=>v.id===c.id);if(i<0)return;
    pos=i;state='playing';playCurrent();
  }else if(c.cmd==='next'){state='playing';advance(1);}
  else if(c.cmd==='prev'){state='playing';advance(-1);}
  else if(c.cmd==='pause'){
    if(state==='playing'){state='paused';clearTimeout(stallTimer);clearTimeout(startTimer);if(player)player.pauseVideo();}
  }else if(c.cmd==='resume'){
    if(state==='paused'){state='playing';if(player)player.playVideo();else playCurrent();}
    else if(state==='stopped'){state='playing';playCurrent();}
  }else if(c.cmd==='mute'){muted=true;applyAudio();}
  else if(c.cmd==='unmute'){muted=false;applyAudio();}
  else if(c.cmd==='stop'){
    state='stopped';clearTimeout(stallTimer);clearTimeout(startTimer);
    if(player){try{player.stopVideo()}catch(e){}}
    renderLayout();
  }
  report();
}
async function poll(){
  try{
    const r=await(await fetch('/api/control?after='+(lastSeq===null?999999999999:lastSeq),{cache:'no-store'})).json();
    if(lastSeq===null){lastSeq=r.seq;state=r.stopped?'stopped':'playing';muted=!!r.muted;return;}
    for(const c of r.cmds){lastSeq=Math.max(lastSeq,c.seq);handle(c);}
  }catch(e){}
}
function report(){
  const v=cur();
  fetch('/api/status',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({state,id:v?v.id:null,title:v?v.title:null,pos:pos+1,total:order.length,videoOk,
      muted:muted||forcedMute||!data.volume,blocked:forcedMute,volume:data.volume})
  }).catch(()=>{});
}

/* ---------- data ---------- */
function applyData(d){
  const keep=order.length?cur().id:null;
  const capsChanged=booted&&d.captions!==data.captions;
  data=d;
  if(capsChanged)resetPlayer(); // teksting-valget gjelder bare for nye avspillere
  order=d.shuffle?shuffled(d.videos):[...d.videos];
  const i=keep?order.findIndex(v=>v.id===keep):-1;
  pos=i>=0?i:0;
  renderSchedule();cycleMsg();renderLayout();renderLogo();
  if(booted&&state==='playing'&&order.length&&(i<0||capsChanged))playCurrent(); // aktiv video borte, første video lagt til, eller teksting endret
  else applyAudio();
}
async function refresh(){
  try{
    const d=await(await fetch('/api/playlist',{cache:'no-store'})).json();
    if(d.version!==version){version=d.version;applyData(d);}
  }catch(e){}
}
(async()=>{
  await refresh();await poll();
  booted=true;
  renderLayout();
  if(state==='playing')playCurrent();
  setInterval(poll,1500);setInterval(refresh,60000);setInterval(report,3000);
  setTimeout(()=>location.reload(),6*3600*1000);
})();
</script></body></html>"""


@app.get("/display")
def display():
    return render_template_string(DISPLAY)


# ---------- admin ----------
ADMIN = """<!doctype html><html lang="no"><head><meta charset="utf-8">
<title>Signage admin</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem}
section{border:1px solid #ccc;border-radius:8px;padding:1rem;margin-bottom:1.5rem}
li{margin:.4rem 0}input,textarea{font:inherit;margin:.2rem 0;max-width:100%}
textarea{width:100%}button{font:inherit;cursor:pointer}.off{opacity:.5}
form.inline{display:inline}#now{font-weight:600;margin-bottom:.6rem}
.ctl button{font-size:1.2rem;padding:.3rem .8rem}</style></head><body>
<h1>Signage admin</h1>
<p><a href="/display" target="_blank">Åpne visning</a></p>

<section><h2>Avspilling nå</h2>
<div id="now">Henter status …</div>
<div class="ctl">
 <button onclick="send('prev')" title="Forrige">⏮</button>
 <button onclick="send('pause')" title="Pause">⏸</button>
 <button onclick="send('resume')" title="Fortsett / start">▶</button>
 <button onclick="send('stop')" title="Stopp (skjuler video, viser bare timeplan og beskjeder)">⏹</button>
 <button onclick="send('next')" title="Neste">⏭</button>
 <button onclick="send('mute')" title="Lyd av">🔇</button>
 <button onclick="send('unmute')" title="Lyd på">🔊</button>
</div></section>

<section><h2>Videoer (YouTube)</h2>
<ol>{% for v in d.videos %}
<li class="{{ '' if v.enabled else 'off' }}">{{ v.title }}
 {% if v.enabled %}<button onclick="send('play','{{ v.ref }}')">spill nå</button>{% endif %}
 {% for a,l in [('up','↑'),('down','↓'),('toggle','av/på'),('delete','slett')] %}
 <form class="inline" method="post" action="/admin/video/{{ v.id }}/{{ a }}"><button>{{ l }}</button></form>
 {% endfor %}</li>{% else %}<li>Ingen videoer ennå. Timeplan og beskjeder vises alene på skjermen.</li>{% endfor %}</ol>
<form method="post" action="/admin/youtube">
<textarea name="urls" rows="3" placeholder="Lim inn YouTube-lenker, én per linje" required></textarea><br>
<button>Legg til fra YouTube</button></form></section>

<section><h2>Innstillinger</h2>
<form method="post" action="/admin/settings">
<label><input type="checkbox" name="shuffle" {{ 'checked' if d.shuffle }}> Spill videoer i tilfeldig rekkefølge
 (ellers rekkefølgen over)</label><br>
<label><input type="checkbox" name="captions" {{ 'checked' if d.captions }}> Vis teksting på videoene
 (av som standard)</label><br>
Volum <input type="range" name="volume" min="0" max="100" step="5" value="{{ d.volume }}"
 oninput="this.nextElementSibling.textContent=this.value+' %'"><span>{{ d.volume }} %</span>
 <small>(0 = ingen lyd)</small><br>
Google Calendar, hemmelig iCal-adresse:<br>
<input type="password" name="calendar_url" value="{{ d.calendar_url }}" style="width:100%"
 placeholder="https://calendar.google.com/calendar/ical/.../basic.ics"><br>
Vis <input type="number" name="days" value="{{ d.calendar_days }}" min="1" max="7" style="width:4rem"> dager frem
<button>Lagre</button></form></section>

<section><h2>Beskjeder</h2>
<ul>{% for m in d.messages %}<li><b>{{ m.title }}</b> – {{ m.text }}
 ({{ m.start or 'alltid' }} → {{ m.end or 'ingen slutt' }}, {{ m.seconds }} s)
 <form class="inline" method="post" action="/admin/message/{{ m.id }}/delete"><button>slett</button></form></li>
{% else %}<li>Ingen beskjeder</li>{% endfor %}</ul>
<form method="post" action="/admin/message">
<input name="title" placeholder="Tittel" required><br>
<textarea name="text" rows="3" placeholder="Tekst"></textarea><br>
Fra <input type="date" name="start"> til <input type="date" name="end">
Sekunder <input type="number" name="seconds" value="10" min="3" style="width:5rem">
<button>Legg til</button></form></section>

<section><h2>Logo</h2>
{% if d.logo_file %}<img src="/logo/{{ d.logo_file }}" alt="" style="max-height:80px;max-width:200px;background:#888;padding:4px;margin-bottom:.5rem"><br>{% endif %}
<form method="post" action="/admin/logo" enctype="multipart/form-data">
<input type="file" name="file" accept="image/png,image/jpeg,image/webp,image/gif,image/svg+xml"><br>
Plassering
<select name="pos">{% for k, l in POS %}<option value="{{ k }}" {{ 'selected' if d.logo_pos == k }}>{{ l }}</option>{% endfor %}</select><br>
Gjennomsiktighet
<input type="range" name="transparency" min="0" max="90" step="5" value="{{ d.logo_transparency }}"
 oninput="this.nextElementSibling.textContent=this.value+' %'"><span>{{ d.logo_transparency }} %</span><br>
Størrelse <input type="number" name="size" value="{{ d.logo_size }}" min="3" max="40" style="width:4rem"> % av skjermbredden<br>
{% if d.logo_file %}<label><input type="checkbox" name="remove"> Fjern logo</label><br>{% endif %}
<button>Lagre logo</button></form></section>

<section><h2>Manuell timeplan (reserve)</h2>
<small>Brukes bare hvis Google Calendar ikke er satt opp eller ikke kan hentes.</small>
<form method="post" action="/admin/schedule">
<textarea name="schedule" rows="6" placeholder="Mandag;06:00;Spinning">{{ d.schedule }}</textarea><br>
<button>Lagre</button></form></section>

<script>
const LABEL = {playing: 'Spiller', paused: 'Pauset', stopped: 'Stoppet'};
async function send(cmd, id) {
  await fetch('/admin/control', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({cmd: cmd, id: id})});
  document.getElementById('now').textContent = 'Sendt, venter på skjermen …';
  setTimeout(poll, 2200);
}
async function poll() {
  const box = document.getElementById('now');
  try {
    const s = await (await fetch('/admin/status')).json();
    if (s.age === null || s.age > 15) {
      box.textContent = 'Skjermen er ikke tilkoblet' + (s.age ? ' (sist sett for ' + Math.round(s.age) + ' s siden)' : '');
      return;
    }
    let t = LABEL[s.state] || s.state;
    if (s.state !== 'stopped' && s.title) t += ': ' + s.title + ' (' + s.pos + ' av ' + s.total + ')';
    if (s.state !== 'stopped' && s.total > 0)
      t += ' · ' + (s.blocked ? 'lyd blokkert av nettleseren (se README)' : (s.muted || !s.volume ? 'lyd av' : 'lyd ' + s.volume + ' %'));
    if (s.total === 0) t = 'Ingen videoer lagt til';
    if (!s.video_ok) t += ' – YouTube utilgjengelig, prøver igjen snart';
    box.textContent = t;
  } catch (e) { box.textContent = 'Får ikke kontakt med serveren'; }
}
setInterval(poll, 2000); poll();
</script>
</body></html>"""


@app.get("/admin")
@auth
def admin():
    return render_template_string(ADMIN, d=load(), POS=LOGO_POS)


@app.post("/admin/youtube")
@auth
def add_youtube():
    d = load()
    have = {v.get("ref") for v in d["videos"]}
    errors = []
    for line in request.form.get("urls", "").splitlines():
        line = line.strip()
        if not line:
            continue
        ytid = yt_id(line)
        if not ytid:
            errors.append(f"{line}: ikke en gyldig YouTube-lenke")
            continue
        if ytid in have:
            continue
        title, err = yt_check(ytid)
        if err:
            errors.append(f"{line}: {err}")
            continue
        have.add(ytid)
        d["videos"].append({"id": uuid4().hex[:8], "kind": "youtube", "ref": ytid,
                            "enabled": True, "title": title})
    save(d)
    if errors:
        return Response("Noen lenker ble ikke lagt til:\n" + "\n".join(errors)
                        + "\n\nGå tilbake til /admin", 400,
                        mimetype="text/plain; charset=utf-8")
    return redirect("/admin")


@app.post("/admin/video/<vid>/<action>")
@auth
def video_action(vid, action):
    d = load()
    vs = d["videos"]
    idx = next((i for i, v in enumerate(vs) if v["id"] == vid), None)
    if idx is None:
        abort(404)
    if action == "up" and idx > 0:
        vs[idx - 1], vs[idx] = vs[idx], vs[idx - 1]
    elif action == "down" and idx < len(vs) - 1:
        vs[idx + 1], vs[idx] = vs[idx], vs[idx + 1]
    elif action == "toggle":
        vs[idx]["enabled"] = not vs[idx].get("enabled", True)
    elif action == "delete":
        vs.pop(idx)
    save(d)
    return redirect("/admin")


@app.post("/admin/logo")
@auth
def set_logo():
    d = load()
    pos = request.form.get("pos", "bottom-right")
    if pos not in dict(LOGO_POS):
        abort(400)
    d["logo_pos"] = pos
    d["logo_transparency"] = min(90, max(0, int(request.form.get("transparency") or 50)))
    d["logo_size"] = min(40, max(3, int(request.form.get("size") or 10)))
    old = d["logo_file"]
    f = request.files.get("file")
    if request.form.get("remove"):
        d["logo_file"] = ""
    elif f and f.filename:
        ext = Path(f.filename).suffix.lower()
        if ext not in LOGO_EXT:
            abort(400, "Ugyldig bildefil (bruk png, jpg, webp, gif eller svg)")
        name = f"{uuid4().hex[:8]}{ext}"
        f.save(LOGO_DIR / name)
        d["logo_file"] = name
    if old and old != d["logo_file"]:
        (LOGO_DIR / old).unlink(missing_ok=True)
    save(d)
    return redirect("/admin")


@app.post("/admin/settings")
@auth
def settings():
    d = load()
    d["shuffle"] = request.form.get("shuffle") == "on"
    url = request.form.get("calendar_url", "").strip().replace("webcal://", "https://", 1)
    if url and not url.startswith(("http://", "https://")):
        abort(400, "Kalender-adressen må starte med https://")
    d["calendar_url"] = url
    d["calendar_days"] = min(7, max(1, int(request.form.get("days") or 3)))
    d["volume"] = min(100, max(0, int(request.form.get("volume") or 0)))
    d["captions"] = request.form.get("captions") == "on"
    save(d)
    return redirect("/admin")


@app.post("/admin/message")
@auth
def add_message():
    d = load()
    d["messages"].append({
        "id": uuid4().hex[:8],
        "title": request.form["title"],
        "text": request.form.get("text", ""),
        "start": request.form.get("start", ""),
        "end": request.form.get("end", ""),
        "seconds": max(3, int(request.form.get("seconds") or 10)),
    })
    save(d)
    return redirect("/admin")


@app.post("/admin/message/<mid>/delete")
@auth
def delete_message(mid):
    d = load()
    d["messages"] = [m for m in d["messages"] if m["id"] != mid]
    save(d)
    return redirect("/admin")


@app.post("/admin/schedule")
@auth
def set_schedule():
    d = load()
    d["schedule"] = request.form.get("schedule", "")
    save(d)
    return redirect("/admin")


if __name__ == "__main__":
    import logging
    from waitress import serve
    if PASSWORD == "endre-meg":
        print("ADVARSEL: sett ADMIN_PASSWORD før du setter dette i drift!")
    logging.basicConfig(level=logging.INFO)
    print("Server kjører på http://localhost:8080 (avslutt med Ctrl+C)")
    serve(app, host="0.0.0.0", port=8080)