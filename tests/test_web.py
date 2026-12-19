"""Run with unittest. DOM checks additionally use Node and jsdom when available."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from demo import run
from web.build import build, read_record
from workflow import adopt


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.paths = []
        for case in ("teacher", "conflict"):
            p = self.root / (case + ".json")
            p.write_text(json.dumps(run(case)), encoding="utf-8")
            self.paths.append(p)

    def test_recheck_and_safe_script(self):
        p = self.paths[0]
        r = read_record(p)["data"]
        r["inspections"][0]["reason"] = "</script><script>alert(1)</script>"
        p.write_text(json.dumps(r), encoding="utf-8")
        html = build(self.paths, self.root / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn(r"\u003c/script\u003e", html)
        self.assertIn("未连接 IST", html)
        self.assertNotIn("__SCRIPT__", html)
        self.assertNotIn("__RECORDS__", html)
        self.assertNotIn("__RULES__", html)
        r["evaluation"]["reports"]["urgent"]["metrics"]["change_count"] = 99
        p.write_text(json.dumps(r), encoding="utf-8")
        with self.assertRaises(ValueError):
            read_record(p)

    def test_health_and_notice(self):
        from web.build import ROOT
        notice = (ROOT / "knowledge" / "notice.txt").read_text(encoding="utf-8")
        risk = {"M3": {"flag": True, "risk": 0.8, "threshold": 0.7}}
        self.assertEqual(run("health", risk=risk)["inspections"][2]["grade"], 2)
        r = run("health", risk=risk, confirmed=True)
        self.assertEqual(r["inspections"][2]["grade"], 1)
        for name, record in [("health", r), ("notice", run("teacher", notice=notice))]:
            path = self.root / (name + ".json")
            path.write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(read_record(path)["data"]["case"], record["case"])

    def test_clicks_and_export_match_workflow(self):
        if not shutil.which("node") or subprocess.run(
            ["node", "-e", "require('jsdom')"], capture_output=True
        ).returncode:
            self.skipTest("Node + jsdom required for DOM interactions")
        path = build(self.paths, self.root / "index.html")
        checks = r"""
        const assert=require("node:assert/strict"),fs=require("node:fs");
        const {JSDOM}=require("jsdom");
        const dom=new JSDOM(fs.readFileSync(process.argv[1],"utf8"),{runScripts:"dangerously"});
        const w=dom.window, $=id=>w.document.getElementById(id);
        assert.equal($("steps").children.length,6);
        assert.equal($("choices").children.length,2);
        assert.equal($("export").disabled,true);
        assert.equal($("gantt").querySelectorAll(".ghost").length,2);
        $("tabs").children[0].click();
        assert.equal($("gantt").querySelectorAll(".bar").length,5);
        $("tabs").children[1].click();
        assert.equal($("gantt").querySelectorAll(".bar").length,7);
        $("gantt").querySelector(".bar").click();
        assert.match($("focus").textContent,/WO101/);
        $("cases").value="1";$("cases").dispatchEvent(new w.Event("change"));
        assert.equal($("choices").children.length,3);
        $("adopt").click();assert.equal($("export").disabled,false);
        $("choices").children[0].click();assert.equal($("export").disabled,true);
        $("adopt").click();
        let payload=null;
        w.Blob=class {constructor(parts){payload=JSON.parse(parts[0]);}};
        w.URL.createObjectURL=()=>"blob:fake";
        w.HTMLAnchorElement.prototype.click=()=>{};
        $("export").click();
        const imported=JSON.parse(fs.readFileSync(process.argv[2],"utf8"));
        imported.inspections[0].reason="<img src=x onerror=alert(1)>";
        const fakeInput={target:{files:[{name:"health.json",text:async()=>JSON.stringify(imported)}]}};
        $("file").onchange(fakeInput).then(()=>{
          assert.equal(w.document.querySelectorAll("img").length,0);
          assert.equal($("adopt").disabled,true);
          assert.equal($("export").disabled,true);
          assert.match($("warning").textContent,/预览/);
          console.log(JSON.stringify(payload));
          dom.window.close();
        });
        """
        result = subprocess.run(["node", "-e", checks, str(path), str(self.paths[0])],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), adopt(read_record(self.paths[1])["data"], "urgent"))

    def test_archived_choices_evidence_and_rule_links_are_offline_only(self):
        if not shutil.which("node") or subprocess.run(
                ["node", "-e", "require('jsdom')"], capture_output=True).returncode:
            self.skipTest("Node + jsdom required for DOM interactions")
        page = build(destination=self.root / "verified.html")
        checks = r"""
        const assert=require("node:assert/strict"),fs=require("node:fs");
        const {JSDOM}=require("jsdom");
        const downloads=[],payloads=[],requests=[];
        const dom=new JSDOM(fs.readFileSync(process.argv[1],"utf8"),{runScripts:"dangerously",
          beforeParse(w){
            w.fetch=(...args)=>requests.push(args);
            w.Blob=class {constructor(parts){payloads.push(JSON.parse(parts[0]))}};
            w.URL.createObjectURL=()=>"blob:offline";
            w.HTMLAnchorElement.prototype.click=function(){downloads.push(this.download)};
          }});
        const w=dom.window,$=id=>w.document.getElementById(id);
        const change=i=>{$("cases").value=String(i);$("cases").dispatchEvent(new w.Event("change"));};
        const bar=id=>Array.from($("gantt").querySelectorAll(".bar")).find(b=>b.title.startsWith(id+" "));
        (async()=>{
          assert.equal($("cases").options.length,7);
          assert.match($("source").textContent,/IST 实测回放/);
          assert.match($("trace").textContent,/曾恢复执行/);
          assert.match($("steps").textContent,/MX-05 · 插单与冻结范围 · v1.0/);
          assert.match($("steps").textContent,/M4 主轴振动超限/);
          assert.ok(!$("steps").textContent.includes("MX-08 · 临时维护通知"));
          $("choices").children[1].click();
          assert.match($("trace").textContent,/没有这项选择的 IST 采纳回执/);
          change(1);
          assert.equal($("export").disabled,true);
          $("export-base").click();
          assert.equal(downloads[0],"conflict.offline.B0.json");
          for(const card of Array.from($("choices").children).keys()){
            $("choices").children[card].click();
            assert.match($("trace").textContent,/1 次选择、1 次回执/);
            assert.match($("trace").textContent,/0.9401/);
          }
          $("choices").children[1].click();
          bar("WO103-1").click();
          assert.match($("focus").textContent,/受 WO104 插入影响.*偏移 \+90 分钟/);
          assert.match($("focus").textContent,/WO104-2 完工后换型 30 分钟/);
          bar("WO104-2").click();
          assert.match($("focus").textContent,/WO104 交期 D1 18:00，延期 60 分钟/);
          bar("WO102-1").click();
          assert.match($("focus").textContent,/MX-05.*冻结/);
          $("tabs").children[0].click();
          bar("WO103-1").click();
          assert.doesNotMatch($("focus").textContent,/受 WO104 插入影响/);
          $("adopt").click();$("export").click();
          assert.equal(downloads[1],"conflict.offline.protect.selected.json");
          assert.deepEqual(payloads[0],payloads[1].baseline);
          assert.match($("status").textContent,/未向 IST 发送选择/);
          change(2);
          assert.doesNotMatch($("trace").textContent,/IST 历史记录/);
          assert.match($("trace").textContent,/学生模型/);
          change(5);
          assert.match($("steps").textContent,/MX-08 · 临时维护通知/);
          bar("WO104-2").click();
          assert.match($("focus").textContent,/MX-N01 的维护窗口在 D1 16:00 结束/);
          change(6);
          assert.match($("cases").selectedOptions[0].text,/交期冲突 \+ 维护/);
          assert.match($("trace").textContent,/没有这项选择的 IST 采纳回执/);
          $("choices").children[1].click();
          assert.match($("trace").textContent,/共 3 轮，曾恢复执行/);
          assert.match($("warnings").textContent,/插单前已有延期.*WO102 预计超期 60 分钟/);
          assert.match($("metrics").textContent,/原单延期变化—0 分钟/);
          const r=JSON.parse($("records").textContent)[1];
          const imported={...r.data,proofs:r.proofs};
          await $("file").onchange({target:{files:[{name:"local.json",text:async()=>JSON.stringify(imported)}]}});
          assert.equal($("adopt").disabled,true);
          assert.equal($("export-base").hidden,true);
          assert.doesNotMatch($("source").textContent,/IST 实测回放/);
          assert.doesNotMatch($("trace").textContent,/IST 历史记录/);
          assert.equal(requests.length,0);
          dom.window.close();
        })().catch(e=>{console.error(e);process.exit(1)});
        """
        result = subprocess.run(["node", "-e", checks, str(page)], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(result.stderr, result.stderr)
