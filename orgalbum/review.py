"""삭제 전 검토 화면: 로컬 웹서버(127.0.0.1)를 띄워 브라우저에서 확인/수정 후 실행.

- 그룹별로 남길 사진/지울 사진을 클릭으로 바꾸고, 그룹 전체를 건너뛸 수 있다.
- 사진을 크게 보며(←/→, 스페이스) 비교할 수 있다.
- '삭제 실행'을 누르면 수정된 계획대로 정리하고, 결과를 화면에 보여준다.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, List, Optional
from urllib.parse import urlparse

from . import features
from .plan import save_json, summarize
from .report import _thumb_name


class ReviewSession:
    def __init__(self, plan: dict, run_dir: str):
        self.plan = plan
        self.run_dir = run_dir
        self.paths: List[str] = []
        self.view = self._build_view()
        self.decision: Optional[dict] = None
        self.decided = threading.Event()
        self.status = {"state": "review", "log": []}
        self.status_seen = threading.Event()
        self.token = secrets.token_hex(8)

    def _add(self, d: dict, **extra) -> dict:
        self.paths.append(d["path"])
        return dict(d, id=len(self.paths) - 1, **extra)

    def _build_view(self) -> dict:
        groups = []
        for g in self.plan["groups"]:
            members = [self._add(g["keep"], state="keep", primary=True)]
            members += [self._add(r, state="remove", primary=False) for r in g["remove"]]
            groups.append({"kind": g["kind"], "distance": g.get("distance", 0), "members": members})
        junk = [self._add(j["item"], state="remove", reasons=j["reasons"]) for j in self.plan.get("junk", [])]
        return {"mode": self.plan["mode"], "root": self.plan["root"], "groups": groups, "junk": junk}

    def final_plan(self, decision: dict) -> dict:
        """브라우저에서 받은 결정으로 새 계획을 만든다."""
        by_id = {}
        for g in self.view["groups"]:
            for m in g["members"]:
                by_id[m["id"]] = m
        for j in self.view["junk"]:
            by_id[j["id"]] = j

        def clean(m):
            return {k: v for k, v in m.items() if k not in ("id", "state", "primary", "reasons")}

        groups = []
        for g_dec, g_view in zip(decision.get("groups", []), self.view["groups"]):
            if g_dec.get("skip"):
                continue
            states = {int(m["id"]): m["state"] for m in g_dec["members"]}
            kept = [m for m in g_view["members"] if states.get(m["id"]) == "keep"]
            removed = [m for m in g_view["members"] if states.get(m["id"]) == "remove"]
            if not kept or not removed:
                continue
            primary = next((m for m in kept if m["id"] == g_dec.get("primary")), kept[0])
            groups.append({
                "kind": g_view["kind"], "distance": g_view["distance"],
                "keep": clean(primary), "remove": [clean(m) for m in removed],
            })
        junk_ids = {int(j["id"]) for j in decision.get("junk", []) if j.get("remove")}
        junk = [{"item": clean(j), "reasons": j["reasons"]} for j in self.view["junk"] if j["id"] in junk_ids]
        plan = dict(self.plan, groups=groups, junk=junk, reviewed=True)
        return summarize(plan)


def _handler(sess: ReviewSession):
    page = _PAGE.replace("__TOKEN__", sess.token)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store" if "json" in ctype else "max-age=3600")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _image(self, idx: int, kind: str):
            if not (0 <= idx < len(sess.paths)):
                return self._send(404, b"")
            src = sess.paths[idx]
            sub, edge = ("thumbs", 240) if kind == "thumb" else ("previews", 1800)
            dst = os.path.join(sess.run_dir, sub, _thumb_name(src))
            if not os.path.exists(dst) and not features.make_thumbnail(src, dst, edge=edge):
                return self._send(404, b"")
            with open(dst, "rb") as f:
                self._send(200, f.read(), "image/jpeg")

        def do_GET(self):
            u = urlparse(self.path)
            parts = u.path.strip("/").split("/")
            if u.path == "/":
                return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            if u.path == "/api/plan":
                return self._json(sess.view)
            if u.path == "/api/status":
                if sess.status["state"] == "done":
                    sess.status_seen.set()
                return self._json(sess.status)
            if len(parts) == 2 and parts[0] in ("thumb", "full") and parts[1].isdigit():
                return self._image(int(parts[1]), parts[0])
            self._send(404, b"")

        def do_POST(self):
            if self.headers.get("X-Token") != sess.token:
                return self._json({"error": "forbidden"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            u = urlparse(self.path).path
            if u in ("/api/apply", "/api/save") and not sess.decided.is_set():
                sess.decision = {"action": u.rsplit("/", 1)[1], "data": body}
                sess.status = {"state": "applying" if u.endswith("apply") else "saving", "log": []}
                sess.decided.set()
                return self._json({"ok": True})
            self._json({"error": "already decided"}, 409)

    return H


def run_review(plan: dict, run_dir: str, apply_fn: Callable[[dict, Callable[[str], None]], None],
               open_browser: bool = True, port: int = 0, log=print, timeout: Optional[float] = None) -> Optional[dict]:
    """검토 화면을 띄우고 사용자의 결정을 기다린다. 실행하면 최종 계획을 돌려준다(저장만 하면 None)."""
    sess = ReviewSession(plan, run_dir)
    srv = ThreadingHTTPServer(("127.0.0.1", port), _handler(sess))
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    log(f"검토 화면: {url}")
    log("  브라우저에서 확인 후 '삭제 실행'을 누르세요. (터미널에서 Ctrl+C = 취소)")
    if open_browser:
        webbrowser.open(url)
    try:
        if not sess.decided.wait(timeout):
            log("  검토 시간 초과")
            return None
        final = sess.final_plan(sess.decision["data"])
        save_json(final, os.path.join(run_dir, "plan.reviewed.json"))
        if sess.decision["action"] == "save":
            msg = f"검토 결과만 저장했습니다. 나중에 실행: orgalbum apply \"{os.path.join(run_dir, 'plan.reviewed.json')}\""
            log(msg)
            sess.status = {"state": "done", "log": [msg]}
            sess.status_seen.wait(5)
            return None
        lines: List[str] = []

        def tee(m: str = ""):
            log(m)
            lines.append(m)
            sess.status["log"] = list(lines)

        try:
            apply_fn(final, tee)
        except Exception as e:  # 실행 오류도 화면에 보여준다
            tee(f"오류: {e}")
        sess.status = {"state": "done", "log": lines}
        sess.status_seen.wait(5)
        return final
    finally:
        time.sleep(0.2)
        srv.shutdown()
        srv.server_close()


_PAGE = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>orgalbum 검토</title>
<style>
:root{--bg:#fff;--fg:#111;--mut:#777;--card:#f4f4f6;--keep:#1f9d3a;--rm:#d93025;--bar:#ffffffee}
@media (prefers-color-scheme:dark){:root{--bg:#1c1c1e;--fg:#eee;--mut:#999;--card:#2a2a2d;--bar:#1c1c1eee}}
*{box-sizing:border-box}
body{margin:0;font:14px -apple-system,system-ui,sans-serif;background:var(--bg);color:var(--fg)}
header{position:sticky;top:0;z-index:5;background:var(--bar);backdrop-filter:blur(8px);padding:10px 16px;border-bottom:1px solid #8883;display:flex;flex-wrap:wrap;gap:8px;align-items:center}
header .sum{font-weight:600;margin-right:auto}
button{font:inherit;border:1px solid #8886;background:var(--card);color:var(--fg);border-radius:8px;padding:6px 12px;cursor:pointer}
button.on{background:var(--fg);color:var(--bg)}
button.go{background:var(--rm);color:#fff;border-color:var(--rm);font-weight:600}
main{padding:8px 16px 80px}
.help{color:var(--mut);margin:8px 0}
section{background:var(--card);border-radius:12px;padding:10px;margin:12px 0}
section.skip{opacity:.45}
section h3{margin:0 0 8px;font-size:14px;display:flex;gap:8px;align-items:center}
section h3 .sp{margin-left:auto}
.row{display:flex;flex-wrap:wrap;gap:10px}
.t{width:200px;cursor:pointer;position:relative}
.t img{width:200px;height:200px;object-fit:contain;background:#8882;border-radius:8px;outline:4px solid transparent;outline-offset:-4px;display:block}
.t.keep img{outline-color:var(--keep)} .t.remove img{outline-color:var(--rm);opacity:.6}
.badge{position:absolute;top:6px;left:6px;padding:2px 7px;border-radius:6px;color:#fff;font-size:12px;font-weight:700}
.keep .badge{background:var(--keep)} .remove .badge{background:var(--rm)}
.zoom{position:absolute;top:6px;right:6px;background:#0008;color:#fff;border:0;border-radius:6px;padding:2px 7px}
.meta{font-size:12px;color:var(--mut);margin-top:4px;line-height:1.35;word-break:break-all}
.meta b{color:var(--fg)}
#lb{position:fixed;inset:0;background:#000e;display:none;z-index:10;flex-direction:column;align-items:center;justify-content:center;color:#fff}
#lb img{max-width:96vw;max-height:84vh;object-fit:contain}
#lb .cap{margin-top:10px;text-align:center}
#lb .cap b.k{color:#5d5} #lb .cap b.r{color:#f66}
#more{display:block;margin:16px auto}
#done{white-space:pre-wrap;background:var(--card);padding:16px;border-radius:12px}
</style></head><body>
<header>
  <span class="sum" id="sum">불러오는 중…</span>
  <span id="tabs"></span>
  <button onclick="saveOnly()">나중에 (저장만)</button>
  <button class="go" id="go" onclick="applyAll()">삭제 실행</button>
</header>
<main id="main">
<p class="help">초록 = 남김, 빨강 = 삭제. <b>사진을 클릭</b>하면 남김/삭제가 바뀝니다. 🔍 또는 더블클릭으로 크게 보기 (←/→ 이동, 스페이스 = 남김/삭제 전환, Esc 닫기).
각 그룹에서 최소 한 장은 남습니다.</p>
<div id="list"></div><button id="more" onclick="render(true)">더 보기</button>
</main>
<div id="lb" onclick="if(event.target.id==='lb')closeLb()"><img id="lbimg"><div class="cap" id="lbcap"></div></div>
<script>
const TOKEN="__TOKEN__";
let V, tab="all", shown=0, lbList=[], lbIdx=0;
const PAGE=80;
const fmtB=n=>n>=1e9?(n/1e9).toFixed(2)+"GB":n>=1e6?(n/1e6).toFixed(1)+"MB":(n/1e3).toFixed(0)+"KB";
const kindName={exact:"완전 중복",similar:"비슷한 사진"};
const scoreName={res:"해상도",focus:"초점",face:"얼굴",aesthetic:"AI미적",exposure:"노출",size:"용량"};
function esc(s){return String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
async function load(){
  V=await (await fetch("/api/plan")).json();
  V.groups.forEach((g,i)=>{g.i=i;g.skip=false;g.primary=g.members[0].id});
  V.junk.forEach(j=>j.remove=true);
  tabs(); render(); upd();
}
function tabs(){
  const c={all:V.groups.length+V.junk.length,exact:V.groups.filter(g=>g.kind=="exact").length,
    similar:V.groups.filter(g=>g.kind=="similar").length,junk:V.junk.length};
  const names={all:"전체",exact:"완전 중복",similar:"비슷한 사진",junk:"의미 없는 사진"};
  document.getElementById("tabs").innerHTML=Object.keys(names).map(k=>
    `<button class="${tab==k?"on":""}" onclick="setTab('${k}')">${names[k]} ${c[k]}</button>`).join(" ");
}
function setTab(t){tab=t;tabs();render()}
function items(){
  const out=[];
  if(tab=="all"||tab=="exact"||tab=="similar") V.groups.forEach(g=>{if(tab=="all"||g.kind==tab)out.push({g})});
  if(tab=="all"||tab=="junk"){ if(V.junk.length) out.push({junk:true}); }
  return out;
}
function meta(m){
  let s=`${m.width}×${m.height} · ${fmtB(m.size)}`;
  if(m.taken) s+=`<br>${m.taken}`;
  let q=[`초점 ${m.focus}`];
  if(m.faces) q.push(`얼굴 ${m.faces}${m.face_q!=null?" ("+m.face_q.toFixed(2)+")":""}`);
  if(m.aesthetic!=null) q.push(`AI ${m.aesthetic.toFixed(2)}`);
  if(m.exposure<0.95) q.push(`노출 ${m.exposure}`);
  s+="<br>"+q.join(" · ");
  if(m.score){const tot=Object.entries(m.score).map(([k,v])=>`${scoreName[k]||k} ${v.toFixed(2)}`).join(" · ");s+=`<br><span title="그룹 내 상대 점수">${tot}</span>`}
  if(m.reasons) s+=`<br><b>${esc(m.reasons.join(", "))}</b>`;
  return s+`<br>${esc(m.name)}`;
}
function tile(m,ctx){
  const st=ctx=="junk"?(m.remove?"remove":"keep"):m.state;
  const label=st=="keep"?(ctx!="junk"&&ctx.primary==m.id?"남김 ★":"남김"):"삭제";
  return `<div class="t ${st}" data-id="${m.id}" onclick="tog(${m.id})" ondblclick="openLb(${m.id})">
   <img loading="lazy" src="/thumb/${m.id}"><span class="badge">${label}</span>
   <button class="zoom" onclick="event.stopPropagation();openLb(${m.id})">🔍</button>
   <div class="meta">${meta(m)}</div></div>`;
}
function groupHtml(g){
  return `<section id="g${g.i}" class="${g.skip?"skip":""}"><h3>#${g.i+1} ${kindName[g.kind]}${g.kind=="similar"?` <small>(차이 ${g.distance})</small>`:""}
   <span class="sp"></span><button onclick="skipG(${g.i})">${g.skip?"건너뛰기 취소":"이 그룹 건너뛰기"}</button></h3>
   <div class="row">${g.members.map(m=>tile(m,g)).join("")}</div></section>`;
}
function junkHtml(){
  return `<section id="junk"><h3>의미 없는 사진 후보 ${V.junk.length}장 <span class="sp"></span>
   <button onclick="allJunk(true)">모두 삭제</button><button onclick="allJunk(false)">모두 남김</button></h3>
   <div class="row">${V.junk.map(j=>tile(j,"junk")).join("")}</div></section>`;
}
function render(more){
  const list=document.getElementById("list"), its=items();
  if(!more){list.innerHTML="";shown=0}
  const html=its.slice(shown,shown+PAGE).map(x=>x.junk?junkHtml():groupHtml(x.g)).join("");
  list.insertAdjacentHTML("beforeend",html); shown+=PAGE;
  document.getElementById("more").style.display=shown<its.length?"block":"none";
}
function find(id){
  for(const g of V.groups) for(const m of g.members) if(m.id==id) return {g,m};
  for(const j of V.junk) if(j.id==id) return {j};
}
function rerenderG(g){const el=document.getElementById("g"+g.i); if(el) el.outerHTML=groupHtml(g)}
function rerenderJ(){const el=document.getElementById("junk"); if(el) el.outerHTML=junkHtml()}
function tog(id){
  const f=find(id);
  if(f.j){f.j.remove=!f.j.remove;rerenderJ();upd();return}
  const {g,m}=f;
  if(m.state=="keep"){
    if(g.members.filter(x=>x.state=="keep").length<=1){
      // 유일하게 남는 사진을 누르면: 이 사진은 삭제하고, 다음 사진을 남김으로 (대표 교체)
      const other=g.members.find(x=>x.id!=id); other.state="keep"; g.primary=other.id; m.state="remove";
    } else { m.state="remove"; if(g.primary==id) g.primary=g.members.find(x=>x.state=="keep").id; }
  } else { m.state="keep"; if(!g.members.some(x=>x.state=="keep"&&x.id==g.primary)) g.primary=id; }
  rerenderG(g); upd(); if(lbList.length) showLb();
}
function skipG(i){const g=V.groups[i];g.skip=!g.skip;rerenderG(g);upd()}
function allJunk(v){V.junk.forEach(j=>j.remove=v);rerenderJ();upd()}
function upd(){
  let n=0,b=0;
  V.groups.forEach(g=>{if(!g.skip)g.members.forEach(m=>{if(m.state=="remove"){n++;b+=m.size}})});
  V.junk.forEach(j=>{if(j.remove){n++;b+=j.size}});
  document.getElementById("sum").textContent=`삭제 예정 ${n}장 · ${fmtB(b)}`;
  document.getElementById("go").textContent=`${n}장 삭제 실행`;
}
function openLb(id){
  const f=find(id);
  lbList=f.j?V.junk.map(j=>j.id):f.g.members.map(m=>m.id); lbIdx=lbList.indexOf(id);
  document.getElementById("lb").style.display="flex"; showLb();
}
function showLb(){
  const id=lbList[lbIdx], f=find(id), m=f.m||f.j;
  const rm=f.j?f.j.remove:m.state=="remove";
  document.getElementById("lbimg").src="/full/"+id;
  document.getElementById("lbcap").innerHTML=`${lbIdx+1}/${lbList.length} · <b class="${rm?"r":"k"}">${rm?"삭제":"남김"}</b> · ${meta(m).replace(/<br>/g," · ")}`;
}
function closeLb(){document.getElementById("lb").style.display="none";lbList=[]}
document.addEventListener("keydown",e=>{
  if(!lbList.length) return;
  if(e.key=="Escape") closeLb();
  else if(e.key=="ArrowRight"){lbIdx=(lbIdx+1)%lbList.length;showLb()}
  else if(e.key=="ArrowLeft"){lbIdx=(lbIdx-1+lbList.length)%lbList.length;showLb()}
  else if(e.key==" "){e.preventDefault();tog(lbList[lbIdx])}
});
function decision(){
  return {groups:V.groups.map(g=>({skip:g.skip,primary:g.primary,members:g.members.map(m=>({id:m.id,state:m.state}))})),
          junk:V.junk.map(j=>({id:j.id,remove:j.remove}))};
}
async function post(url){
  return fetch(url,{method:"POST",headers:{"Content-Type":"application/json","X-Token":TOKEN},body:JSON.stringify(decision())});
}
async function applyAll(){
  const n=document.getElementById("go").textContent;
  const where=V.mode=="photos"?"사진 앱에서 삭제합니다 (확인창이 한 번 뜹니다). '최근 삭제된 항목'에서 30일간 복구 가능":"격리 폴더(또는 휴지통)로 옮깁니다. orgalbum undo 로 복구 가능";
  if(!confirm(`${n}?\n${where}`)) return;
  await post("/api/apply"); poll("정리 중… (사진 앱 확인창이 떴다면 '삭제'를 눌러 주세요)");
}
async function saveOnly(){await post("/api/save"); poll("저장 중…")}
async function poll(msg){
  document.querySelector("header").style.display="none";
  const main=document.getElementById("main"); main.innerHTML=`<p id="done">${msg}</p>`;
  for(;;){
    let s; try{s=await (await fetch("/api/status")).json()}catch(e){break}
    document.getElementById("done").textContent=(s.state=="done"?"완료\n\n":msg+"\n\n")+s.log.join("\n");
    if(s.state=="done") break;
    await new Promise(r=>setTimeout(r,700));
  }
}
load();
</script></body></html>
"""
