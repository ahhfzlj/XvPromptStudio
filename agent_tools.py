"""Per-run read-only resources shared by MCP and provider function calls."""
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
from time import perf_counter

from optimizer_context import estimated_tokens, skill_identity


def schema(name,description,*keys):
    properties={key.rstrip("?"):{"type":"string"} for key in keys}
    return {"name":name,"description":description,"inputSchema":{"type":"object","properties":properties,
            "required":[key for key in keys if not key.endswith("?")],"additionalProperties":False}}


TOOLS = [
    schema("read_skill","Read complete instructions for a skill advertised in available_skills.","skill_id"),
    schema("read_skill_reference","Read an indexed reference from that Skill, using its exact relative path.","skill_id","path"),
    schema("search_knowledge","Optional engineering and AI agent methods. Only search for a specific method that helps the task; never search by incidental words or numbers.","query","category?"),
    schema("read_knowledge","Read a complete method, examples, counterexample and attribution by card_id.","card_id"),
    schema("read_platform_reference","Read the current verified platform guide and uncertainties.","platform"),
]


def compact(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"))


class Resources:
    def __init__(self,knowledge,skills,flow,*,match=True,allow_kb=True,platform="",low=True,cancel=None):
        self.kb=knowledge
        self.skills=skills
        self.flow=flow
        self.cancel=cancel
        self.low=low
        self.installed=skills.list() if skills else []
        self.enabled=[row for row in self.installed if row["enabled"]]
        self.items={row["id"]:row for row in self.enabled if match}
        self.platform=platform if flow and platform=="google_flow" else ""
        self.tools={tool["name"]:tool for tool in TOOLS if
                    (tool["name"].startswith("read_skill") and self.items) or
                    ("knowledge" in tool["name"] and allow_kb) or
                    (tool["name"]=="read_platform_reference" and self.platform)}
        self.events=[]
        self.cards={}
        self.files={}
        self.platform_data=None
        self.lock=threading.Lock()
        self.chars=0
        self.remaining_tokens=None
        self.rounds=[]
        self.rejections=[]

    def guide(self):
        if "read_knowledge" not in self.tools:
            return {}
        return {"scope":"可选的 AI 编程与工程实践方法。仅在需要具体方法时检索，搜索结果不是已读证据。"}

    def invoke(self,name,args):
        with self.lock:
            if len(self.events)>=32 or self.cancel and self.cancel.is_set():
                return {"error":"工具额度已用完或请求已取消。"}
            start=perf_counter()
            event={"tool":str(name)[:64],"status":"rejected","delivered":False}
            self.events.append(event)
            try:
                tool=self.tools.get(name) if isinstance(name,str) else None
                if not tool or not isinstance(args,dict):
                    raise ValueError("未授权工具或无效参数")
                spec=tool["inputSchema"]
                event["arguments"]={k:v[:320] for k,v in args.items()
                                    if k in spec["properties"] and isinstance(v,str)}
                if set(args)-spec["properties"].keys() or set(spec["required"])-args.keys() or any(
                        not isinstance(value,str) or len(value)>320 for value in args.values()):
                    raise ValueError("参数不符合工具定义")
                value=self.read(name,args)
                encoded=compact(value)
                if self.chars+len(encoded)>150000:
                    raise ValueError("本次上下文容量已满，整项未发送")
                cost=estimated_tokens(encoded)
                if self.remaining_tokens is not None:
                    if cost>self.remaining_tokens:
                        raise ValueError("工具资料超出文本预算，整项跳过")
                    self.remaining_tokens-=cost
                self.chars+=len(encoded)
                event.update(status="read",chars=len(encoded),estimated_tokens=cost,
                             sha256=sha256(encoded.encode()).hexdigest())
                if name=="search_knowledge":
                    event["matches"]=[row["card_id"] for row in value]
                elif name=="read_knowledge":
                    self.cards[args["card_id"]]=value
                elif name.startswith("read_skill"):
                    self.files[args["skill_id"],args.get("path","SKILL.md")]=value["content"]
                else:
                    self.platform_data=value
                return value
            except (ValueError,OSError,UnicodeError) as error:
                reason=str(error) if type(error) is ValueError else "资源读取失败"
                event["reason"]=reason
                self.rejections.append({"kind":event["tool"],"id":str(event.get("arguments",{}))[:380],"reason":reason})
                return {"error":reason}
            finally:
                event["elapsed_ms"]=round((perf_counter()-start)*1000,2)

    def read(self,name,args):
        if name=="search_knowledge":
            hits=self.kb.search(args["query"],args.get("category",""),32)
            return [hit for hit in hits if self.kb.routable(self.kb.get(hit["card_id"]))][:4 if self.low else 9]
        if name=="read_knowledge":
            card=self.kb.get(args["card_id"])
            if not card or not self.kb.routable(card):
                raise ValueError("知识 ID 不存在、未经核实或仅供浏览")
            if card["verbatim_en"] and sha256(card["verbatim_en"].encode()).hexdigest()!=card["sha256"]:
                raise ValueError("知识原文 SHA-256 不匹配")
            return {**card,"license":"MIT" if card["source_type"]=="primary_pstack" else "二次解读，以来源授权为准"}
        if name=="read_platform_reference":
            if args["platform"]!=self.platform:
                raise ValueError("平台未授权")
            return self.flow.read()
        key=args["skill_id"]
        item=self.items.get(key)
        if not item:
            raise ValueError("Skill 未启用或不在本次目录")
        with self.skills.lock:
            if self.skills.item(key)!=item:
                raise ValueError("Skill 已停用或版本已变更")
            path=args.get("path","SKILL.md")
            if name=="read_skill_reference":
                if path not in item["references"] or not path.startswith("references/") or ".." in path.split("/"):
                    raise ValueError("参考路径不在索引内")
                content=self.skills.reference(item,path)
            else:
                content=self.skills.instructions(item)
            if not content or len(content)>64000:
                raise ValueError("资料为空或超过安全容量，未截断发送")
            result={"skill_id":key,"path":path,"content":content}
            if name=="read_skill" and item["references"]:
                result["references"]=item["references"]
            return result

    def confirm_mcp(self,item):
        # Correlate exact arguments. Parallel calls may complete out of order or fail independently.
        args=item.get("arguments")
        digest=sha256(compact(sorted(args.items())).encode()).hexdigest() if isinstance(args,dict) else ""
        self.rounds.append(dict(tool=item.get("tool"),status=item.get("status"),arguments_sha256=digest))

    def deliver(self,require_confirmation=False):
        confirmed=Counter((row["tool"],row["arguments_sha256"]) for row in self.rounds if row["status"]=="completed")
        for event in self.events:
            if event["status"]!="read":
                continue
            if require_confirmation:
                digest=sha256(compact(sorted(event["arguments"].items())).encode()).hexdigest()
                key=(event["tool"],digest)
                if not confirmed[key]:
                    continue
                confirmed[key]-=1
            event["delivered"]=True


class LocalMCP(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        self.connection.settimeout(4)
        self.close_connection=True
        server=self.server
        bearer=self.headers.get("Authorization","").encode()
        if (self.path!="/mcp" or self.headers.get("Host")!=server.host or self.headers.get("Origin") is not None
                or not hmac.compare_digest(bearer,server.auth)):
            self.send_error(403)
            return
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=32768 or self.headers.get_content_type()!="application/json":
                raise ValueError()
            call=json.loads(self.rfile.read(length))
            if not isinstance(call,dict) or call.get("jsonrpc")!="2.0":
                raise ValueError()
        except (ValueError,RecursionError):
            self.send_error(400)
            return
        if "id" not in call:
            self.send_response(202)
            self.end_headers()
            return
        method=call.get("method")
        params=call.get("params") or {}
        if not isinstance(params,dict):
            self.send_error(400)
            return
        resources=server.resources
        reply={"jsonrpc":"2.0","id":call["id"]}
        if method=="initialize":
            version=params.get("protocolVersion")
            if version not in ("2024-11-05","2025-03-26","2025-06-18","2025-11-25"):
                version="2025-06-18"
            reply["result"]={"protocolVersion":version,"capabilities":{"tools":{}},
                             "serverInfo":{"name":"xv","version":"9"}}
        elif method=="tools/list":
            reply["result"]={"tools":[{**spec,"annotations":{"readOnlyHint":True,"destructiveHint":False,
                                "idempotentHint":True,"openWorldHint":False}} for spec in resources.tools.values()]}
        elif method=="tools/call":
            value=resources.invoke(params.get("name"),params.get("arguments"))
            reply["result"]={"isError":isinstance(value,dict) and "error" in value,
                             "content":[{"type":"text","text":compact(value)}]}
        elif method=="ping":
            reply["result"]={}
        else:
            reply["error"]={"code":-32601,"message":"Method not found"}
        payload=compact(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.send_error(405)


@contextmanager
def mcp_session(resources):
    secret=secrets.token_urlsafe(32)
    with ThreadingHTTPServer(("127.0.0.1",0),LocalMCP) as server:
        server.host=f"127.0.0.1:{server.server_port}"
        server.auth=("Bearer "+secret).encode()
        server.resources=resources
        thread=threading.Thread(target=server.serve_forever,args=(.05,),daemon=True)
        thread.start()
        try:
            yield "http://"+server.host+"/mcp",secret
        finally:
            server.shutdown()
            thread.join()
