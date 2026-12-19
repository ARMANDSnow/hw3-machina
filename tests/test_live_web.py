"""Exercise the real UI and local HTTP routes with an isolated IST stand-in."""
from pathlib import Path
import json
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from demo import run
from web.build import build
from web.live import create_server
from workflow import adopt

ROOT = Path(__file__).resolve().parents[1]


class LiveWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("node") or subprocess.run(
            ["node", "-e", "require('jsdom')"], capture_output=True
        ).returncode:
            raise unittest.SkipTest("Install Node + jsdom for live UI tests")
        # Exercise the current JS sources even when the distributed index has not
        # been regenerated. Keep the live workbench's index and port untouched.
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.page = build([ROOT / "outputs" / "teacher.json", ROOT / "outputs" / "conflict.json"],
                         Path(scratch.name) / "test.html")

    def js(self, checks, payload):
        code = r"""
        const fs=require("node:fs"),assert=require("node:assert/strict");
        const {JSDOM}=require("jsdom");
        const input=JSON.parse(fs.readFileSync(0,"utf8"));
        const page=fs.readFileSync(process.argv[1],"utf8").replace("</head>",
          '<meta name="machina-csrf" content="test"></head>');
        const wait=async check=>{
          for(let i=0;i<500;i++){
            if(check())return;
            await new Promise(done=>setTimeout(done,10));
          }
          throw Error("Timeout waiting for "+check.toString());
        };
        function mount(html,url,request,previous){
          let downloads=[],filenames=[];
          const dom=new JSDOM(html,{url,runScripts:"dangerously",beforeParse(w){
            w.AbortController=AbortController;
            w.fetch=request;
            if(previous)w.sessionStorage.setItem("machina-last-run",previous);
            w.Blob=class{constructor(parts){downloads.push(JSON.parse(parts[0]))}};
            w.URL.createObjectURL=()=>"blob:test";
            w.HTMLAnchorElement.prototype.click=function(){filenames.push(this.download)};
          }});
          const w=dom.window, $=id=>w.document.getElementById(id);
          return {w,$,downloads,filenames};
        }
        (async()=>{
        """ + checks + """
        })().catch(e=>{console.error(e);process.exit(1)});
        """
        process = subprocess.run(
            ["node", "-e", code, str(self.page)], text=True, input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, timeout=30, cwd=ROOT
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertFalse(process.stderr, process.stderr)
        if process.stdout.strip():
            return json.loads(process.stdout)

    def test_real_http_conflict_selection_and_restore(self):
        calls = []

        class Session:
            def run(self, case_id, notice, instruction, emit):
                calls.append((case_id, notice, instruction))
                emit("读取工装 <img src=x>")
                source = (ROOT / "knowledge/notice.txt").read_text() if notice else ""
                self.data = dict(run(case_id, notice=source), mode="ist_live")
                return self.data

            def select(self, choice, emit):
                calls.append(choice)
                emit("复核采纳方案")
                return adopt(self.data, choice)

        index = patch("web.live.INDEX", self.page)
        index.start()
        self.addCleanup(index.stop)
        server = create_server(0, Session)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        evidence = self.js(r"""
        const html=await (await fetch(input.url)).text();
        const calls=[];
        const request=async(url,opts)=>{
          calls.push([url,opts.method||"GET"]);
          const headers={...opts.headers,Origin:input.url};
          return fetch(new URL(url,input.url),{...opts,headers});
        };
        const {w,$,downloads}=mount(html,input.url,request);
        await wait(()=>!$("start").disabled);
        assert.equal($("workspace").hidden,true);
        assert.equal($("live-case").value,"conflict");
        $("instruction").value="  请说明急单的影响。  ";
        $("start").click();
        $("start").click();
        assert.equal($("start").disabled,true);
        await wait(()=>!$("workspace").hidden);
        assert.equal(calls.filter(([url])=>url==="/api/runs").length,1);
        assert.equal($("choices").children.length,3);
        assert.equal($("events").querySelector("img"),null);
        assert.match($("events").textContent,/读取工装 <img/);
        assert.match($("adopt").textContent,/保护承诺/);
        assert.equal($("export").disabled,true);
        $("export-base").click();
        $("choices").children[0].click();
        assert.match($("adopt").textContent,/急件优先/);
        assert.match($("choices").children[0].textContent,/原单延期 1 张 · 共 90 分钟/);
        $("adopt").click();
        $("adopt").click();
        assert.equal($("export").disabled,true);
        assert.equal($("choices").children[1].disabled,true);
        await wait(()=>!$("export").disabled);
        assert.equal(calls.filter(([url])=>url.endsWith("/select")).length,1);
        $("tabs").children[0].click();
        assert.equal($("gantt").querySelectorAll(".bar").length,5);
        $("tabs").children[1].click();
        assert.equal($("gantt").querySelectorAll(".bar").length,7);
        $("export").click();
        $("save").click();
        assert.deepEqual(downloads[0],downloads[1].baseline);
        assert.equal(downloads[1].strategy,"urgent");
        assert.equal(downloads[2].status,"awaiting_choice");
        assert.equal(downloads[2].mode,"ist_live");
        const previous=w.sessionStorage.getItem("machina-last-run");
        assert.equal(w.sessionStorage.length,1);
        $("offline-mode").click();
        assert.match($("connection").textContent,/离线/);
        const record={name:"ist.json",text:async()=>JSON.stringify(downloads[2])};
        await $("file").onchange({target:{files:[record]}});
        assert.equal($("adopt").disabled,true);
        assert.equal($("export").disabled,true);
        assert.match($("warning").textContent,/仅供预览/);
        $("live-mode").click();
        assert.equal($("export").disabled,false);
        assert.equal($("choices").children[0].getAttribute("aria-pressed"),"true");
        w.close();
        const restored=mount(html,input.url,request,previous);
        await wait(()=>!restored.$("workspace").hidden);
        restored.$("export").click();
        assert.deepEqual(restored.downloads[0],downloads[1]);
        assert.equal(calls.filter(([url,method])=>method==="POST").length,2);
        restored.$("new-run").click();
        await wait(()=>!restored.$("start").disabled);
        restored.$("live-case").value="teacher";
        restored.$("live-notice").checked=true;
        restored.$("start").click();
        await wait(()=>!restored.$("workspace").hidden);
        assert.equal(restored.$("choices").children.length,2);
        assert.equal(restored.$("export").disabled,true);
        assert.match(restored.$("trace").textContent,/MX-N01/);
        assert.match(restored.$("choices").children[0].textContent,/17:30/);
        restored.w.close();
        console.log(JSON.stringify(downloads[1]));
        """, {"url": f"http://127.0.0.1:{server.server_port}"})
        self.assertEqual(calls, [("conflict", False, "请说明急单的影响。"), "urgent",
                                 ("teacher", True, "")])
        self.assertEqual(evidence, adopt(run("conflict"), "urgent"))

    def test_no_post_retry_and_no_export_on_mismatched_selection(self):
        result = dict(run("conflict"), mode="ist_live")
        selection = adopt(result, "protect")
        selection["baseline"]["operations"][0]["end"] += 1
        self.js(r"""
        let calls=0,posts=0;
        const html=page;
        const request=async(url,opts)=>{
          if(url==="/api/health")return {ok:true,json:async()=>({ready:true})};
          if(opts.method==="POST"){
            posts++;
            throw Error("network lost");
          }
          calls++;
          const status=calls===1?"awaiting_choice":"selected";
          return {ok:true,json:async()=>({...input,status,selection:calls===1?null:input.selection})};
        };
        const {w,$}=mount(html,"http://127.0.0.1:8767/",request,input.run_id);
        await wait(()=>!$("workspace").hidden);
        $("adopt").click();
        await wait(()=>!$("refresh-run").hidden);
        assert.equal($("export").disabled,true);
        assert.equal($("adopt").disabled,true);
        $("refresh-run").click();
        await wait(()=>!$("refresh-run").hidden);
        assert.match($("live-error").textContent,/不一致/);
        assert.equal($("export").disabled,true);
        assert.equal($("adopt").disabled,true);
        assert.equal(calls,2);
        assert.equal(posts,1);
        w.close();
        """, dict(run_id="a"*32, events=[], case_id="conflict", notice=False,
                  result=result, selection=selection))

    def test_duplicated_tabs_sync_on_focus_or_rejected_selection(self):
        result = dict(run("conflict"), mode="ist_live")
        self.js(r"""
        const posts=[],local="http://127.0.0.1/";
        let chosen=false;
        const request=async(url,opts)=>{
          if(opts.method==="POST"){
            posts.push(JSON.parse(opts.body).choice);
            if(chosen)return {ok:false,status:409,json:async()=>({error:"当前阶段不能采纳"})};
            chosen=true;
            return {ok:true,json:async()=>({run_id:input.run_id,status:"selecting"})};
          }
          return {ok:true,json:async()=>({...input,status:chosen?"selected":"awaiting_choice",
            choice:chosen?"protect":null,selection:chosen?input.selection:null})};
        };
        const tabs=Array.from({length:3},()=>mount(page,local,request,input.run_id));
        await wait(()=>tabs.every(t=>!t.$("workspace").hidden));
        const [first,second,third]=tabs;
        second.$("choices").children[0].click();
        third.$("choices").children[2].click();
        first.$("adopt").click();
        await wait(()=>!first.$("export").disabled);
        second.$("adopt").click(); // Background tab sends the stale choice before focus sync.
        third.w.dispatchEvent(new third.w.Event("focus"));
        await wait(()=>tabs.every(t=>!t.$("export").disabled||!t.$("refresh-run").hidden));
        for(const t of [second,third]){
          assert.equal(t.$("export").disabled,false);
          assert.equal(t.$("adopt").disabled,true);
          assert.match(t.$("status").textContent,/其他页面/);
          assert.equal(t.$("choices").children[1].getAttribute("aria-pressed"),"true");
          t.$("export").click();
          assert.deepEqual(t.downloads,[input.selection]);
        }
        assert.deepEqual(posts,["protect","urgent"]);
        tabs.forEach(t=>t.w.close());
        """, dict(run_id="c"*32, events=[], case_id="conflict", notice=False, transport="gateway",
                  result=result, selection=adopt(result, "protect")))

    def test_selection_recovery_honors_acknowledgment_and_never_reposts(self):
        result = dict(run("conflict"), mode="ist_live")
        self.js(r"""
        for(const fault of ["lost","lostBeforeSend","acceptedButChanged","regression"]){
          let posts=0;
          const request=async(url,opts)=>{
            if(opts.method==="POST"){
              posts++;
              if(fault.startsWith("lost"))throw Error("client timeout");
              return {ok:true,json:async()=>({run_id:input.run_id,status:"selecting"})};
            }
            const selected=posts&&fault!=="lostBeforeSend"&&fault!=="regression";
            const choice=selected?(fault==="acceptedButChanged"?"urgent":"protect"):null;
            return {ok:true,json:async()=>({...input,status:selected?"selected":"awaiting_choice",
              choice,selection:choice?input.receipts[choice]:null})};
          };
          const {w,$,downloads}=mount(page,"http://127.0.0.1/",request,input.run_id);
          await wait(()=>!$("workspace").hidden);
          $("adopt").click();
          await wait(()=>!$("refresh-run").hidden||!$("adopt").disabled||!$("export").disabled);
          assert.equal($("export").disabled,true);
          assert.equal($("adopt").disabled,true);
          if(fault.startsWith("lost")){
            $("refresh-run").click();
            await wait(()=>!$("adopt").disabled||!$("export").disabled);
            if(fault==="lost"){
              $("export").click();
              assert.deepEqual(downloads,[input.receipts.protect]);
            }else{
              assert.equal($("adopt").disabled,false);
              assert.equal($("export").disabled,true);
            }
          }else assert.match($("live-error").textContent,/不一致/);
          assert.equal(posts,1);
          w.close();
        }
        """, dict(run_id="d"*32, events=[], case_id="conflict", notice=False, transport="gateway",
                  result=result, receipts={s: adopt(result, s) for s in ("urgent", "protect")}))

    def test_new_run_ignores_late_results_and_separates_exports(self):
        result = dict(run("conflict"), mode="ist_live")
        self.js(r"""
        const old=input.run_id,next="f".repeat(32);
        let reads=0,finish,adopted=false;
        const request=async(url,opts)=>{
          const ok=body=>({ok:true,json:async()=>body});
          const snapshot=(id,selected)=>ok({...input,run_id:id,status:selected?"selected":"awaiting_choice",
            choice:selected?"protect":null,selection:selected?input.selection:null});
          if(url==="/api/health")return ok({ready:true});
          if(url==="/api/runs/"+old){
            if(++reads===1)return snapshot(old,false);
            return new Promise(resolve=>{finish=()=>resolve(snapshot(old,true))});
          }
          if(url==="/api/runs")return ok({run_id:next,status:"running"});
          if(opts.method==="POST"){adopted=true;return ok({run_id:next,status:"selecting"});}
          return snapshot(next,adopted);
        };
        const {w,$,downloads,filenames}=mount(page,"http://127.0.0.1/",request,old);
        await wait(()=>!$("workspace").hidden);
        $("export-base").click();
        w.dispatchEvent(new w.Event("focus"));
        assert.equal(typeof finish,"function");
        $("new-run").click();
        await wait(()=>!$("start").disabled);
        assert.equal($("workspace").hidden,true);
        $("save").click();
        $("export-base").click();
        assert.equal(downloads.length,1);
        $("start").click();
        await wait(()=>!$("workspace").hidden);
        finish();
        await new Promise(done=>setTimeout(done,20));
        assert.equal($("export").disabled,true);
        assert.equal($("adopt").disabled,false);
        assert.equal($("live-error").hidden,true);
        assert.equal(w.sessionStorage.getItem("machina-last-run"),next);
        $("choices").children[2].click();
        $("offline-mode").click();
        $("adopt").click();
        $("live-mode").click();
        assert.equal($("choices").children[2].getAttribute("aria-pressed"),"true");
        assert.equal($("export").disabled,true);
        $("choices").children[1].click();
        $("adopt").click();
        await wait(()=>!$("export").disabled);
        $("export-base").click();
        $("export").click();
        $("save").click();
        assert.ok(filenames[0].includes(old.slice(0,8)));
        assert.ok(filenames.slice(1).every(f=>f.includes(next.slice(0,8))));
        assert.deepEqual(downloads[2],input.selection);
        $("new-run").click();
        await wait(()=>!$("start").disabled);
        $("export").click();
        assert.equal(downloads.length,4);
        assert.equal(w.sessionStorage.getItem("machina-last-run"),null);
        w.close();
        """, dict(run_id="e"*32, events=[], case_id="conflict", notice=False, transport="gateway",
                  result=result, selection=adopt(result, "protect")))

    def test_expired_pair_rejects_selection_and_preserves_only_b0(self):
        self.js(r"""
        let posts=0;
        const request=async(url,opts)=>{
          if(opts.method==="POST"){
            posts++;
            return {ok:false,status:409,json:async()=>({error:"当前阶段不能采纳"})};
          }
          return {ok:true,json:async()=>({...input,status:posts?"failed":"awaiting_choice",
            error:posts?"本次 IST 配对已过期，请重新运行并使用新配对码。":null})};
        };
        const {w,$,downloads}=mount(page,"http://127.0.0.1/",request,input.run_id);
        await wait(()=>!$("workspace").hidden);
        $("adopt").click();
        await wait(()=>!$("live-error").hidden);
        assert.match($("live-error").textContent,/配对已过期/);
        assert.doesNotMatch($("status").textContent,/其他页面/);
        assert.equal($("pair-panel").hidden,true);
        assert.equal($("new-run").hidden,false);
        assert.equal($("adopt").disabled,true);
        assert.equal($("export").disabled,true);
        $("export").click();
        $("export-base").click();
        assert.deepEqual(downloads,[input.result.baseline]);
        assert.equal(posts,1);
        w.close();
        """, dict(run_id="f"*32, events=[{"message": "IST 配对码 012345abcdef"}],
                  case_id="conflict", notice=False, transport="paired",
                  result=dict(run("conflict"), mode="ist_live")))

    def test_paired_run_restore_and_human_selection(self):
        result = dict(run("conflict"), mode="ist_live")
        self.js(r"""
        const html=page;
        const local="http://127.0.0.1:8767/", code="01234abcdef5", posts=[];
        const mode={transport:"paired",agent_url:"https://ist.example/agent-debug/abc_123-4"};
        const events=[{message:"IST 配对码 "+code}];
        let status="running",health={ready:true,...mode},savedMode={};
        const request=async(url,opts)=>{
          const ok=body=>({ok:true,json:async()=>body});
          if(url==="/api/health")return ok(health);
          if(opts.method==="POST"){
            posts.push([url,JSON.parse(opts.body)]);
            if(url.endsWith("/select")){
              status="selecting";
              events.push({message:"正在复查库存和程序版本"});
            }
            return ok({run_id:input.run_id,status});
          }
          assert.equal(url,"/api/runs/"+input.run_id);
          return ok({...input,...savedMode,events,status,result:status==="running"?null:input.result,
            choice:["selecting","selected"].includes(status)?"protect":null,
            selection:status==="selected"?input.selection:null});
        };
        const initial=mount(html,local,request);
        await wait(()=>!initial.$("start").disabled);
        assert.equal(initial.$("live-mode").textContent,"IST 配对");
        assert.equal(initial.$("pair-info").hidden,false);
        assert.equal(initial.$("pair-panel").hidden,true);
        initial.$("start").click();
        await wait(()=>!initial.$("pair-panel").hidden);
        assert.equal(initial.$("connection").textContent,"等待 IST 配对");
        assert.equal(initial.$("pair-code").textContent,code);
        assert.equal(initial.$("pair-link").href,mode.agent_url);
        assert.equal(initial.$("pair-link").target,"_blank");
        assert.equal(initial.$("pair-link").rel,"noopener noreferrer");
        assert.equal(initial.$("workspace").hidden,true);
        assert.equal(initial.w.sessionStorage.length,1);
        const previous=initial.w.sessionStorage.getItem("machina-last-run");
        assert.equal(previous,input.run_id);
        initial.w.close();

        // A restored session must use the original transport even if the service changed.
        savedMode=mode;
        health={ready:true};
        const {w,$}=mount(html,local,request,previous);
        await wait(()=>!$("pair-panel").hidden);
        const take="智铣工作台配对 "+code+"。请调用 exchange_schedule，action=take，code="+code+
          "，payload 为空，严格执行返回的教学任务。用 offer 交回 brief，只有收到 chosen 才能 select。若仍未选择，请先等待或暂停。";
        assert.equal($("pair-instruction").textContent,take);
        await $("pair-copy").onclick(); // Clipboard permission unavailable.
        assert.equal(w.getSelection().toString(),take);
        assert.match($("pair-feedback").textContent,/Ctrl\+C/);
        let copied="";
        w.navigator.clipboard={writeText:async text=>{copied=text}};
        await $("pair-copy").onclick();
        assert.equal(copied,take);
        events.push({message:"IST 已认领本次配对，等待智能体返回候选方案"});
        await wait(()=>$("pair-panel").hidden);
        assert.match($("connection").textContent,/已认领/);
        assert.equal($("workspace").hidden,true);
        // A long model pause must not re-submit the task or claim that a plan already exists.
        const now=w.Date.now();
        w.Date.now=()=>now+91000;
        await wait(()=>!$("pair-panel").hidden);
        assert.equal($("pair-link").hidden,true);
        assert.equal($("pair-copy").textContent,"复制续排指令");
        events.push({message:"本次状态查询未收到响应，正在重查。不会重复发送选择"});
        await wait(()=>$("pair-panel").hidden);
        assert.equal($("pair-instruction").textContent,"");
        events.push({message:"已恢复教学接口连接，已读回同一配对的状态"});
        await wait(()=>!$("pair-panel").hidden);
        await $("pair-copy").onclick();
        assert.ok(copied.includes(code)&&copied.includes("TOOL_CALL")&&copied.includes("未收到 chosen 不得 select"));
        assert.ok(!copied.includes("action=take"));
        assert.equal(posts.length,1);
        assert.equal($("export").disabled,true);
        status="awaiting_choice";
        await wait(()=>!$("workspace").hidden);
        assert.equal($("pair-panel").hidden,true);
        assert.equal(posts.length,1);
        assert.equal($("export").disabled,true);
        $("adopt").click();
        await wait(()=>$("events").textContent.includes("正在复查库存和程序版本"));
        assert.equal($("connection").textContent,"正在复查库存与工装");
        events.push({message:"库存与工装暂未取齐，2 秒后重新查询整组数据。尚未提交选择"});
        await wait(()=>$("events").textContent.includes("重新查询整组"));
        assert.equal($("connection").textContent,"正在复查库存与工装");
        assert.equal($("pair-panel").hidden,true);
        assert.equal($("pair-instruction").textContent,"");
        assert.equal($("export").disabled,true);
        events.push({message:"未收到选择回包，正在只读查询配对状态。不会重复发送选择"});
        await wait(()=>$("events").textContent.includes("未收到选择回包"));
        assert.equal($("connection").textContent,"正在核对采纳回执");
        assert.equal($("pair-panel").hidden,true);
        events.push({message:"已提交计划员选择。若智能体已暂停，请在同一 IST 对话中发送继续指令"});
        await wait(()=>$("events").textContent.includes("已提交计划员选择")&&!$("pair-panel").hidden);
        assert.equal($("pair-link").hasAttribute("href"),false);
        assert.equal($("pair-link").hidden,true);
        assert.match($("pair-hint").textContent,/原对话/);
        assert.equal($("export").disabled,true);
        await $("pair-copy").onclick();
        const resume=copied;
        assert.ok(resume.startsWith("请继续智铣工作台配对 "+code));
        assert.ok(resume.includes("action=wait"));
        assert.ok(resume.includes("禁止重复采纳"));
        assert.ok(resume.includes("action=finish，code="+code));
        assert.ok(resume.includes("收到 done"));
        w.close();
        // A later read can confirm an ambiguous network response without a second choice.
        events[events.length-1]={message:"只读查询已核实本轮选择。若智能体已暂停，请在同一 IST 对话中发送继续指令"};
        const restored=mount(html,local,request,previous);
        await wait(()=>!restored.$("pair-panel").hidden);
        assert.equal(restored.$("pair-instruction").textContent,resume);
        assert.equal(restored.$("adopt").disabled,true);
        status="selected";
        await wait(()=>!restored.$("export").disabled);
        assert.equal(restored.$("pair-panel").hidden,true);
        assert.equal(restored.$("pair-instruction").textContent,"");
        assert.deepEqual(posts,[["/api/runs",{case_id:"conflict",notice:false,instruction:""}],
          ["/api/runs/"+previous+"/select",{choice:"protect"}]]);
        restored.w.close();
        """, dict(run_id="c"*32, case_id="conflict", notice=False,
                  result=result, selection=adopt(result, "protect")))

    def test_notice_and_conflict_distinguish_existing_delay_from_change(self):
        notice = (ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")
        options = dict(run("conflict", notice=notice), mode="ist_live")
        self.js(r"""
        const request=async url=>{
          assert.equal(url,"/api/runs/"+input.run_id);
          return {ok:true,json:async()=>input};
        };
        const {w,$}=mount(page,"http://127.0.0.1:8767/",request,input.run_id);
        await wait(()=>!$("workspace").hidden);
        const line=heading=>Array.from($("metrics").querySelectorAll("tr"))
          .find(row=>row.firstChild.textContent===heading).textContent;
        assert.match($("warnings").textContent,/插单前已有延期.*WO102 预计超期 60 分钟/);
        assert.equal(line("原单累计延期"),"原单累计延期60 分钟150 分钟");
        assert.equal(line("原单延期变化"),"原单延期变化—+90 分钟");
        assert.equal(line("急件延期"),"急件延期—0 分钟");
        $("choices").children[1].click();
        assert.equal(line("原单累计延期"),"原单累计延期60 分钟60 分钟");
        assert.equal(line("原单延期变化"),"原单延期变化—0 分钟");
        assert.equal(line("急件延期"),"急件延期—120 分钟");
        assert.equal($("export").disabled,true);
        assert.match($("source").textContent,/本次 IST 运行/);
        assert.doesNotMatch($("trace").textContent,/IST 历史记录/);
        w.close();
        """, dict(run_id="e"*32, case_id="conflict", notice=True, status="awaiting_choice",
                  transport="paired", events=[], result=options, choice=None, selection=None))

    def test_pairing_requires_exact_code_and_safe_service_url(self):
        self.js(r"""
        const html=page;
        const good="http://ist.example:8080/agent-debug/example_123", valid="IST 配对码 012345abcdef";
        async function inspect(agent_url,message,transport="paired"){
          const snapshot={run_id:"stored",case_id:"conflict",notice:false,status:"running",
            events:[{message}],transport,agent_url};
          const view=mount(html,"http://127.0.0.1:8767/",async()=>({ok:true,json:async()=>snapshot}),"stored");
          await wait(()=>!view.$("history").hidden);
          return view;
        }
        for(const unsafe of ["javascript:alert(1)","//ist.example/agent-debug/x",good+"?token=leak",
          good+"#frag",good+"?",good+"/extra",good.replace("ist.","user:abc@ist."),undefined]){
          const {w,$}=await inspect(unsafe,valid);
          assert.equal($("pair-panel").hidden,false);
          assert.equal($("pair-link").hidden,true);
          assert.equal($("pair-link").hasAttribute("href"),false);
          w.close();
        }
        for(const message of ["前缀"+valid,valid+" ",valid+"0",valid.toUpperCase(),valid.slice(0,-1)]){
          const {w,$}=await inspect(good,message);
          assert.equal($("pair-panel").hidden,true);
          w.close();
        }
        const direct=await inspect(good,valid,"gateway");
        assert.equal(direct.$("pair-panel").hidden,true);
        assert.equal(direct.$("live-mode").textContent,"IST 实时");
        direct.w.close();
        const validPair=await inspect(good,valid);
        assert.equal(validPair.$("pair-link").href,good);
        validPair.w.close();
        """, {})

    def test_health_retry_and_blocked_run(self):
        self.js(r"""
        const html=page;
        const replies=[{ready:false,error:"<img>连接不可用"},{ready:true},
          {run_id:"test",status:"running"},
          {run_id:"test",case_id:"conflict",notice:false,status:"blocked",events:[],result:null}];
        const {w,$}=mount(html,"http://127.0.0.1:8767/",async()=>({ok:true,json:async()=>replies.shift()}));
        await wait(()=>!$("refresh-run").hidden);
        assert.match($("live-error").textContent,/连接不可用/);
        assert.equal($("live-error").querySelector("img"),null);
        assert.equal($("start").disabled,true);
        $("refresh-run").click();
        await wait(()=>!$("start").disabled);
        $("start").click();
        await wait(()=>!$("new-run").hidden);
        assert.equal($("workspace").hidden,true);
        assert.match($("connection").textContent,/没有可采纳/);
        assert.equal(replies.length,0);
        w.close();
        """, {})

    def test_restored_selection_keeps_b0_but_no_unverified_b1(self):
        self.js(r"""
        const html=page;
        const responses=[{...input,status:"selecting"},
                         {...input,status:"failed",error:"未收到采纳回执"}];
        const {w,$,downloads}=mount(html,"http://127.0.0.1:8767/",async url=>({
          ok:true,json:async()=>url==="/api/health"?{ready:true}:responses.shift()
        }),input.run_id);
        await wait(()=>!$("workspace").hidden);
        assert.equal($("choices").children[2].getAttribute("aria-pressed"),"true");
        assert.equal($("adopt").disabled,true);
        assert.equal($("export").disabled,true);
        await wait(()=>!$("new-run").hidden);
        assert.match($("live-error").textContent,/未收到采纳回执/);
        assert.equal($("export-base").hidden,false);
        $("export-base").click();
        $("export").click();
        assert.deepEqual(downloads,[input.result.baseline]);
        assert.equal($("adopt").disabled,true);
        assert.equal($("export").disabled,true);
        w.close();
        """, dict(run_id="b"*32, events=[], case_id="conflict", notice=False,
                  result=dict(run("conflict"), mode="ist_live"), selection=None, choice="stable"))


if __name__ == "__main__":
    unittest.main()
