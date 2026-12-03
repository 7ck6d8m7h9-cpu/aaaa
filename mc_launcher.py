#!/usr/bin/env python3
"""マイクラ Java+統合版 サーバー管理ソフト (Paper + Geyser + Floodgate)
使い方: python mc_launcher.py  →  ブラウザで http://localhost:8765
必要: Python 3.8+ / Java 21+ （追加のpipインストール不要）"""
import json, os, re, shutil, subprocess, sys, threading, time, urllib.request, webbrowser, zipfile
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
ROOT, BK = os.path.join(BASE, "mc-server"), os.path.join(BASE, "backups")
UI_PORT = 8765
DL = "https://download.geysermc.org/v2/projects/%s/versions/latest/builds/latest/downloads/spigot"
PLUGINS = (("Geyser-Spigot.jar", DL % "geyser"), ("Floodgate-Spigot.jar", DL % "floodgate"))
FLAGS = ("-XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=200 -XX:+UnlockExperimentalVMOptions "
         "-XX:+DisableExplicitGC -XX:+AlwaysPreTouch -XX:G1NewSizePercent=30 -XX:G1MaxNewSizePercent=40 "
         "-XX:G1HeapRegionSize=8M -XX:G1ReservePercent=20 -XX:G1HeapWastePercent=5 -XX:G1MixedGCCountTarget=4 "
         "-XX:InitiatingHeapOccupancyPercent=15 -XX:G1MixedGCLiveThresholdPercent=90 "
         "-XX:G1RSetUpdatingPauseTimePercent=5 -XX:SurvivorRatio=32 -XX:+PerfDisableSharedMem -XX:MaxTenuringThreshold=1")
# (キー, 表示名, 種類, 初期値, [選択肢])
SCHEMA = [
    ("motd", "サーバー名", "text", "My Crossplay Server"),
    ("max-players", "最大人数", "int", "10"),
    ("gamemode", "ゲームモード", "sel", "survival", ["survival", "creative", "adventure", "spectator"]),
    ("difficulty", "難易度", "sel", "normal", ["peaceful", "easy", "normal", "hard"]),
    ("hardcore", "ハードコア", "bool", "false"),
    ("pvp", "PvP", "bool", "true"),
    ("white-list", "ホワイトリスト", "bool", "false"),
    ("allow-flight", "飛行を許可", "bool", "false"),
    ("allow-nether", "ネザー", "bool", "true"),
    ("spawn-monsters", "モンスター出現", "bool", "true"),
    ("spawn-animals", "動物出現", "bool", "true"),
    ("enable-command-block", "コマンドブロック", "bool", "false"),
    ("force-gamemode", "参加時にモード強制", "bool", "false"),
    ("spawn-protection", "スポーン保護範囲", "int", "16"),
    ("view-distance", "描画距離(2-32)", "int", "8"),
    ("simulation-distance", "処理距離(2-32)", "int", "6"),
    ("level-seed", "ワールドシード(新規のみ)", "text", ""),
    ("server-port", "Java版ポート(TCP)", "int", "25565"),
]
RANGE = {"view-distance": (2, 32), "simulation-distance": (2, 32), "server-port": (1024, 65535), "max-players": (1, 500)}
log = deque(maxlen=600)
proc = None
busy = False


def say(m):
    log.append(m)


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mc-launcher/1.0"}), timeout=60)


def download(url, dest):
    say("ダウンロード中: " + os.path.basename(dest))
    with get(url) as r, open(dest + ".tmp", "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(dest + ".tmp", dest)


def paper_url(ver):
    base = "https://fill.papermc.io/v3/projects/paper"
    if ver.upper() == "LATEST":
        vs = json.load(get(base))["versions"]
        vs = [v for g in (vs.values() if isinstance(vs, dict) else [vs]) for v in g]
        vs = [v for v in vs if re.fullmatch(r"\d+(\.\d+)*", v)]
        ver = max(vs, key=lambda v: [int(x) for x in v.split(".")])
    b = json.load(get("%s/versions/%s/builds/latest" % (base, ver)))
    return ver, b["downloads"]["server:default"]["url"]


def patch_geyser():
    p = os.path.join(ROOT, "plugins", "Geyser-Spigot", "config.yml")
    if not os.path.exists(p):
        return False
    t = open(p, encoding="utf-8").read()
    n = re.sub(r"auth-type:\s*\w+", "auth-type: floodgate", t)
    if n != t:
        open(p, "w", encoding="utf-8").write(n)
    return True


def read_props():
    p, d = os.path.join(ROOT, "server.properties"), {}
    if os.path.exists(p):
        for l in open(p, encoding="utf-8"):
            if "=" in l and not l.startswith("#"):
                k, v = l.rstrip("\r\n").split("=", 1)
                d[k] = v
    return d


def write_props(upd):
    d = read_props()
    d.update(upd)
    os.makedirs(ROOT, exist_ok=True)
    open(os.path.join(ROOT, "server.properties"), "w", encoding="utf-8").write("".join("%s=%s\n" % kv for kv in d.items()))


def clean(vals):
    out = {}
    for k, l, t, d, *o in SCHEMA:
        if k not in vals:
            continue
        v = str(vals[k]).replace("\n", " ").replace("\r", " ").strip()
        if t == "int":
            if not re.fullmatch(r"\d{1,6}", v):
                raise ValueError(l + " は数字で入力してください")
            lo, hi = RANGE.get(k, (0, 999999))
            if not lo <= int(v) <= hi:
                raise ValueError("%s は %d〜%d にしてください" % (l, lo, hi))
        elif t == "bool" and v not in ("true", "false"):
            raise ValueError(l)
        elif t == "sel" and v not in o[0]:
            raise ValueError(l)
        elif t == "text":
            v = v[:100]
        out[k] = v
    return out


def backup():
    os.makedirs(BK, exist_ok=True)
    out = os.path.join(BK, "backup-" + time.strftime("%Y%m%d-%H%M%S") + ".zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for d in os.listdir(ROOT):
            if d.startswith("world") and os.path.isdir(os.path.join(ROOT, d)):
                for r, _, fs in os.walk(os.path.join(ROOT, d)):
                    for f in fs:
                        p = os.path.join(r, f)
                        z.write(p, os.path.relpath(p, ROOT))
    return out


def send(c):
    if proc and proc.stdin:
        proc.stdin.write(c + "\n")
        proc.stdin.flush()


def run(s):
    global proc, busy
    try:
        if not shutil.which("java"):
            say("Java が見つかりません。Java 21 以上をインストールしてください (adoptium.net)")
            return
        os.makedirs(os.path.join(ROOT, "plugins"), exist_ok=True)
        jar, vf = os.path.join(ROOT, "paper.jar"), os.path.join(ROOT, "paper.version")
        want = s["ver"].strip() or "LATEST"
        have = open(vf).read() if os.path.exists(vf) else ""
        if not os.path.exists(jar) or (want.upper() != "LATEST" and have != want):
            say("Paper を取得中...")
            ver, url = paper_url(want)
            download(url, jar)
            open(vf, "w").write(ver)
        for name, url in PLUGINS:
            if not os.path.exists(os.path.join(ROOT, "plugins", name)):
                download(url, os.path.join(ROOT, "plugins", name))
        open(os.path.join(ROOT, "eula.txt"), "w").write("eula=true\n")
        cur = read_props()  # 未設定の項目だけ初期値を補う（設定画面の値は上書きしない）
        write_props({k: v for k, v in {"network-compression-threshold": "256", "sync-chunk-writes": "false"}.items() if k not in cur})
        pre = patch_geyser()
        ram = max(1, min(64, int(s["ram"])))
        cmd = ["java", "-Xms%dG" % ram, "-Xmx%dG" % ram] + FLAGS.split() + ["-jar", "paper.jar", "--nogui"]
        say("サーバーを起動します...")
        proc = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
        for line in proc.stdout:
            say(line.rstrip())
            if "Done (" in line and not pre and patch_geyser():
                send("geyser reload")
                pre = True
        say("サーバーが停止しました")
    except Exception as e:
        say("エラー: %s" % e)
    finally:
        proc = None
        busy = False


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200, ctype="application/json"):
        b = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def ok_origin(self):
        ok = ("localhost:%d" % UI_PORT, "127.0.0.1:%d" % UI_PORT)
        o = self.headers.get("Origin", "")
        return self.headers.get("Host") in ok and (not o or o.split("//")[-1] in ok)

    def do_GET(self):
        if not self.ok_origin():
            return self.reply({"error": "forbidden"}, 403)
        if self.path == "/api/status":
            self.reply({"running": bool(proc), "busy": busy, "log": list(log)[-250:]})
        elif self.path == "/api/props":
            cur = read_props()
            self.reply({"schema": SCHEMA, "values": {k: cur.get(k, d) for k, l, t, d, *o in SCHEMA}})
        else:
            self.reply(PAGE, ctype="text/html")

    def do_POST(self):
        global busy
        if not self.ok_origin():
            return self.reply({"error": "forbidden"}, 403)
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        try:
            if self.path == "/api/start":
                if busy:
                    return self.reply({"error": "すでに起動中です"})
                if not d.get("eula"):
                    return self.reply({"error": "Minecraft EULA への同意が必要です"})
                int(d["ram"])
                busy = True
                threading.Thread(target=run, args=(d,), daemon=True).start()
            elif self.path == "/api/stop":
                send("stop")
            elif self.path == "/api/cmd":
                send(str(d.get("cmd", "")).replace("\n", " "))
            elif self.path == "/api/props":
                if proc or busy:
                    return self.reply({"error": "設定の保存はサーバー停止中のみ可能です"})
                write_props(clean(d.get("values", {})))
            elif self.path == "/api/backup":
                if proc or busy:
                    return self.reply({"error": "バックアップはサーバー停止中に行ってください"})
                if not os.path.isdir(ROOT):
                    return self.reply({"error": "まだワールドがありません"})
                return self.reply({"ok": True, "file": backup()})
        except (ValueError, KeyError) as e:
            return self.reply({"error": str(e) or "入力値が正しくありません"})
        self.reply({"ok": True})


PAGE = r"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>MC サーバー管理</title>
<style>
:root{--bg:#f6f7f4;--c:#fff;--t:#1d2420;--m:#5d6a62;--l:#dde3dd;--a:#2f8f4e;--r:#c0392b}
@media(prefers-color-scheme:dark){:root{--bg:#141815;--c:#1d231f;--t:#e8eee9;--m:#9aa89f;--l:#2e372f;--a:#4cc474;--r:#e8695c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t);font:15px/1.6 system-ui,"Hiragino Sans","Noto Sans JP",sans-serif}
main{max-width:900px;margin:0 auto;padding:20px 16px 40px}.card{background:var(--c);border:1px solid var(--l);border-radius:12px;padding:16px;margin-bottom:14px}
.g{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}label{font-size:13px;color:var(--m);display:block}
input,select{width:100%;margin-top:4px;padding:8px;border:1px solid var(--l);border-radius:8px;background:var(--bg);color:var(--t);font:inherit}
input[type=checkbox]{width:auto;margin-right:6px}button{padding:8px 16px;border:0;border-radius:8px;font:inherit;color:#fff;background:var(--a);cursor:pointer}
#stop{background:var(--r)}button:disabled{opacity:.4}.s{background:var(--l);color:var(--t)}
#con{height:300px;overflow:auto;background:#0e120f;color:#c8f0d0;padding:10px;border-radius:8px;font:12.5px/1.5 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-all}
.row{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}.row input{margin:0;flex:1;min-width:160px}.pill{display:inline-block;padding:2px 10px;border-radius:99px;font-size:13px;background:var(--l)}
.tabs{display:flex;gap:6px;margin-bottom:12px}.tabs button{background:transparent;color:var(--t);border:1px solid var(--l)}.tabs button.on{background:var(--a);color:#fff;border-color:var(--a)}
.n{font-size:13px;color:var(--m)}.hide{display:none}</style></head><body><main>
<h1>⛏️ Java＋統合版サーバー管理 <span class="pill" id="st">停止中</span></h1>
<div class="card"><div class="g">
<label>バージョン<input id="ver" value="LATEST" placeholder="LATEST または 1.21.4"></label>
<label>メモリ(GB)<input id="ram" type="number" value="4" min="1" max="64"></label></div>
<p><label style="color:inherit"><input type="checkbox" id="eula"><a href="https://aka.ms/MinecraftEULA" target="_blank" rel="noopener">Minecraft EULA</a> に同意する</label></p>
<button id="start">▶ 起動</button> <button id="stop" disabled>■ 停止</button>
<p class="n">統合版は UDP 19132 固定。外部公開はルーターで TCP(Java版ポート) と UDP 19132 を開放。初回は自動ダウンロードで数分かかります。</p></div>
<div class="tabs"><button class="on" data-t="t1">コンソール</button><button data-t="t2">サーバー設定</button><button data-t="t3">プレイヤー・バックアップ</button></div>
<div class="card" id="t1"><div id="con"></div><div class="row"><input id="cmd" placeholder="コマンド（例: list）"><button id="send">送信</button></div></div>
<div class="card hide" id="t2"><div class="g" id="pf"></div>
<div class="row"><button id="save">💾 設定を保存</button><button class="s" data-p="6,4">軽量</button><button class="s" data-p="8,6">バランス</button><button class="s" data-p="10,8">高画質</button></div>
<p class="n">保存はサーバー停止中のみ。起動中に変えたい場合は停止→保存→起動。ボタンは描画距離/処理距離のラグ対策プリセットです。</p></div>
<div class="card hide" id="t3"><div class="row"><input id="pn" placeholder="プレイヤー名（統合版は先頭に . が付く）">
<button data-c="whitelist add">Java版をWL追加</button><button data-c="fwhitelist add">統合版をWL追加</button><button data-c="op">OP付与</button><button class="s" data-c="ban">BAN</button></div>
<p class="n">プレイヤー操作はサーバー稼働中のみ。WL=ホワイトリスト（設定で ON にした場合に有効）。</p>
<div class="row"><button id="bk" class="s">📦 ワールドをバックアップ（停止中のみ）</button></div><p class="n" id="bkr"></p></div>
</main><script>
const $=i=>document.getElementById(i),Q=s=>document.querySelectorAll(s);
["ver","ram"].forEach(i=>{const v=localStorage.getItem("mc_"+i);if(v)$(i).value=v});
async function api(p,b){const r=await fetch(p,{method:b?"POST":"GET",body:b?JSON.stringify(b):undefined});return r.json()}
Q(".tabs button").forEach(b=>b.onclick=()=>{Q(".tabs button").forEach(x=>x.classList.toggle("on",x===b));["t1","t2","t3"].forEach(t=>$(t).classList.toggle("hide",t!==b.dataset.t));if(b.dataset.t==="t2")load()});
$("start").onclick=async()=>{const o={eula:$("eula").checked,ver:$("ver").value,ram:$("ram").value};localStorage.setItem("mc_ver",o.ver);localStorage.setItem("mc_ram",o.ram);const r=await api("/api/start",o);if(r.error)alert(r.error)};
$("stop").onclick=()=>api("/api/stop",{});
const sc=()=>{const v=$("cmd").value;if(v){api("/api/cmd",{cmd:v});$("cmd").value=""}};$("send").onclick=sc;$("cmd").onkeydown=e=>{if(e.key==="Enter")sc()};
async function load(){const r=await api("/api/props"),g=$("pf");g.innerHTML="";
r.schema.forEach(([k,l,t,d,o])=>{let h=t==="bool"?'<select id="p_'+k+'"><option value="true">ON</option><option value="false">OFF</option></select>':t==="sel"?'<select id="p_'+k+'">'+o.map(x=>"<option>"+x+"</option>").join("")+"</select>":'<input id="p_'+k+'" type="'+(t==="int"?"number":"text")+'">';
g.insertAdjacentHTML("beforeend","<label>"+l+h+"</label>");$("p_"+k).value=r.values[k]});window.SK=r.schema.map(s=>s[0])}
$("save").onclick=async()=>{const v={};SK.forEach(k=>v[k]=$("p_"+k).value);const r=await api("/api/props",{values:v});alert(r.error||"保存しました")};
Q("[data-p]").forEach(b=>b.onclick=()=>{const[a,c]=b.dataset.p.split(",");$("p_view-distance").value=a;$("p_simulation-distance").value=c});
Q("[data-c]").forEach(b=>b.onclick=()=>{const n=$("pn").value.trim();if(!/^[\w.\- ]{1,32}$/.test(n))return alert("名前を入力してください");api("/api/cmd",{cmd:b.dataset.c+" "+n})});
$("bk").onclick=async()=>{$("bkr").textContent="バックアップ中...";const r=await api("/api/backup",{});$("bkr").textContent=r.error||"保存しました: "+r.file};
setInterval(async()=>{try{const r=await api("/api/status"),c=$("con"),b=c.scrollTop+c.clientHeight>=c.scrollHeight-30;
c.textContent=r.log.join("\n");if(b)c.scrollTop=c.scrollHeight;
$("st").textContent=r.running?"稼働中":r.busy?"準備中…":"停止中";$("start").disabled=r.busy;$("stop").disabled=!r.running}catch(e){}},1000);
</script></body></html>"""

if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", UI_PORT), H)
    print("ブラウザで http://localhost:%d を開いてください (Ctrl+C で終了)" % UI_PORT)
    threading.Timer(1, lambda: webbrowser.open("http://localhost:%d" % UI_PORT)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if proc:
            send("stop")
            try:
                proc.wait(30)
            except Exception:
                proc.kill()
