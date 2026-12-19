"use strict";
const $ = id => document.getElementById(id);
const records = JSON.parse($("records").textContent);
const rules = JSON.parse($("rules").textContent);
const bundled = records.length;
const strategies = {urgent:"急件优先", protect:"保护承诺", stable:"最少改动"};
const cases = {teacher:"附件 3 · 原始案例",conflict:"交期冲突",health:"健康监测"};
const pct = x => (x*100).toFixed(1).replace(/\.0$/,"")+"%";
const clock = (min, day=true) => {
  min += 480;
  return (day ? "D"+(1+Math.floor(min/1440))+" " : "")+
    String(Math.floor(min/60)%24).padStart(2,"0")+":"+String(min%60).padStart(2,"0");
};
const minutes = n => n+" 分钟";
const signed = n => (n>0?"+":"")+n;
const span = op => op.machine_id+" · "+clock(op.start)+"–"+clock(op.end,Math.floor((op.start+480)/1440)!==Math.floor((op.end+480)/1440));
function el(tag, cls="", text=""){
  const node=document.createElement(tag);
  node.className=cls;
  node.textContent=text;
  return node;
}
function table(id,cols,rows){
  const t=el("table");
  for(const [i,row] of [cols,...rows].entries()){
    const tr=el("tr");
    row.forEach(c=>tr.append(el(i?"td":"th","",c)));
    t.append(tr);
  }
  $(id).replaceChildren(t);
}
function save(data, file){
  const a=el("a");
  a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)+"\n"],{type:"application/json"}));
  a.download=file;
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),5000);
}
let data, strategy, mode="diff", selected=null, imported=false, session=null, proofs=null;
const options=()=>data.evaluation.nondominated;
const report=()=>data.evaluation.reports[strategy];
function addRecord({file,data}, index){
  const inspection=data.inspections.find(m=>m.signal),risk=inspection?.signal;
  const title=data.notice?(data.case.case_id==="conflict"?"交期冲突 + 维护 · ":"维护通知 · ")+data.notice.notice_id:cases[data.case.case_id]+
    (risk?" · "+(risk.flag?(inspection.grade===1?"复检降级":"末段预警"):"早期"):"");
  $("cases").add(new Option(index>=bundled?"导入 · "+file:title, index));
}
function load(index){
  $("cases").value=String(index);
  displayRecord(records[index],index>=bundled);
}
function displayRecord(record, preview, liveSession=null){
  data=record.data; imported=preview; session=liveSession;
  proofs=(!preview&&!liveSession&&record.proofs)||null;
  $("export-base").hidden=imported;
  selected=session?.selection??null; mode="diff";
  $("steps").replaceChildren();
  strategy=selected?.strategy??session?.choice??session?.preview??data.recommendation.strategy;
  const urgent=data.case.event.order;
  $("meta").textContent="机加工车间   /   "+clock(data.case.event.at)+"  插单   ·   "+urgent.order_id;
  $("title").textContent=urgent.name+"急件能在 "+clock(urgent.due)+" 前交付吗？";
  $("intro").textContent="原单 "+data.case.orders.length+" 张  ·  "+data.case.machines.length+" 台机床  ·  换型 "+data.case.setup+" 分钟  ·  "+record.file;
  $("warning").textContent=imported?"外部文件仅供预览，校验结论来自文件。请先用 web/build.py 复核后再采纳。":"";
  paint();
}
function decisions(){
  const ev=data.evaluation, m=report().metrics, urgent=data.case.event.order.order_id;
  const locked=session && session.status!=="awaiting_choice";
  $("count").textContent="保留 "+options().length+" / "+Object.keys(data.candidates).length+" 个候选";
  const cards=options().map(s=>{
    const r=ev.reports[s], x=r.metrics;
    const card=el("button","choice"+(strategy===s?" on":""));
    card.setAttribute("aria-pressed",strategy===s);
    card.disabled=!!locked;
    const header=el("span","row");
    const hint=selected?.strategy===s?" · 已采纳":!selected&&data.recommendation.strategy===s?" · 推荐":"";
    header.append(el("span","title",strategies[s]),el("small",r.valid?"ok":"accent",(r.valid?"校验通过":"未通过")+hint));
    card.append(header,el("span","value",x.urgent_delay?"急件延期 "+minutes(x.urgent_delay):"急件 "+clock(x.order_end[urgent],false)+" 完成"),
      el("span","label","原单延期 "+x.original_late_count+" 张 · 共 "+minutes(x.original_delay)),
      el("span","label","变更 "+x.change_count+" 道 · 移动 "+minutes(x.moved_minutes)));
    card.onclick=()=>{
      if(session)session.preview=s;
      strategy=s; selected=null;
      if(mode==="base")mode="diff";
      paint();
      $("choices").children[options().indexOf(s)].focus();
    };
    return card;
  });
  $("choices").replaceChildren(...cards);
  $("verdict").textContent=(selected?"已采纳「":"预览「")+strategies[strategy]+"」 · 急件"+(m.urgent_delay?"超期 "+minutes(m.urgent_delay):
    "按期，余量 "+minutes(data.case.event.order.due-m.order_end[urgent]))+"。原有工序变更 "+m.change_count+"/"+m.original_op_count+"（"+pct(m.change_rate)+"）。";
  const skipped=Object.entries(ev.omitted).map(([s,why])=>"「"+strategies[s]+"」"+String(why).replace(/ (urgent|protect|stable) /g,(_,key)=>"「"+strategies[key]+"」"));
  $("reason").textContent=(selected?"原推荐":"推荐")+"「"+strategies[data.recommendation.strategy]+"」。"+data.recommendation.reason+(skipped.length?" "+skipped.join("。")+"。":"");
  $("adopt").disabled=imported||!report().valid||!!selected||!!locked;
  $("adopt").textContent=selected?"已采纳":session?.status==="selecting"?"正在确认…":
    session?"确认采纳「"+strategies[strategy]+"」":"采纳此方案";
  $("export").disabled=!selected;
  $("tabs").querySelector('[data-mode="new"]').textContent=selected?"新计划 B1":"重排预览";
  if(session){
    const origin=session.otherTab?"其他页面已提交本轮选择。":"";
    $("status").textContent=origin+(selected?"已确认「"+strategies[strategy]+"」，原计划 B0 仍可查看。导出的 B1 包含 B0 和校验报告。":
      locked?"此轮尚未确认 B1。":"等待计划员选择。确认采纳后，本轮方案将锁定。");
    return;
  }
  $("status").textContent=selected?"已在本页采纳「"+strategies[strategy]+"」，可导出 B1。未向 IST 发送选择。":
    imported?"仅预览外部记录。":"离线选择只在本页生效。切换方案或案例后需要重新采纳。";
}
function explainOp(op,operations){
  if(imported)return "";
  const {event,orders}=data.case, plan=data.candidates[strategy];
  const order=[...orders,event.order].find(o=>o.order_id===op.order_id);
  const changes=report().changes.find(c=>c.op_id===op.op_id);
  const facts=[];
  if(plan.frozen.includes(op.op_id)){
    facts.push("MX-05 · 插单时已开工或开始换型，机床和时间均冻结");
  }else if(mode!=="base"&&changes){
    facts.push("MX-05 · 受 "+event.order.order_id+" 插入影响，原定 "+clock(changes.before.start)+
      " 开工，偏移 "+minutes(signed(changes.delta_minutes)));
  }
  const previous=operations.find(o=>o.machine_id===op.machine_id&&o.end===op.setup_start);
  if(previous&&op.setup_start<op.start){
    facts.push("MX-04 · "+previous.op_id+" 完工后换型 "+minutes(op.start-op.setup_start));
  }
  if(data.notice?.machine_id===op.machine_id&&op.setup_start===data.notice.end){
    facts.push("MX-08 · "+data.notice.notice_id+" 的维护窗口在 "+clock(data.notice.end)+" 结束");
  }
  if(order){
    const end=(mode==="base"?data.baseline_report:report()).metrics.order_end[order.order_id];
    const slack=order.due-end;
    facts.push(order.order_id+" 交期 "+clock(order.due)+"，"+
      (slack<0?"延期 "+minutes(-slack):slack===0?"准时完工":"余量 "+minutes(slack)));
  }
  return facts.length?"。"+facts.join("。")+"。":"";
}
function gantt(){
  const plan=data.candidates[strategy], base=data.baseline.operations, event=data.case.event;
  const operations=mode==="base"?base:plan.operations;
  const names=new Map([...data.case.orders,event.order].flatMap(o=>o.operations.map(op=>[op.op_id,op.name])));
  const limit=Math.ceil(Math.max(...[base,...options().map(k=>data.candidates[k].operations)].flat().map(o=>o.end))/120)*120;
  const pos=n=>100*n/limit+"%";
  const box=(item,left,right)=>{item.style.left=pos(left);item.style.width=pos(right-left);return item;};
  const root=$("gantt");
  root.replaceChildren(); root.style.setProperty("--grid",pos(120));
  $("tabs").querySelectorAll("button").forEach(b=>{
    b.classList.toggle("on",b.dataset.mode===mode);
    b.setAttribute("aria-pressed",b.dataset.mode===mode);
  });
  const ticks=el("div","ticks"), first=el("div","lane");
  for(let t=0;t<=limit;t+=120){
    const midnight=(t+480)%1440===0;
    const tick=el("span",midnight?"tick midnight":"tick",clock(t,midnight));tick.style.left=pos(t);ticks.append(tick);
  }
  first.append(el("span","machine","D1 →"),ticks);
  root.append(first);
  for(const m of data.inspections){
    const mid=m.machine_id, lane=el("div","lane"),track=el("div","track");
    const outage=(a,b,why)=>{
      if(a<limit&&b>a)track.append(box(el("span","down",why),a,Math.min(b,limit)));
    };
    if(!m.available)outage(0,limit,m.reason);
    else{
      let cursor=0;
      for(const [a,b] of m.windows){outage(cursor,a,"维护");cursor=b;}
      outage(cursor,limit,"维护");
    }
    if(mode==="diff")for(const op of base.filter(o=>o.machine_id===mid&&plan.changed.includes(o.op_id))){
      track.append(box(el("span","ghost"),op.start,op.end));
    }
    for(const op of operations.filter(o=>o.machine_id===mid)){
      const id=op.op_id;
      const cls=plan.frozen.includes(id)?"frozen":op.order_id===event.order.order_id?"new":
        mode!=="base"&&plan.changed.includes(id)?"changed":"";
      if(op.setup_start<op.start)track.append(box(el("span","setup"),op.setup_start,op.start));
      const bar=box(el("button","bar "+cls,op.order_id.replace(/^WO/,"")),op.start,op.end);
      bar.title=id+" "+names.get(id)+" · "+span(op)+(cls==="frozen"?" · 已冻结":"")+
        (op.start>op.setup_start?" · "+clock(op.setup_start)+" 开始换型":"");
      bar.setAttribute("aria-label",bar.title);
      bar.onclick=()=>{
        root.querySelectorAll(".focus").forEach(b=>b.classList.remove("focus"));
        bar.classList.add("focus");
        $("focus").textContent=bar.title+explainOp(op,operations);
      };
      track.append(bar);
    }
    const line=el("span","event");line.style.left=pos(event.at);track.append(line);
    lane.append(el("span","machine",mid),track);root.append(lane);
  }
  $("focus").textContent="虚线标记 "+clock(event.at)+" 插单时刻。点击工序查看时间和换型记录。";
}
function analysisPanel(){
  const r=report(), a=data.baseline_report.metrics,b=r.metrics, current=data.candidates[strategy];
  $("delta").textContent="累计偏移 "+minutes(b.moved_minutes)+" · 工期变化 "+minutes(signed(b.makespan-a.makespan));
  const rows=r.changes.map(c=>[c.op_id,span(c.before),span(c.after),minutes(signed(c.delta_minutes))]);
  for(const op of current.operations.filter(o=>o.order_id===data.case.event.order.order_id))
    rows.push([op.op_id,"—",span(op),"新增"]);
  table("moves",["工序","原计划 B0","重排后","开工偏移"],rows);
  $("valid").textContent=r.valid?"硬约束通过":"存在违规";
  $("valid").className=r.valid?"ok":"accent";
  table("metrics",["指标","全量 B0","重排 · "+strategies[strategy]],[
    ["最后完工",clock(a.makespan),clock(b.makespan)],
    ["按期交付",a.on_time_count+"/"+a.order_count,b.on_time_count+"/"+b.order_count],
    ["原单按期率",pct(a.original_on_time_rate),pct(b.original_on_time_rate)],
    ["原单累计延期",minutes(a.original_delay),minutes(b.original_delay)],
    ["原单延期变化","—",minutes(signed(b.original_delay-a.original_delay))],
    ["急件延期","—",minutes(b.urgent_delay)],
    ["设备利用率",pct(a.utilization),pct(b.utilization)],
    ["负载标准差",pct(a.load_std),pct(b.load_std)],
    ["换型耗时",minutes(a.setup_minutes),minutes(b.setup_minutes)]
  ]);
  const previous=data.baseline_report.warnings?.filter(w=>w.code==="LATE").map(w=>w.message)||[];
  const prefix=previous.length?"插单前已有延期（"+previous.join("、")+"）。当前方案中，":"";
  $("warnings").textContent=prefix+([...r.errors,...r.warnings].map(w=>w.message).join(" · ")||"没有记录到违规或延期。");
}
function evidence(){
  const signals=data.inspections.some(m=>m.signal);
  const trace=$("trace");trace.replaceChildren();
  const proof=proofs?.[strategy];
  if(proofs){
    trace.append(el("strong","","IST 历史记录 · "+strategies[strategy]));
    if(proof){
      trace.append(el("p","note trace",
        "核对 "+proof.rules.length+" 条规则、"+proof.inventory_orders+" 张工单库存和 "+proof.tooling_operations+" 道工序的工装。\n"+
        "晚期振动样本得分 "+proof.risk.toFixed(4)+"，仅提示复检。\n"+
        "历史会话共 "+proof.turns+" 轮"+(proof.recovered?"，曾恢复执行":"")+"。服务端记录 "+proof.choice_writes+" 次选择、"+proof.finish_writes+" 次回执。"));
    }else{
      trace.append(el("p","note","该方案曾作为候选返回。归档中没有这项选择的 IST 采纳回执。"));
    }
  }
  const affected=mid=>data.candidates[strategy].operations.filter(o=>o.machine_id===mid).map(o=>o.op_id).join("、")||"无";
  for(const m of data.inspections.filter(m=>m.signal)){
    const signal=m.signal;
    trace.append(el("strong","",m.machine_id+" · 试验振动风险"),
      el("p","note trace",(signal.bearing||"轴承")+" · 记录 "+(signal.record??"—")+"\n"+
        "学生模型分数 "+pct(signal.risk)+"，阈值 "+pct(signal.threshold)+"。\n"+
        (signal.flag?"建议复检。":"未触发预警。")+"\n"+m.rule+" · "+m.reason+"\n"+
        "当前分配 · "+affected(m.machine_id)),
      el("p","note","学生模型仅作教学仿真风险提示。分数反映试验末段振动特征，无法推断实际机床精度或剩余寿命。降级要有独立的复检依据。"));
  }
  if(data.notice){
    const n=data.notice;
    trace.append(el("strong","",n.notice_id+" · "+n.version+" · "+n.rule_id),
      el("p","note trace",n.source),
      el("p","note","日历扣除 "+minutes(n.removed_minutes)+"。"+n.machine_id+" 当前分配 · "+affected(n.machine_id)));
  }
  const root=$("steps");
  const opened=Array.from(root.children).map(d=>d.open);
  root.replaceChildren();
  $("source").textContent=(session?"本次 IST 运行与独立校验":imported?"导入文件中的运行记录":
    proofs?"IST 实测回放，当前未调用平台":
    data.mode==="local_http_mcp"?"记录来源 · 本机 HTTP 与 MCP 调用":"记录来源 · 已保存的接口输入")+"。点击各步核对明细。";
  function step(n,title,tag,lines,details){
    const d=el("details"),head=el("summary");
    d.open=opened[n-1]??(n===1);
    head.append(el("span","num","0"+n),el("strong","",title),el("span","tag",tag));d.append(head);
    lines.forEach(s=>d.append(el("p","note",s)));
    if(!imported&&data.case.case_id!=="health"){
      const links=[[],data.notice?["MX-01","MX-08"]:["MX-01"],["MX-02"],["MX-03"],["MX-04"],["MX-05","MX-06"],["MX-07"]];
      for(const code of links[n]){
        const rule=el("details");
        rule.append(el("summary","muted",rules[code].title),el("p","note",rules[code].body));
        d.append(rule);
      }
    }
    const raw=el("details");raw.append(el("summary","muted","原始记录"),el("pre","",JSON.stringify(details,null,2)));d.append(raw);
    root.append(d);
  }
  const lines=data.inspections.map(m=>m.machine_id+" · "+m.reason+(m.signal?"\n振动末段分数 "+pct(m.signal.risk)+"，阈值 "+pct(m.signal.threshold)+"。":""));
  if(data.notice)lines.push(data.notice.notice_id+" · "+data.notice.machine_id+" 维护 "+clock(data.notice.start)+" 至 "+clock(data.notice.end));
  step(1,"设备点检",signals?"本地模型":"点检规则",lines,{machines:data.inspections,notice:data.notice});
  step(2,"物料齐套","HTTP API",data.stock.map(x=>x.order_id+" · "+x.state+"\n最早开工 "+clock(x.release)),{stock:data.stock,sources:data.sources});
  step(3,"生产准备","MCP",data.ready.map(x=>x.op_id+" · "+x.version+" · "+x.machines.join(" / ")),{ready:data.ready,tooling:data.case.tooling,sources:data.sources});
  step(4,"全量排程","机理模型",["原计划 "+data.baseline.operations.length+" 道工序，最后完工 "+clock(data.baseline_report.metrics.makespan)],data.baseline);
  step(5,"插单重排","机理模型",["冻结 "+report().frozen.join("、"),(selected?"已采纳「":"当前预览「")+strategies[strategy]+"」"],data.candidates[strategy]);
  step(6,"独立校验","规则",["硬约束错误 "+report().errors.length+" 项，风险提示 "+report().warnings.length+" 项。"],report());
}
function paint(){decisions();gantt();analysisPanel();evidence();}
function choose(){
  if($("workspace").hidden||imported||selected||!options().includes(strategy)||!report().valid)return;
  if(session)return session.adopt(strategy);
  if(mode==="base"){mode="diff";gantt();}
  selected={status:"selected",case_id:data.case.case_id,strategy,baseline:data.baseline,
    plan:data.candidates[strategy],report:report(),rule:"MX-06"};
  decisions();evidence();
}
$("cases").onchange=e=>load(Number(e.target.value));
$("tabs").querySelectorAll("button").forEach(b=>b.onclick=()=>{mode=b.dataset.mode;gantt();});
$("adopt").onclick=choose;
// Link live exports to the run label while preserving the verified JSON unmodified.
const fileId=()=>session?"."+session.id.slice(0,8):".offline";
$("export").onclick=()=>{
  if($("workspace").hidden||!selected||selected.strategy!==strategy)return;
  if(session&&(session.status!=="selected"||selected!==session.selection))return;
  save(selected,data.case.case_id+fileId()+"."+strategy+".selected.json");
};
$("export-base").onclick=()=>{
  if(!imported&&!$("workspace").hidden&&!$("export-base").hidden)
    save(data.baseline,data.case.case_id+fileId()+".B0.json");
};
$("save").onclick=()=>{if(!$("save").hidden)save(data,"machina"+fileId()+".record.json");};
function validateRecord(d){
  const opts=d.evaluation.nondominated;
  if(typeof d.case.case_id!=="string"||!Array.isArray(d.inspections)||!Array.isArray(d.stock)||!Array.isArray(d.ready))throw Error();
  if(!Object.hasOwn(cases,d.case.case_id)||
     d.status!=="awaiting_choice"||!Array.isArray(opts)||!opts.length||opts.length>3||
     !opts.includes(d.recommendation.strategy)||!d.baseline_report.valid||d.inspections.length>20||
     !opts.every(s=>typeof s==="string"&&Object.hasOwn(strategies,s)&&d.evaluation.reports[s].valid===true))throw Error();
  for(const p of [d.baseline,...opts.map(s=>d.candidates[s])]){
    if(!Array.isArray(p.operations)||!p.operations.length||p.operations.length>200||
      !p.operations.every(o=>Number.isInteger(o.end)&&o.end>0&&o.end<=14400))throw Error();
  }
}
$("file").onchange=async ev=>{
  const file=ev.target.files[0];ev.target.value="";
  if(!file)return;
  const previous=$("cases").selectedIndex;
  try{
    if(file.size>2000000)throw Error();
    const d=JSON.parse(await file.text());
    if($("archive").hidden)return;
    if(!["local_http_mcp","replayed_inputs","ist_live"].includes(d.mode))throw Error();
    validateRecord(d);
    const record={file:file.name,data:d};
    addRecord(record,records.length);
    records.push(record);
    try{load(records.length-1);}
    catch(e){records.pop();$("cases").remove(records.length);throw e;}
  }catch{
    if($("archive").hidden)return;
    load(previous);
    $("warning").textContent="无法加载。请选择 demo.py 生成的完整候选记录（JSON，最多 2 MB）。";
  }
};
records.forEach(addRecord);load(0);
