
// The local workbench service stamps each page. File previews stay self-contained.
(function liveWorkbench(){
  const csrf=document.querySelector('meta[name="machina-csrf"]')?.content;
  if(!csrf||!["http:","https:"].includes(location.protocol))return;

  const storageKey="machina-last-run";
  const validId=id=>typeof id==="string"&&/^[a-zA-Z0-9_-]{1,96}$/.test(id);
  const phases={
    checking:"正在检查本机服务", ready:"待发起 · 未调用 IST", unavailable:"服务暂不可用",
    starting:"正在创建会话", running:"等待 IST 返回", awaiting_choice:"IST 已返回 · 等待选择",
    selecting:"正在核对采纳回执", selected:"IST 已确认 B1", blocked:"没有可采纳的方案",
    failed:"本轮未完成", interrupted:"无法确认运行状态", resuming:"正在查询运行状态"
  };
  const archiveBadge=$("connection").textContent;
  let active=true, run={}, paired=false, agentURL="";
  const reportError=message=>{throw new Error(message);};
  const invalid=()=>reportError("收到的运行记录与本轮请求不一致，已停止采纳。");

  async function api(path,payload){
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),15000);
    const options={cache:"no-store",mode:"same-origin",referrerPolicy:"same-origin",
      redirect:"error",credentials:"same-origin",signal:controller.signal};
    if(payload)Object.assign(options,{method:"POST",body:JSON.stringify(payload),
      headers:{"X-Machina-CSRF":csrf,"Content-Type":"application/json"}});
    let response, body;
    try{
      response=await fetch("/api/"+path,options);
      body=await response.json();
    }catch{
      reportError("未收到本机服务的有效响应。请检查连接，再查询运行状态。");
    }finally{clearTimeout(timer);}
    if(!response.ok){
      const error=new Error(body?.error||"本机服务未接受请求。");
      error.status=response.status;
      throw error;
    }
    return body;
  }

  function remember(id){
    try{
      if(id)sessionStorage.setItem(storageKey,id);
      else sessionStorage.removeItem(storageKey);
    }catch{/* Private tabs may not support restoration. */}
  }

  // Use only the URL returned by our local service, never one from an event or a record.
  function agentLink(value){
    if(typeof value!=="string"||!/^https?:\/\/[^/?#@\\\s]+\/agent-debug\/[a-zA-Z0-9_-]+$/.test(value))return "";
    try{return new URL(value).href;}catch{return "";}
  }

  function configureTransport(source){
    paired=source.transport==="paired";
    agentURL=paired?agentLink(source.agent_url):"";
    $("live-mode").textContent=paired?"IST 配对":"IST 实时";
    $("pair-info").hidden=!paired;
    $("start").textContent=paired?"创建 IST 配对":"运行 IST 排程";
  }

  function showPairing(){
    const {code,status}=run;
    const panel=$("pair-panel"),link=$("pair-link"),instruction=$("pair-instruction");
    // A local click precedes the stock check and the actual choice write.
    // A paused IST turn can read the decision only after the relay confirms it.
    const selecting=status==="selecting"&&run.choiceRecorded;
    const delayed=status==="running"&&run.claimed&&Date.now()-run.claimedAt>=90000;
    panel.hidden=!paired||!code||run.reconnecting||!(selecting||delayed||(status==="running"&&!run.claimed));
    if(panel.hidden){
      link.removeAttribute("href");
      instruction.textContent=$("pair-code").textContent=$("pair-feedback").textContent="";
      return;
    }
    const text=selecting?
      `请继续智铣工作台配对 ${code}。先调用 exchange_schedule，action=wait。仅当返回 chosen 时，按 choice 调用一次 machina_plan 的 select。已有本次 select 结果就沿用，禁止重复采纳。然后必须再调用 exchange_schedule，action=finish，code=${code}，payload 为 select 的 receipt 原文。收到 done 后才答复已交回。请勿直接在聊天里输出回执。`:
      delayed?
      `请继续智铣工作台配对 ${code}。沿用本次 take 的案例、通知和已取得的数据，补齐尚未完成的规则检索、风险、库存和工装查询。从尚未成功的阶段继续 machina_plan 的 inspect、stock、prepare、full、options。使用平台 ReAct 的 TOOL_CALL 格式，每次只调用一个工具，收到真实回包再继续。用 exchange_schedule 的 offer 交回 brief 原文，等待工作台选择。未收到 chosen 不得 select。`:
      `智铣工作台配对 ${code}。请调用 exchange_schedule，action=take，code=${code}，payload 为空，严格执行返回的教学任务。用 offer 交回 brief，只有收到 chosen 才能 select。若仍未选择，请先等待或暂停。`;
    link.hidden=selecting||delayed||!agentURL;
    if(link.hidden)link.removeAttribute("href");
    else link.href=agentURL;
    if(instruction.textContent===text)return; // Retain manual selection across polls.
    $("pair-code").textContent=code;
    $("pair-hint").textContent=selecting?
      "正在等候回执。若 IST 已暂停，或只在对话中给出 B1，请将下方指令发回原对话。":
      delayed?"若 IST 对话已停止且没有交回候选，请把续排指令发回原对话。若仍在运行，请继续等待。":
      "请把下方指令发到 IST 智铣的新对话。已发送则无需重复，回到此页等待候选方案。";
    $("pair-copy").textContent=selecting?"复制继续指令":delayed?"复制续排指令":"复制配对指令";
    $("pair-feedback").textContent="";
    instruction.textContent=text;
  }

  $("pair-copy").onclick=async()=>{
    const instruction=$("pair-instruction"),text=instruction.textContent;
    if(!active||!text)return;
    try{
      await navigator.clipboard.writeText(text);
      if(instruction.textContent===text)$("pair-feedback").textContent="已复制指令。";
    }catch{
      if(!active||instruction.textContent!==text)return;
      const range=document.createRange(),selection=window.getSelection();
      range.selectNodeContents(instruction);
      selection.removeAllRanges();
      selection.addRange(range);
      $("pair-feedback").textContent="请按 ⌘C 或 Ctrl+C 复制选中的指令。";
    }
  };

  // Compare the exact reviewed plans and report, independent of JSON key order.
  function identical(a,b){
    if(a===b)return true;
    if(!a||!b||typeof a!=="object"||typeof b!=="object"||Array.isArray(a)!==Array.isArray(b))return false;
    const keys=Object.keys(a);
    return keys.length===Object.keys(b).length&&keys.every(k=>Object.hasOwn(b,k)&&identical(a[k],b[k]));
  }

  function acceptSnapshot(snapshot){
    const {run_id,case_id,notice,status,events,result,selection,error,choice}=snapshot;
    if(run_id!==run.id||!["running","awaiting_choice","selecting","selected","failed","blocked"].includes(status)
       ||!["teacher","conflict"].includes(case_id)||typeof notice!=="boolean"||!Array.isArray(events)
       ||(selection!=null&&status!=="selected")||(status==="running"&&run.result)
       ||(status==="awaiting_choice"&&(choice!=null||run.acknowledged))
       ||(run.caseId&&(case_id!==run.caseId||notice!==run.notice)))invalid();
    if(status==="awaiting_choice"||status==="selected"||
       (result&&["failed","selecting"].includes(status))){
      try{validateRecord(result);}catch{invalid();}
      if(result.mode!=="ist_live"||result.case.case_id!==case_id||Boolean(result.notice)!==notice
         ||(notice&&(result.notice.notice_id!=="MX-N01"||result.notice.version!=="v1")))invalid();
      if(run.result&&(!identical(run.result.baseline,result.baseline)||
          !identical(run.result.candidates,result.candidates)||!identical(run.result.evaluation,result.evaluation)))invalid();
      const confirmed=choice??selection?.strategy;
      if(confirmed!=null&&(!result.evaluation.nondominated.includes(confirmed)||
         (run.choice&&run.choice!==confirmed)))invalid();
      if(status==="selected"){
        const key=selection?.strategy;
        if(!result.evaluation.nondominated.includes(key)||selection.status!=="selected"||
           selection.case_id!==case_id||confirmed!==key||!selection.report?.valid||
           !identical(selection.baseline,result.baseline)||!identical(selection.plan,result.candidates[key])||
           !identical(selection.report,result.evaluation.reports[key]))invalid();
        run.selection=selection;
      }
      if(confirmed!=null){
        if(run.result&&!run.choice)run.otherTab=true;
        run.choice=confirmed;
        run.acknowledged=true;
      }else if(status==="awaiting_choice")run.choice=null;
      run.result=result;
    }
    Object.assign(run,{caseId:case_id,notice,status,events,error});
    if(snapshot.transport)configureTransport(snapshot);
    if(paired)for(const event of events){
      const match=typeof event?.message==="string"&&event.message.match(/^IST 配对码 ([a-f0-9]{12})$/);
      if(match)run.code=match[1];
      if(event?.message==="IST 已认领本次配对，等待智能体返回候选方案"){
        run.claimed=true;
        run.claimedAt??=Date.parse(event.at)||Date.now();
      }
      if(typeof event?.message==="string"&&
         /^(已提交计划员选择|只读查询已核实本轮选择)(。|$)/.test(event.message)){
        run.choiceRecorded=true;
      }
      if(event?.message==="本次状态查询未收到响应，正在重查。不会重复发送选择")run.reconnecting=true;
      if(event?.message==="已恢复教学接口连接，已读回同一配对的状态")run.reconnecting=false;
    }
  }

  function showEvents(){
    const items=run.events??[];
    const list=$("events");
    const keepEnd=list.scrollTop+list.clientHeight>=list.scrollHeight-8;
    $("history").hidden=!items.length;
    $("event-count").textContent=items.length+" 条";
    list.replaceChildren(...items.map(e=>{
      const item=el("li"),time=new Date(e.at);
      if(Number.isFinite(time.getTime())){
        const stamp=el("time","",time.toLocaleTimeString("zh-CN",{hour12:false,timeZone:"Asia/Shanghai"}));
        stamp.dateTime=time.toISOString();
        item.append(stamp);
      }
      item.append(el("span","",e.message));
      return item;
    }));
    if(keepEnd)list.scrollTop=list.scrollHeight;
  }

  function show(){
    if(!active)return;
    const {status,id,caseId,notice,error,result}=run;
    const pending=["starting","running","resuming","selecting"].includes(status);
    const form=!id&&status!=="starting";
    $("live-form").hidden=!form;
    $("start").disabled=status!=="ready";
    $("save").hidden=$("export-base").hidden=$("workspace").hidden=!result;
    $("refresh-run").hidden=status!=="interrupted"&&status!=="unavailable";
    $("refresh-run").textContent=id?"重新查询状态":"重新检查服务";
    $("new-run").hidden=!id||pending;
    const last=run.events?.at(-1)?.message;
    let phase=paired&&status==="running"?(run.claimed?"IST 已认领 · 等待候选":
      run.code?"等待 IST 配对":"正在获取配对码"):phases[status];
    if(status==="selecting"&&!run.choiceRecorded&&
       (last?.includes("正在复查库存和程序版本")||last?.startsWith("库存与工装暂未取齐"))){
      phase="正在复查库存与工装";
    }
    $("connection").textContent=phase;
    $("connection").className="badge "+(error?"accent":result?"ok":"muted");
    $("run-label").textContent=caseId?cases[caseId]+(notice?" · MX-N01 v1":" · 无维护通知")+
      (id?" · 运行 "+id.slice(0,8):""):"";
    const message=pending?(last&&(!run.code||last!=="IST 配对码 "+run.code)?last:phase+"…"):
      status==="blocked"?"请复核交期和可用设备，重新生成候选。":"";
    if($("run-status").textContent!==message)$("run-status").textContent=message;
    $("run-panel").hidden=form&&status==="ready";
    $("live-error").hidden=!error;
    $("live-error").textContent=error||"";
    showPairing();
    showEvents();
    if(result){
      if(session!==run||selected!==run.selection||(run.choice&&strategy!==run.choice)){
        displayRecord({data:result,file:"IST · "+id.slice(0,8)},false,run);
      }else decisions();
    }else{
      session=null;
      selected=null;
      $("export").disabled=$("adopt").disabled=true;
    }
  }

  function setMode(live){
    active=live;
    $("live").hidden=!live;
    $("archive").hidden=live;
    $("warning").textContent="";
    for(const button of $("modes").querySelectorAll("button")){
      const on=(button.id==="live-mode")===live;
      button.classList.toggle("on",on);
      button.setAttribute("aria-pressed",on);
    }
    if(live)return show();
    $("connection").className="badge";
    $("connection").textContent=archiveBadge;
    $("workspace").hidden=$("save").hidden=false;
    $("export-base").hidden=true;
    load($("cases").selectedIndex);
  }

  function interrupt(error){
    run.status="interrupted";
    run.error=error.message;
    show();
  }

  // A focus check may finish after a new run or a selection has begun.
  // Discard that read and never re-submit a POST after a timeout.
  async function poll(passive=false){
    const owner=run,previous=run.result;
    const stale=()=>owner!==run||passive&&(run.status!=="awaiting_choice"||run.result!==previous);
    try{
      while(true){
        const snapshot=await api("runs/"+run.id);
        if(stale())return;
        // The transport of this run can differ from the current service default.
        if(run.status==="resuming"&&!snapshot.transport){
          try{configureTransport(await api("health"));}catch{/* Existing results remain usable. */}
        }
        acceptSnapshot(snapshot);
        if(passive&&run.status==="awaiting_choice")return;
        passive=false;
        if(!["running","selecting"].includes(run.status)){
          $("history").open=!run.result;
          show();
          return;
        }
        show();
        await new Promise(resolve=>setTimeout(resolve,1000));
      }
    }catch(error){if(!stale())interrupt(error);}
  }

  async function syncChoice(){
    if(!active||run.status!=="awaiting_choice"||run.syncing)return;
    const owner=run;
    owner.syncing=true;
    try{await poll(true);}finally{owner.syncing=false;}
  }

  async function adopt(choice){
    if(!active||run.status!=="awaiting_choice"||!run.result.evaluation.nondominated.includes(choice))return;
    Object.assign(run,{status:"selecting",choice});
    show();
    try{
      const receipt=await api("runs/"+run.id+"/select",{choice});
      if(receipt.run_id!==run.id||receipt.status!=="selecting")invalid();
      run.acknowledged=true;
      await poll();
    }catch(error){
      // A 409 means this POST was rejected. Another tab may already have
      // locked the run. Verify its actual receipt against the reviewed plans.
      if(error.status!==409)return interrupt(error);
      run.choice=null;
      run.status="resuming";
      show();
      await poll();
    }
  }

  async function setup(){
    run={status:"checking",selection:null,adopt};
    show();
    try{
      const health=await api("health");
      configureTransport(health);
      if(health.ready!==true)reportError(health.error||"IST 连接尚未配置。");
      run.status="ready";
    }catch(error){
      run.status="unavailable";
      run.error=error.message;
    }
    show();
  }

  $("live-form").onsubmit=async event=>{
    event.preventDefault();
    if(!active||run.status!=="ready")return;
    const case_id=$("live-case").value,notice=$("live-notice").checked;
    const instruction=$("instruction").value.trim();
    Object.assign(run,{status:"starting",error:null,caseId:case_id,notice});
    $("history").open=true;
    show();
    try{
      const receipt=await api("runs",{case_id,notice,instruction});
      if(!validId(receipt.run_id)||receipt.status!=="running")invalid();
      run.id=receipt.run_id;
      run.status="running";
      remember(run.id);
      show();
      await poll();
    }catch(error){
      run.status="ready";
      run.error=error.message;
      show();
    }
  };
  $("new-run").onclick=()=>{
    if(!active||$("new-run").hidden)return;
    remember(null);
    $("instruction").value="";
    $("live-notice").checked=false;
    setup();
  };
  $("refresh-run").onclick=()=>{
    if(!active||$("refresh-run").hidden)return;
    if(!run.id)return setup();
    run.status="resuming";run.error=null;
    show();
    poll();
  };

  $("live-case").onchange=()=>{
    $("case-details").textContent=$("live-case").value==="teacher"?
      "WO102 于 D2 12:00 到期，WO104 于 D1 18:00 到期。":
      "WO102 的交期提前到 D1 17:30，与 D1 18:00 到期的急单 WO104 竞争同一台设备。";
  };
  $("live-case").onchange();
  $("modes").hidden=false;
  $("offline-mode").onclick=()=>{if(active)setMode(false);};
  $("live-mode").onclick=()=>{if(!active){setMode(true);syncChoice();}};
  window.addEventListener("focus",syncChoice);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)syncChoice();});
  let previous;
  try{previous=sessionStorage.getItem(storageKey);}catch{/* Session storage unavailable. */}
  if(validId(previous)){
    run={id:previous,status:"resuming",selection:null,adopt};
    $("history").open=true;
    setMode(true);
    poll();
  }else{
    setup();
    setMode(true);
  }
})();
