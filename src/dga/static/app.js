"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const ns = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs) => {
    const el = document.createElementNS(ns, tag);
    for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
    return el;
  };
  const node = (tag, cls="", ...children) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    for (const c of children) if (c !== null && c !== undefined) el.append(c instanceof Node ? c : String(c));
    return el;
  };
  const paths = {
    overview:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    activity:"M2 12h5l3-9 4 18 3-9h5",
    tasks:"M8 4H5v17h14V4h-3M8 3h8v4H8zM8 12l2 2 5-5M9 18h6",
    time:"M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18m0 4v5l4 2",
    shield:"M12 2 4 5v7q0 6 8 10 8-4 8-10V5zM9 12l2 2 4-5",
    tools:"M14 6a5 5 0 0 1 6-3l-4 4 2 2 4-4a6 6 0 0 1-7 7L6 21l-3-3 9-9q-1-2 2-3Z",
    folder:"M3 5h7l2 2h9v13H3zM3 10h18",
    settings:"M4 6h7m4 0h5M4 12h2m4 0h10M4 18h10m4 0h2M11 4h4v4h-4zM6 10h4v4H6zM14 16h4v4h-4z",
    refresh:"M20 11a8 8 0 1 0-2 7M20 4v7h-7",
    pause:"M5 5h14v14H5z",
    check:"m5 12 5 5L20 6",
    next:"M4 12h15m-6-6 6 6-6 6",
    stack:"m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  };
  function icon(name){
    const i=svg("svg",{class:"ico",viewBox:"0 0 24 24",fill:"none",stroke:"currentColor",
      "stroke-width":1.8,"stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":true});
    i.append(svg("path",{d:paths[name]})); return i;
  }
  function button(label, fn, cls="", glyph=""){
    const b=node("button",cls,glyph ? icon(glyph) : null,label);
    b.type="button"; b.addEventListener("click",fn); return b;
  }
  const pages = {
    overview:["治理總覽","查看目前範圍的執行狀態與待處理事項。"],
    activity:["事件與判斷","普通事件由 Decision Model 判斷；明確請求直接排入工作。"],
    tasks:["任務與執行","選擇任務檢視步驟、上下文預算及執行結果。"],
    time:["排程與監看","已承諾的工作不依賴新訊息觸發。"],
    shield:["治理與議會","申請裁決、角色授權與複查各自追蹤。"],
    tools:["工具與操作","已設定的能力仍須通過即時權限與範圍檢查。"],
    folder:["檔案工作區","匯出只允許經授權的操作員下載。"],
    settings:["運作控制","停止、排空或恢復工作。保護設定不接受模型修改。"],
  };
  const labels={
    direct:"直接請求",scheduled:"到期工作",petition:"私密請求",chat:"一般對話",watch:"事件監看",
    objective:"治理目標",assess:"審核申請",grant:"授予身分組",review:"到期複查",revoke:"撤回身分組",
    application:"管理申請",report:"檢舉",case_review:"試任複查",wake:"主動喚醒",reassess:"重新評估",
    resume:"恢復工作",vote_due:"議會截止",council:"議會",main:"主模型",decision:"判斷模型",
    queued:"已排隊",waiting:"等待中",running:"執行中",completed:"已完成",cancelled:"已取消",
    failed:"失敗",blocked:"受阻",retry_scheduled:"待重試",paused:"已暫停",cancel_requested:"取消中",
    verified:"已驗證",unknown:"待確認",confirmed_failed:"確認失敗",dispatching:"送出中",prepared:"準備中",
    fired:"已觸發",active:"生效中",pending:"待處理",covered:"已處理",trial:"試任中",retained:"留任",
    approved:"已核准",denied:"已拒絕",approve:"核准",deny:"拒絕",withdrawn:"已撤回",review_due:"待複查",
    needs_information:"待補件",submitted:"已提交",no_quorum:"未達門檻",expired:"已逾期",
    policy:"政策",autonomous:"自主治理",plan_only:"只作規劃",observe_only:"僅觀察",private:"私密",public:"公開",
    ok:"正常",live:"正式環境",simulation:"離線模擬",shadow:"影子模式",
    OBSERVE:"觀察",IGNORE:"略過",WAKE:"喚醒",UPDATE_TASK:"更新任務",REQUEST_COUNCIL:"請求議會",DEFER:"延後",
  };
  const label=v=>labels[v] || v || "—";
  function badge(v,caption){
    let cls="badge ";
    if(["ok","completed","verified","approved","trial","active","retained","fired","WAKE","covered"].includes(v)) cls+="good";
    else if(["running","queued","prepared","scheduled","OBSERVE","UPDATE_TASK"].includes(v)) cls+="info";
    else if(["unknown","waiting","pending","retry_scheduled","DEFER","cancel_requested","needs_information"].includes(v)) cls+="warn";
    else if(["failed","blocked","confirmed_failed","denied","stopped","conflict","no_quorum"].includes(v)) cls+="bad";
    return node("span",cls,caption||label(v));
  }
  let token="", directory=null, data=null, page="overview", generation=0, refreshing=false, action=null;
  const scope=()=>[$("guild").value,$("channel").value,$("agent").value,"-"].join(":");
  const number=n=>n==null?"—":new Intl.NumberFormat("zh-TW").format(n);
  const short=v=>node("span","mono",v?v.slice(0,8):"—");
  function stamp(t,mode="full"){
    if (!t) return "—";
    const fmt={timeZone:directory.timezone,hourCycle:"h23"};
    if(mode!=="clock") Object.assign(fmt,{month:"2-digit",day:"2-digit"});
    if(mode!=="date") Object.assign(fmt,{hour:"2-digit",minute:"2-digit"});
    if(mode==="clock") fmt.second="2-digit";
    return new Intl.DateTimeFormat("zh-TW",fmt).format(1000*t);
  }
  const say=message=>{ $("notice").hidden=!message; $("notice").textContent=message || ""; };
  async function api(path,body=null,download=false){
    const opts={headers:{Authorization:`Bearer ${token}`},cache:"no-store",redirect:"error"};
    if(body){
      opts.method="POST";
      opts.headers["Content-Type"]="application/json";
      opts.headers["X-DGA-Control"]="1";
      opts.body=JSON.stringify(body);
    }
    const r=await fetch(`/api/${path}`,opts);
    if(!r.ok) throw new Error(r.status===401?"存取憑證無效。":"操作未完成，請確認權限及目前狀態。");
    return download?r.blob():r.json();
  }
  function setPage(name){
    page=name;
    for (const btn of $("nav").children){
      btn.classList.toggle("current",btn.dataset.page===name);
      if(btn.dataset.page===name) btn.setAttribute("aria-current","page"); else btn.removeAttribute("aria-current");
    }
    $("title").textContent=pages[page][0];
    $("description").textContent=pages[page][1];
    window.scrollTo(0,0); render();
  }
  function panel(title,body,extra=null){
    return node("section","panel",node("div","heading",node("h2","",title),extra),body);
  }
  function table(headers,rows,empty="目前沒有資料"){
    if(!rows.length)return node("div","empty",empty);
    const head=node("tr","",...headers.map(h=>node("th","",h)));
    const body=node("tbody");
    for(const row of rows)body.append(node("tr","",...row.map(value=>node("td","",value??"—"))));
    return node("div","table-wrap",node("table","",node("thead","",head),body));
  }
  function kv(entries){
    return node("div","pad",node("dl","kv",...entries.flatMap(([k,v])=>[node("dt","",k),node("dd","",v)])));
  }
  const metric=(title,count,desc,glyph,color="")=>node("article","panel metric "+color,
    node("div","row",title,node("span","icon",icon(glyph))),node("strong","num",number(count)),node("small","",desc));
  function chart(){
    const bins=Array.from({length:12},(_,i)=>data.trend.find(b=>b.bucket===11-i)||{events:0,direct:0});
    const top=Math.max(4,Math.ceil(Math.max(...bins.map(b=>b.events))/4)*4);
    const graph=svg("svg",{class:"chart",viewBox:"0 0 484 170",preserveAspectRatio:"none",role:"img","aria-label":"近一小時事件數"});
    for(let j=0;j<5;j++){
      const y=10+j*38;
      graph.append(svg("line",{x1:30,y1:y,x2:483,y2:y,stroke:"#e4edeb","stroke-dasharray":"4 3"}));
      const text=svg("text",{x:20,y:y+4,fill:"#718782","font-size":11,"text-anchor":"end"});
      text.textContent=number(top-j*top/4); graph.append(text);
    }
    bins.forEach((b,i)=>{
      const group=svg("g",{}), title=svg("title",{});
      title.textContent=`${stamp(data.now-(12-i)*300,"clock")} · ${b.events} 事件 / ${b.direct} 直接請求`;
      group.append(title);
      for (const [n,color] of [[b.events,"#bedfd7"],[b.direct,"#148875"]]){
        const h=n/top*152;
        group.append(svg("rect",{x:39+i*37.5,y:162-h,width:21,height:h,rx:3,fill:color}));
      }
      graph.append(group);
    });
    const axis=node("div","axis",...[60,45,30,15,0].map(n=>node("span","",n?stamp(data.now-n*60,"clock").slice(0,5):"現在")));
    const legend=node("div","legend",node("span","",node("i"),"事件總數"),node("span","",node("i"),"直接請求"));
    return panel("近一小時活動",node("div","pad",graph,axis),legend);
  }
  const linkTo=name=>button("查看全部",()=>setPage(name),"text","next");
  function schedule(){
    const wakes=data.wakes.filter(w=>w.state==="scheduled").slice(0,3);
    const list=node("div","schedule");
    if(!wakes.length)list.append(node("div","empty","尚無待執行的排程"));
    for(const w of wakes){
      const [m,d]=stamp(w.due,"date").split("/");
      list.append(node("div","row",node("div","date",node("small","",Number(m)+" 月"),d),
        node("div","",node("strong","",label(w.kind)),node("div","subtle",stamp(w.due,"clock")+" · "+directory.timezone)),
        w.due<=data.now?badge("blocked","已到期"):short(w.id)));
    }
    return panel("即將喚醒",list,linkTo("time"));
  }
  function verify(level,verb,ref=null,key=scope()){
    const names={stop:"停止派送",resume:"恢復",drain:"排空工作",cancel:"取消",pause:"暫停"};
    const levels={global:"所有伺服器",guild:"目前伺服器",agent:"目前 Agent",task:"任務",wake:"喚醒排程",watch:"監看"};
    action={scope:key,level,action:verb,ref};
    $("confirm-title").textContent=`${levels[level]} · ${names[verb]}`;
    $("confirm-text").textContent=({stop:"立即停止新操作。已交給 Discord 的請求仍可能完成，系統會記錄結果。",
      resume:"恢復執行前會重新檢查權限。已取消的工作不會重新執行。",
      drain:"停止領取新工作，讓正在執行的工作完成。",pause:"任務將在下一個安全點暫停。",
      cancel:"此操作不會撤銷已經完成的變更。"})[verb];
    $("apply").className=["stop","cancel"].includes(verb)?"danger":"primary";
    $("apply").textContent="確認"+names[verb]; $("confirm").showModal();
  }
  const taskState=r=>r.cancel_requested&&r.state==="running"?"cancel_requested":r.held?"paused":r.state;
  function taskTable(compact=false){
    const rows=(compact?data.tasks.slice(0,6):data.tasks).map(r=>{
      const cells=[button(label(r.kind),()=>inspect(r),"text"),short(r.id),badge(taskState(r)),r.attempt,stamp(r.updated)];
      if(!compact) {
        const opts=node("div","inline",button("詳情",()=>inspect(r)));
        if(!["cancelled","completed","failed"].includes(r.state)&&!r.cancel_requested){
          const resume=r.state==="blocked"||r.held||r.state==="waiting";
          opts.append(button(resume?"恢復":"暫停",()=>verify("task",resume?"resume":"pause",r.id,r.scope)),
            button("取消",()=>verify("task","cancel",r.id,r.scope),"danger"));
        }
        cells.push(opts);
      }
      return cells;
    });
    const section=panel(compact?"最近任務":"任務清單",table(["任務類別","識別碼","狀態","執行次數","最後更新",...compact?[]:["控制"]],rows,"尚未收到任務"),compact?linkTo("tasks"):null);
    if(compact)section.classList.add("recent");
    return section;
  }
  async function inspect(r){
    try {
      const id=generation;
      const result=await api(`tasks/${encodeURIComponent(r.id)}?scope=${encodeURIComponent(r.scope)}`);
      if(id!==generation)return;
      const steps=result.steps.map(x=>[stamp(x.at,"clock"),x.phase,x.code,node("div","detail mono",
        Object.entries(x.metrics).map(([k,v])=>`${k}: ${Array.isArray(v)?v.join(", "):v??"—"}`).join(" · ")||"—")]);
      $("details").replaceChildren(
        kv([["識別碼",result.id],["狀態",badge(taskState(result))],["結果代碼",result.code||"—"],
            ["證據數",result.evidence_count],["計畫步驟",result.plan_steps||0],["執行期限",stamp(result.deadline)]]),
        panel("執行紀錄",table(["模型","狀態","Token","請求","變更","壓縮"],result.runs.map(x=>[x.model,badge(x.state),x.tokens,x.requests,x.mutations,x.compactions]))),
        panel("步驟與上下文",table(["時間","階段","結果","統計與來源"],steps)));
      $("inspect").showModal();
    } catch(err){say(err.message)}
  }
  function controlPanel(){
    const list=node("div","pad");
    for(const [level,target,name] of [["global","*","全域"],["guild",$("guild").value,"伺服器"],["agent",$("guild").value+":"+$("agent").value,$("agent").value]]){
      const ctl=data.controls.find(c=>c.target===target);
      const stopped=ctl?.stopped||ctl?.draining;
      list.append(node("div","control",node("div","inline",node("strong","",name),
        badge(ctl?.stopped?"stopped":ctl?.draining?"waiting":"ok",ctl?.stopped?"已急停":ctl?.draining?"排空中":"開放")),
        node("div","actions",stopped?button("恢復",()=>verify(level,"resume"),"primary"):button("排空",()=>verify(level,"drain")),
          !ctl?.stopped?button("急停",()=>verify(level,"stop"),"danger"):null)));
    }
    return panel("執行控制",list);
  }
  async function download(item){
    try{
      const blob=await api(`exports/${item.id}?scope=${encodeURIComponent(scope())}`,null,true);
      const a=node("a");a.href=URL.createObjectURL(blob);a.download=item.name;a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),2000);
    }catch(err){say(err.message)}
  }
  function render(){
    if(!data)return;
    const s=data.summary, p=$("panels"), c=data.config;
    p.replaceChildren();
    const headings=(name,cols,items)=>panel(name,table(cols,items));
    if(page==="overview"){
      p.append(node("div","metrics",
        metric("已接收事件",s.events,`待判斷 ${number(s.inbox)} 筆`,"activity"),
        metric("待處理任務",s.pending,`執行中 ${s.running} · 受阻 ${s.blocked}`,"tasks","blue"),
        metric("已驗證操作",s.verified,`待確認 ${s.uncertain} 筆`,"shield",s.uncertain?"rose":""),
        metric("任務 Token",s.tokens,`${number(s.runs)} 次執行 · 含估算`,"stack","amber")),
        node("div","split",chart(),schedule()),taskTable(true));
    } else if(page==="activity"){
      p.append(node("div","metrics",metric("本小時判斷",s.decisions,"批次評估","activity"),
        metric("平均延遲",s.latency,"毫秒 · 含推論","time","blue"),metric("降級次數",s.degraded,"近一小時","stack","amber"),
        metric("過期／捨棄",s.expired+s.shed,"普通事件累計","tasks","rose")),
        headings("判斷紀錄",["時間","判斷","事件數","延遲","驗證","後續工作","簡短理由"],data.decisions.map(r=>
          [stamp(r.created),badge(r.choice),r.count,r.latency_ms+" ms",r.code,short(r.successor),node("div","detail",r.reason||"—")])),
        headings("事件紀錄",["收到時間","來源","事件","路由","狀態"],data.events.map(r=>[stamp(r.received),r.source,r.kind,label(r.purpose),badge(r.state)])));
    } else if(page==="tasks"){
      p.append(taskTable(),headings("操作結果",["更新時間","操作","狀態","查核代碼","任務"],data.effects.map(r=>
        [stamp(r.updated),r.kind,badge(r.state),r.code,short(r.task)])));
    } else if(page==="time"){
      p.append(headings("喚醒排程",["預定時間","用途","狀態","實際觸發","識別碼","控制"],data.wakes.map(w=>
        [stamp(w.due),label(w.kind),badge(w.state,w.state==="scheduled"?"已排程":null),stamp(w.fired),short(w.id),
         w.state==="scheduled"&&["resume","wake","reassess"].includes(w.kind)?button("取消",()=>verify("wake","cancel",w.id,w.scope)):"—"])),
        headings("事件監看",["事件類別","到期時間","下次可觸發","控制"],data.watches.map(w=>
          [w.kind,stamp(w.expires),stamp(w.next_at),w.cancelled?"已取消":w.expires<=data.now?"已到期":button("取消",()=>verify("watch","cancel",w.id))])));
    } else if(page==="shield"){
      p.append(headings("案件與試任",["案件","類別","角色","階段","裁決","執行","預定複查"],data.cases.map(r=>
        [short(r.id),label(r.kind),r.role_option||"—",badge(r.phase),label(r.decision),badge(r.execution),stamp(r.review_at)])),
        headings("議會提案",["提案","類別","結果","收票","最低票數","截止"],data.proposals.map(r=>[short(r.id),label(r.kind),badge(r.state),r.ballots,r.quorum,stamp(r.deadline)])),
        headings("獨立投票",["提案","成員","選擇","模型"],data.votes.map(r=>[short(r.proposal),r.voter,label(r.choice),r.model])),
        headings("一般規則版本",["名稱","版本","狀態","預定複查"],data.policies.map(r=>[r.name,r.version,r.state,stamp(r.review_at)])));
    } else if(page==="tools"){
      const filter=node("input","filter");filter.placeholder="搜尋工具或分類";filter.setAttribute("aria-label","搜尋工具");
      const target=node("div");
      const run=()=>target.replaceChildren(table(["工具名稱","分類","影響","設定","逾時"],data.tools
        .filter(t=>(t.name+" "+t.group).includes(filter.value.toLowerCase()))
        .map(t=>[node("span","mono",t.name),t.group,t.impact,badge(t.configured?"ok":"disabled",t.configured?"已設定":"未啟用"),t.timeout+" s"])));
      filter.oninput=run; run();p.append(panel(`工具目錄 · ${data.tools.length}`,target,filter));
    } else if(page==="folder"){
      p.append(headings("已準備的下載",["檔案名稱","版本","期限","操作"],data.exports.map(r=>[r.name,r.version,stamp(r.expires),button("下載",()=>download(r))])),
        headings("工作文件",["名稱","格式","版本","位元組","期限"],data.files.map(r=>[r.name,r.format,r.version,number(r.size),stamp(r.expires)])),
        headings("記憶索引",["類別","數量"],data.notes.map(r=>[r.kind,r.count])));
    } else if(page==="settings"){
      p.append(node("div","split",controlPanel(),panel("目前設定",kv([["治理模式",label(c.mode)],["允許正式寫入",c.armed?"是":"否"],
        ["頻道範圍",label(c.audience)],["允許發言",c.publish?"是":"否"],["規則版本",c.policy_version],["並行上限",c.limits.workers],["時區",directory.timezone]]))),
        headings("模型狀態",["用途","指定模型","供應商回報","狀態","最近延遲"],data.models.map(x=>[label(x.role),x.configured,x.reported||"—",badge(x.status,x.status==="unknown"?"尚無資料":null),x.latency_ms==null?"—":x.latency_ms+" ms"])),
        headings("最近稽核",["時間","類別","代碼","關聯"],data.audit.map(r=>[stamp(r.at),r.kind,r.code,short(r.ref)])));
    }
  }
  async function refresh(force=false){
    if(!token||!directory||(!force&&refreshing))return;
    const id=++generation, active=scope();
    refreshing=true;
    try{
      const result=await api("snapshot?scope="+encodeURIComponent(active));
      if(id!==generation||active!==scope())return;
      data=result;
      $("updated").textContent="更新於 "+stamp(data.now,"clock");
      $("connection").textContent="控制中心已連線";
      $("conn-dot").classList.remove("off");
      const stopped=data.controls.some(c=>c.stopped);
      const drained=data.controls.some(c=>c.draining);
      const global=data.controls.find(c=>c.target==="*")?.stopped;
      $("emergency").replaceChildren(icon(global?"check":"pause"),global?"恢復全域":"全域急停");
      $("emergency").className=global?"primary":"danger";
      say(stopped?"目前範圍已急停。已送出的操作仍可能完成，請查看任務結果。":drained?"正在排空，不再領取新工作。":
          data.summary.uncertain?`有 ${data.summary.uncertain} 筆操作尚待確認。`:"");
      if(!document.querySelector(".filter:focus"))render();
    }catch(err){
      if(id!==generation)return;
      $("connection").textContent="連線中斷"; $("conn-dot").classList.add("off");
      say("無法更新，目前顯示上次取得的資料。");
    }finally{if(id===generation)refreshing=false}
  }
  function populate(el,values){
    el.replaceChildren(...values.map(v=>new Option(v.name,v.id)));
  }
  function guildChanged(){
    const guild=directory.guilds.find(g=>g.id===$("guild").value);
    populate($("channel"),guild.channels.map(c=>({id:c.id,name:"# "+c.name})));
    populate($("agent"),guild.agents.map(name=>({id:name,name})));
    selectionChanged();
  }
  function selectionChanged(){
    data=null;$("panels").replaceChildren();$("updated").textContent="載入中…";
    refresh(true);
  }
  for(const [name,[title]] of Object.entries(pages)){
    const b=button("",()=>setPage(name),"",name);
    const compact={overview:"總覽",activity:"事件",tasks:"任務",time:"排程",shield:"治理",tools:"工具",folder:"檔案",settings:"控制"};
    b.append(node("span","wide",title),node("span","narrow",compact[name]));
    b.setAttribute("aria-label",title);
    b.dataset.page=name;$("nav").append(b);
  }
  $("signin").onsubmit=async e=>{
    e.preventDefault();token=$("token").value;$("token").value="";
    try{
      directory=await api("index");$("login-error").textContent="";
      $("login").hidden=true;$("shell").hidden=false;$("mode").textContent=label(directory.deployment);
      populate($("guild"),directory.guilds);setPage("overview");guildChanged();
    }catch(err){token="";$("login-error").textContent="登入失敗，請確認憑證與服務狀態。"}
  };
  $("guild").onchange=guildChanged;
  $("channel").onchange=$("agent").onchange=selectionChanged;
  $("refresh").append(icon("refresh"));$("refresh").onclick=()=>refresh(true);
  $("logout").onclick=$("mobile-logout").onclick=()=>{token="";location.reload()};
  $("emergency").onclick=()=>verify("global",data?.controls.find(c=>c.target==="*")?.stopped?"resume":"stop");
  $("close").onclick=()=>$("inspect").close();
  $("back").onclick=()=>$("confirm").close();
  $("apply").onclick=async()=>{
    $("apply").disabled=true;
    try{await api("control",action);await refresh(true)}
    catch(err){say(err.message)}
    finally{$("apply").disabled=false;$("confirm").close()}
  };
  setInterval(()=>{if(!document.hidden&&!document.querySelector("dialog[open]"))refresh()},15000);
})();
