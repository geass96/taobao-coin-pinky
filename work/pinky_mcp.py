import json, subprocess, sys, os, time, base64

EXE = os.environ.get("PINKY_EXE", r"D:\Pinky\Pinky.exe")
SHOTS = os.environ.get("PINKY_SHOTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "shots"))
os.makedirs(SHOTS, exist_ok=True)

class Pinky:
    def __init__(self, timeout=60):
        self.p = subprocess.Popen([EXE, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                  bufsize=1)
        self.id = 1
        self.timeout = timeout
        self._send({"jsonrpc":"2.0","id":self.id,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"cli","version":"1.0"}}})
        r = self._recv()
        self.server = r.get("result",{}).get("serverInfo",{})
        self._send({"jsonrpc":"2.0","method":"notifications/initialized"})
    def _send(self, o):
        self.p.stdin.write(json.dumps(o, ensure_ascii=False)+"\n"); self.p.stdin.flush()
    def _recv(self):
        while True:
            line = self.p.stdout.readline()
            if not line:
                err = self.p.stderr.read() if self.p.stderr else ""
                raise RuntimeError("closed: "+err[-2000:])
            line=line.strip()
            if not line: continue
            try: return json.loads(line)
            except Exception: continue
    def tools(self):
        self.id+=1
        self._send({"jsonrpc":"2.0","id":self.id,"method":"tools/list"})
        while True:
            r=self._recv()
            if r.get("id")==self.id: return r.get("result",{}).get("tools",[])
    def call(self, name, args=None, approval_id=None):
        args = dict(args or {})
        if approval_id: args["approval_id"]=approval_id
        self.id+=1
        self._send({"jsonrpc":"2.0","id":self.id,"method":"tools/call","params":{"name":name,"arguments":args}})
        while True:
            r=self._recv()
            if r.get("id")==self.id: return r
    def close(self):
        try: self.p.stdin.close()
        except Exception: pass
        try: self.p.wait(timeout=3)
        except Exception: self.p.kill()

def show(resp):
    if resp.get("error"): print("ERROR:", resp["error"]); return
    res=resp.get("result",{})
    if res.get("isError"): print("isError=true")
    for b in res.get("content",[]):
        if b.get("type")=="text": print(b.get("text",""))
        elif b.get("type")=="image":
            f=os.path.join(SHOTS, f"shot-{time.strftime('%H%M%S')}-{int(time.time()*1000)%1000}.jpg")
            open(f,"wb").write(base64.b64decode(b["data"]))
            print("saved:", f, f"({len(b['data'])//1024}KB b64)")

if __name__=="__main__":
    pk=Pinky()
    print("server:", pk.server)
    if len(sys.argv)>1 and sys.argv[1]=="list":
        for t in pk.tools():
            print("-", t["name"], "::", (t.get("description") or "").replace("\n"," ")[:160])
    elif len(sys.argv)>1 and sys.argv[1]=="schema":
        for t in pk.tools():
            if t["name"]==sys.argv[2]:
                print(json.dumps(t.get("inputSchema",{}), ensure_ascii=False, indent=1))
    elif len(sys.argv)>2:
        name=sys.argv[1]; args=json.loads(sys.argv[2])
        r=pk.call(name,args); show(r)
    pk.close()
