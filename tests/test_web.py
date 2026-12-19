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
