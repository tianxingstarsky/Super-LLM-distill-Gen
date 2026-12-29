/* Local view state survives Streamlit fragment ticks. Only explicit actions leave the frame. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const post = (type, extra) => parent.postMessage({isStreamlitMessage:true, type, ...extra},"*");
  const make = (tag, cls, value) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (value != null) n.textContent = String(value);
    return n;
  };
  const button = (text, action, cls) => {
    const b=make("button",cls,text); b.type="button"; b.onclick=action; return b;
  };
  const ui = {tab:0, follow:true, expanded:new Set(), full:new Map(), pending:null,
              reply:null, gradeId:null, deliveryId:null, remember:new Map(), thinking:new Map()};
  let spec, pendingArchive, lastSnapshot="", latestReceipt, gradeRow;
  const tr=(zh,en)=>spec.language==="en" ? en : zh;
  const localized=(value,map)=>spec.language==="en" ? map[value] || value : value;
  const names={"样本用户":"Sample user","主编":"Lead","任务目标":"Objective","回答者":"Author",
      "原作者":"Author","评审员":"Reviewer","工作流":"Workflow","工具":"Tool","指导员":"Director",
      "修订稿":"Revision",user:"You",lead:"Review lead",supervisor:"Supervisor"};
  const stageNames={sft:"SFT",multiturn:"Multi-turn",ingest:"Input",director:"Director",review:"Review",
      cpt:"CPT",cot:"CoT",trim:"Reasoning edits",package:"Package",preference:"Preference",jev:"JEV"};
  const reduce=()=>matchMedia("(prefers-reduced-motion: reduce)").matches;
  const activeReview=()=>spec.accepts && (spec.active || ["created","queued","ready"].includes(spec.status));
  const activities=()=>spec.activity||[];
  const operationName=r=>tr(r.label,r.label_en)||r.action;
  function send(action,params={}) {
    if(ui.pending)return;
    const serial=Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,"0")).join("");
    ui.pending={serial,action};
    post("streamlit:setComponentValue",{dataType:"json",value:{run:spec.run,serial,action,...params}});
    setTimeout(()=>{
      if(ui.pending?.serial===serial){
        ui.pending=null; formHint(tr("尚未确认，请检查对话后再操作。","No confirmation yet. Check the thread first."));
      }
    },20000);
  }
  function height(){
    let h=690;
    try{
      const room=window.parent.innerHeight;
      const top=window.frameElement.getBoundingClientRect().top;
      h=spec?.monitor?Math.max(480,room-Math.max(0,top)-10):
        Math.max(540,Math.min(980,room-Math.min(350,Math.max(80,top))-20));
    }catch{}
    document.documentElement.style.setProperty("--height",h+"px");
    post("streamlit:setFrameHeight",{height:h+1});
  }
  function animate(el,cls){
    el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls);
  }
  function layout(compact){
    if(ui.compact===compact)return;
    ui.compact=compact;
    document.documentElement.classList.toggle("compact",compact);
    // Share the actual seal and tray. A monitor never needs a second outcome.
    if(compact){
      $("reviewLink").prepend($("result"));
      $("deliveryLabel").append($("archive"));
      $("stageList").append($("steps"));
    }else{
      $("settle").insertBefore($("result"),$("verdict"));
      $("settle").append($("archive"));
      $("progress").after($("steps"));
      $("stageList").hidden=true;
    }
    ui.steps=null;
    ui.gradeId=ui.deliveryId=null;
  }
  function receipt(){
    const d=latestReceipt, entries=Object.entries(d?.counts || {}).filter(([,n])=>Number.isInteger(n) && n>0);
    const total=entries.reduce((n,e)=>n+e[1],0);
    const stored=d?.verified===true && total>0;
    $("archive").classList.toggle("committed",!!stored);
    $("stored").textContent=stored ? tr((d.partial?"部分入库":"已入库")+" · "+total+" 条",total+" saved"+(d.partial?" · partial":"")):
      d ? (d.verified ? tr("本次无入库","Nothing saved") : tr("清单未核实","Unverified package")) :
      spec.active ? tr("等待打包","Awaiting package"):tr("暂无入库凭据","No package receipt");
    $("formats").textContent=stored ? entries.map(([k,v])=>format(k)+" × "+v).join(" · "):
      tr("以交付清单为准","Verified packages only");
    return stored;
  }
  function format(key){return key==="multiturn"?tr("多轮","Multi-turn"):String(key||"").toUpperCase()}
  function settle(r,play,playArchive){
    gradeRow=r;
    $("scoreTitle").textContent=tr("评审结算","Review outcome");
    const ok=r?.review_decision==="accepted";
    const assessed=r && r.review_decision!=="not_assessed";
    const grade=assessed && r.grade || "";
    const score=assessed && Number.isFinite(r.score) ? String(r.score) : "";
    const rated=!!(grade||score);
    const seal=grade || score || (r ? (ok ? "✓":"…") : "—");
    $("result").dataset.tone=!r ? "neutral" : !ok ? "wait" : grade==="S" ? "gold" : grade==="B" ? "blue":"teal";
    $("result").hidden=ui.compact&&!rated;
    $("result").classList.toggle("numeric",!grade&&!!score);
    $("grade").textContent=seal;$("grade").style.fontSize=!ui.compact&&seal.length>2?"26px":"";
    $("verdict").disabled=!r;
    const outcome=!r? (spec.active?tr("等待评审","Awaiting review"):tr("暂无评级","No grade")):
      (!assessed ? tr("尚未评审","Not assessed") : r.review_status==="accepted_with_caveat" ? tr("有保留意见","With caveats") :
      ok?tr("已通过","Accepted"):r.review_decision==="rejected"?tr("未通过","Rejected"):tr("待核实","Unresolved"));
    $("verdict").textContent=r ? format(r.target)+" · "+outcome+" ↗" : outcome;
    const link=$("reviewLink");
    link.hidden=!spec.monitor||!r;
    $("reviewOutcome").textContent=outcome;
    link.title=[format(r?.target),score&&tr("评分 ","Score ")+score,tr("定位到评语","Go to review")].filter(Boolean).join(" · ");
    $("points").textContent=(score&&grade?tr("评分 ","Score ")+score+"  ·  ":"")+(r?tr("查看评语","Read review"):tr("仅显示真实记录","Recorded results only"));
    const committed=receipt();
    $("deliveryLabel").hidden=!spec.monitor;
    $("deliveryLabel").title=tr("任务合计 · ","Run total · ")+$("formats").textContent;
    $("replay").hidden=!(rated||committed);
    if(!rated)$("result").classList.remove("award");
    if(play && rated){
      animate($("result"),"award");
      const bubble=ui.remember.get(r.id)?.node;
      if(bubble)animate(bubble,"grading");
    }
    clearTimeout(pendingArchive);
    const archive=$("archive");
    if(!committed)archive.classList.remove("filing");
    if(ui.compact){
      if(playArchive && committed){
        archive.classList.toggle("afterGrade",play&&rated);
        animate(archive,"filing");
      }
      return;
    }
    if(playArchive && committed){
      archive.classList.remove("filing");
      const trigger=()=>{receipt();animate(archive,"filing")};
      if(play && r && !reduce()){
        archive.classList.remove("committed");
        $("stored").textContent=tr("核对入库清单","Package receipt");
        $("formats").textContent=tr("交付回放","Playback");
        pendingArchive=setTimeout(trigger,1150);
      }else trigger();
    }
  }
  function updateSettlement(){
    const r=spec.rows.filter(r=>r.kind==="verdict").at(-1);
    const key=[spec.run,r?.id,r?.grade,r?.review_decision,r?.review_status,r?.score].join("|");
    const receiptId=JSON.stringify([spec.run,spec.delivery]);
    const changed=ui.gradeId!==key, packed=ui.deliveryId!==receiptId;
    if(changed||packed||ui.live!==spec.active||ui.lang!==spec.language){
      latestReceipt=spec.delivery;
      settle(r,changed && (ui.compact||!!ui.gradeId) && !spec.newer,
        packed && (ui.compact||!!ui.deliveryId) && !spec.newer);
      ui.gradeId=key;ui.deliveryId=receiptId;ui.live=spec.active;ui.lang=spec.language;
    }
  }
  const feed=$("feed");
  function follow(value){
    ui.follow=value;
    $("follow").setAttribute("aria-pressed",String(value));
    $("follow").textContent=value?tr("跟随最新","Following"):tr("回到最新","Latest");
  }
  let lastTop=0;
  function bottom(){
    feed.scrollTop=feed.scrollHeight;
    lastTop=feed.scrollTop;
  }
  const streams=new Map();
  const buffering=r=>r.status==="active"&&r.structured_buffering===true&&
    !r.text_chars&&!r.reasoning_chars&&!r.reasoning&&!r.text;
  function readLive(next,operations){
    const batches=next.deltas||{};
    for(const id of streams.keys())if(!batches[id])streams.delete(id);
    for(const r of next.rows){
      const id=r.stream_id,b=batches[id];
      if(!b || r.status!=="active")continue;
      if(b.offset===0)streams.set(id,{offset:0,text:"",reasoning:""});
      const s=streams.get(id);
      if(!s)continue; // Reconnected mid-request, use the server preview.
      if(s.offset===b.offset){
        for(const event of b.events)s[event.channel]+=event.text;
        s.offset=b.next_offset;
      }else if(s.offset!==b.next_offset)continue;
      if(s.reasoning&&!b.truncated&&s.reasoning.length>=r.reasoning.length)r.reasoning=s.reasoning;
      if(s.text&&!b.truncated&&s.text.length>=r.text.length)r.text=s.text;
    }
    const running=next.rows.filter(r=>r.status==="active"&&r.stream_id);
    const current=running.at(-1),status=$("generating");
    const operation=operations.at(-1);
    status.hidden=!current&&!operation;
    if(current){
      const phase=buffering(current)?tr("等待结构化结果","Waiting for structured output"):
        current.text_chars?tr("正在输出","Writing"):current.reasoning?tr("正在思考","Thinking"):tr("等待响应","Waiting");
      const count=Math.max(current.reasoning_chars||0,Array.from(current.reasoning||"").length)+(current.text_chars||0);
      status.textContent=who(current)+" · "+phase+(count?" "+count.toLocaleString()+tr(" 字符"," chars"):"");
      if(running.length>1)status.textContent+=" · "+running.length+tr(" 路"," live");
    }else if(operation)status.textContent=[operation.actor,operationName(operation)].filter(Boolean).join(" · ");
  }
  function tab(n){
    stopPlayback();
    ui.tab=n;
    [...$("tabs").children].forEach((b,i)=>b.setAttribute("aria-selected",String(i===n)));
    updatePages();
    draw(true);
  }
  function updatePages(){
    $("pages").hidden=(!spec.older&&!spec.newer)||ui.tab>=4;
  }
  function goto(id){
    follow(false); tab(0);
    const target=ui.remember.get(id)?.node;
    if(!target)return;
    feed.scrollTo({top:target.offsetTop-feed.offsetTop-10,behavior:reduce()?"instant":"smooth"});
    if(!reduce()&&target.animate)target.animate([{background:"#d8eeff"},{background:"transparent"}],{duration:1100});
  }
  function who(r){
    if(r.stage==="ingest"&&r.stream_id)return tr("输入解析","Input");
    if(r.kind==="note"){
      const speaker=tr(({user:"我",lead:"主审回复",supervisor:"监督员"})[r.speaker],names[r.speaker]);
      return r.actor ? [r.parent_actor,r.actor,speaker].filter(Boolean).join(" · ") : speaker;
    }
    return localized(r.speaker,names)||format(r.stage);
  }
  function icon(r){
    const role=r.kind==="note"?(r.speaker==="lead"?"lead":"chat"):r.kind==="user"?"user":
      ["tool","tool_call"].includes(r.kind)?"tool":r.kind==="lesson"?"lead":
      r.kind==="verdict"||r.stage==="review"?"review":r.kind==="assistant"||r.kind==="repair"?"writer":"lead";
    const node=make("div","icon "+role);
    node.innerHTML='<svg aria-hidden="true"><use href="#role-'+role+'"/></svg>';
    return node;
  }
  function noteStatus(r){
    if(r.status==="answered")return tr("已回复","Answered");
    if(r.status==="assigned")return tr("已送审","Sent to reviewer");
    if(r.status==="pending")return activeReview()?tr("等待下一次适用评审","Awaiting review"):tr("已留档 · 未送审","Saved only");
    return "";
  }
  function reply(r){
    ui.reply=r;
    $("reply").hidden=!r;
    if(r){
      $("reply").querySelector("span").textContent=(r.kind==="note"?tr("回复 ","Reply to "):tr("指定样本 ","For candidate "))+
        (r.kind==="note"?who(r):r.unit_id.slice(0,10))+" · "+(r.text||"").slice(0,85);
      $("reply").querySelector("button").title=tr("取消回复","Clear reply");
      $("editor").querySelector("textarea").focus();
    }
  }
  // The model can submit its entire decision through a tool, without emitting a
  // separate assistant message. Keep each recorded channel identifiable.
  let playback=null;
  function stopPlayback(){
    if(!playback)return;
    const {frame,controls,block,text,source}=playback;
    cancelAnimationFrame(frame);controls.remove();block.classList.remove("playing");
    text.textContent=source;playback=null;
  }
  function playReasoning(row){
    stopPlayback();follow(false);
    const article=ui.remember.get(row.id)?.node;
    if(!article)return;
    if(row.incomplete_reasoning&&!ui.full.has(row.id)){
      if(ui.pending)return;
      ui.replayId=row.id;send("detail",{id:row.id});return;
    }
    const block=article.querySelector(".thinking"),text=block.querySelector(".thought");
    ui.thinking.set(row.id,true);block.open=true;block.classList.add("playing");
    const source=row.reasoning, controls=make("div","controls");
    const pause=button(tr("暂停","Pause"),()=>{
      p.paused=!p.paused;
      pause.textContent=p.paused?tr("继续","Resume"):tr("暂停","Pause");
      if(!p.paused){p.last=performance.now();p.frame=requestAnimationFrame(tick)}
    });
    const speed=button("1×",()=>{p.speed=p.speed===4?1:p.speed*2;speed.textContent=p.speed+"×"});
    const skip=button(tr("显示全文","Show all"),stopPlayback);
    const progress=make("progress");progress.max=source.length;progress.value=0;
    controls.append(make("span","",tr("按文本回放","Text playback")),progress,pause,speed,skip);
    block.insertBefore(controls,text);text.textContent="";
    const p=playback={frame:null,controls,block,text,source,speed:1,paused:false,last:performance.now(),count:0};
    const tick=now=>{
      if(playback!==p||p.paused)return;
      if(!block.open||!block.isConnected){stopPlayback();return}
      p.count+=Math.min(100,now-p.last)*.17*p.speed;p.last=now;
      let pos=Math.min(source.length,Math.floor(p.count));
      if(/[\ud800-\udbff]/.test(source[pos-1]))pos--;
      if(pos>progress.value){
        const tail=text.scrollHeight-text.clientHeight-text.scrollTop<32;
        if(!text.firstChild)text.append(document.createTextNode(""));
        text.firstChild.appendData(source.slice(progress.value,pos));progress.value=pos;
        if(tail)text.scrollTop=text.scrollHeight;
      }
      if(pos>=source.length){stopPlayback();return}
      p.frame=requestAnimationFrame(tick);
    };
    feed.scrollTop=article.offsetTop-feed.offsetTop-8;
    p.frame=requestAnimationFrame(tick);
  }
  function showThinking(m,r){
    if(!r.reasoning)return;
    const live=r.status==="active";
    const block=make("details","thinking");
    const headline=make("summary");
    const amount=Math.max(r.reasoning_chars||0,Array.from(r.reasoning).length);
    const ongoing=live&&!r.text_chars;
    headline.append(make("span","",ongoing?tr("正在思考","Thinking"):tr("模型思考","Reasoning")),
      make("small","",amount.toLocaleString()+tr(" 字符"," characters")+
        (!live&&r.incomplete_reasoning?tr(" · 节选"," · preview"):"")));
    const text=make("div","thought",r.reasoning);
    block.append(headline,text);m.append(block);
    block.open=ui.thinking.get(r.id)??live;
    headline.onclick=()=>{
      ui.thinking.set(r.id,!block.open);
      if(!block.open){
        follow(false);
        if(r.incomplete_reasoning&&!live&&!ui.full.has(r.id))send("detail",{id:r.id});
      }
    };
  }
  function unitTag(id){
    const tag=make("span","unit","#"+id.slice(0,10));
    tag.title=id;
    return tag;
  }
  function operation(r){
    const article=make("article");
    article.dataset.kind="activity";
    article.dataset.status=r.status;
    const status={running:["进行中","Running"],completed:["已完成","Completed"],
      failed:["失败","Failed"],interrupted:["已中断","Interrupted"]};
    const actor=[r.parent_actor,r.actor].filter(Boolean).join(" → ");
    const name=make("strong","",actor||tr("智能体","Agent"));
    name.title=actor;
    article.append(name,make("span","operation",operationName(r)),
      make("span","outcome",tr(...(status[r.status]||["未知","Unknown"]))));
    if(r.unit_id)article.append(unitTag(r.unit_id));
    const stamp=make("time","",new Date(r.at).toLocaleTimeString("en-GB",{hour12:false}));
    stamp.title=tr("开始于 ","Started ")+new Date(r.started_at||r.at).toLocaleString();
    article.append(stamp);
    return article;
  }
  function message(r){
    if(r.kind==="activity")return operation(r);
    const article=make("article",["tool_call","tool"].includes(r.kind)?"tools":"");
    article.dataset.kind=r.kind;
    const m=make("div","message"),head=make("div","by");
    article.append(icon(r),m);m.append(head);
    head.append(make("strong","",who(r)));
    const stage=spec.stages.find(x=>x.id===r.stage);
    const label=tr(stage?.name||({review:"评审",director:"指导员",multiturn:"多轮",sft:"SFT"})[r.stage],stageNames[r.stage])||r.stage;
    if(label && label!==who(r))head.append(make("span","",label));
    if(r.kind==="note"){
      if(r.unit_id)head.append(unitTag(r.unit_id));
      head.append(make("span","",noteStatus(r)));
      head.append(button(tr("回复","Reply"),()=>reply(r)));
      const origin=spec.notes.find(x=>x.id===r.reply_to);
      if(origin)m.append(make("div","quote",who({...origin,kind:"note"})+" · "+origin.text.slice(0,180)));
    }else if(r.kind==="verdict"&&!spec.monitor&&r.review_decision!=="not_assessed"){
      head.append(button(tr("重播评级","Replay grade"),()=>settle(r,true,false)));
    }
    // A live request's transport label is not a candidate, even if it looks like a hash.
    const savedAnswer=!r.stream_id && r.kind==="assistant" && ["sft","multiturn"].includes(r.stage)
      && /^[a-f0-9]{64}$/.test(r.unit_id);
    const target=r.candidate_unit_id||(savedAnswer?r.unit_id:"");
    if(activeReview()&&target){
      head.append(unitTag(target));
      head.append(button(tr("针对这条","Advise on this"),()=>reply({...r,unit_id:target})));
    }
    if(buffering(r))head.append(make("span","live",tr("● 等待结构化结果 · 服务端整段返回",
      "● Waiting for the server to return the full structured response")));
    else if(r.status==="active")head.append(make("span","live",r.text_chars||r.reasoning_chars||r.reasoning?
      tr("● 正在输出","● Live"):tr("● 等待响应","● Waiting")));
    else if(r.reasoning)head.append(button(tr("流式回放","Play reasoning"),()=>playReasoning(r),"play"));
    const time=new Date(r.at);
    if(!Number.isNaN(time.valueOf())){
      const stamp=make("time","",time.toLocaleTimeString("en-GB",{hour12:false}));
      stamp.title=time.toLocaleString()+(r.unit_id?" · "+r.unit_id:"");head.append(stamp);
    }
    showThinking(m,r);
    if(r.image_previews){
      for(const src of r.image_previews){
        if(typeof src!=="string"||!src.startsWith("data:image/jpeg;base64,")){
          m.append(make("small","",tr("配图不可用","Image unavailable")));
          continue;
        }
        const image=make("img","question-image");
        image.src=src;image.alt=tr("提问配图","Question image");
        m.append(image);
      }
    }else if(r.images?.length){
      m.append(button(tr("查看配图","View images"),()=>{
        follow(false);send("detail",{id:r.id});
      },"more"));
    }
    if(r.content && !(r.text||"").includes(r.content))m.append(make("div","body",r.content));
    if(r.tool&&r.kind!=="tool"){
      const tool=make("div","action");
      tool.append(make("code","",r.tool), make("span","",r.content?tr("工具调用","Tool call"):
        tr("模型通过工具提交","Submitted through tool")));
      m.append(tool);
    }
    let value=r.text||r.reason||"";
    if(r.tool && (value===r.tool||value.startsWith(r.tool+" · ")))value=value.slice(r.tool.length).replace(/^ · /,"");
    if(r.status==="active" && !r.text_chars && r.reasoning)value="";
    const body=make("div","body",value);
    body.hidden=!value;
    m.append(body);
    if((value.length>440||value.split("\n").length>9)&&r.status!=="active"&&r.kind!=="verdict"){
      const toggle=button("",()=>{
        follow(false);
        if(ui.expanded.has(r.id))ui.expanded.delete(r.id);else ui.expanded.add(r.id);
        reflect();
      },"more");
      function reflect(){
        const open=ui.expanded.has(r.id);
        body.classList.toggle("faded",!open);
        toggle.textContent=open?tr("收起","Collapse"):tr("展开全文","Expand");
      }
      reflect();m.append(toggle);
    }
    if(r.kind==="verdict"&&r.grade&&r.review_decision!=="not_assessed"){
      head.insertBefore(make("b","mark",format(r.target)+" · "+r.grade),head.lastChild);
    }
    const labels={correctness:"正确性",reasoning:"推理",grounding:"事实依据",instruction:"指令遵循",safety:"安全性"};
    const metrics=make("div","metrics");
    for(const [k,v] of Object.entries(r.scores||{})){
      const item=make("div");
      item.append(make("span","",tr(labels[k]||k,k)),make("b","",v));
      if(Object.hasOwn(labels,k)&&Number.isInteger(v)&&v>=1&&v<=5){
        const meter=make("div","meter"), amount=make("div");
        amount.style.width=(20*v)+"%";
        amount.style.animationDelay=metrics.childElementCount*95+"ms";
        amount.style.background=v<4?"#c27c28":"#357ad9";
        meter.append(amount);item.append(meter);
        item.title=v+" / 5";
      }
      metrics.append(item);
    }
    if(metrics.childElementCount)m.append(metrics);
    if(r.detail){
      const details=make("details");
      details.append(make("summary","",r.tool?tr("工具参数与记录","Tool details"):tr("查看详情","Details")),make("pre","",r.detail));
      details.addEventListener("toggle",()=>{if(details.open)follow(false)});
      m.append(details);
    }
    if(r.truncated&&!ui.full.has(r.id)&&r.status!=="active")m.append(button(tr("读取完整记录","Load full entry"),()=>{
      follow(false);ui.expanded.add(r.id);ui.thinking.set(r.id,true);send("detail",{id:r.id});
    },"more"));
    if(r.truncated&&ui.full.has(r.id))m.append(make("small","",tr("记录过长，当前展示节选。","Long record. Showing an excerpt.")));
    return article;
  }
  function draw(force=false){
    const notes=spec.notes.map(x=>({...x,kind:"note"}));
    // A command and its note can share a submission ID. They have independent lifetimes.
    const actions=activities().map(x=>({...x,kind:"activity",id:"activity:"+x.id}));
    const rows=[...spec.rows,...(spec.newer&&ui.tab<4?[]:[...notes,...actions])]
      .map(x=>ui.full.get(x.id)||x)
      .sort((a,b)=>Date.parse(a.at)-Date.parse(b.at))
      .filter(r=>!ui.tab || (ui.tab===1&&["user","assistant","repair"].includes(r.kind))
        || (ui.tab===2&&["tool","tool_call"].includes(r.kind))
        || (ui.tab===3&&(["review","verdict","lesson","repair"].includes(r.kind)||r.stage==="review"))
        || (ui.tab===4&&r.kind==="note")
        || (ui.tab===5&&(r.kind==="activity"||r.kind==="note"&&r.speaker!=="user")));
    const stamp=JSON.stringify([ui.tab,spec.language,spec.active,ui.compact,rows]);
    if(!force&&stamp===lastSnapshot)return;
    lastSnapshot=stamp;
    const old=ui.remember;
    const keep=[...old.values()].find(v=>v.node.getBoundingClientRect().bottom>feed.getBoundingClientRect().top);
    const top=keep?.node.getBoundingClientRect().top;
    const list=$("items");
    const shown=new Map();
    let cur=list.firstElementChild;
    for(const row of rows){
      const key=JSON.stringify([row,spec.language,spec.active,ui.compact]);
      const existing=old.get(row.id);
      let node=existing?.key===key?existing.node:null;
      if(!node){
        node=message(row);
        const previous=existing?.node.querySelector(".thought");
        const next=node.querySelector(".thought");
        if(next && previous && row.status==="active" && next.textContent.startsWith(previous.textContent)){
          // Keep the original text node, so arriving tokens don't clear selections.
          previous.firstChild.appendData(next.textContent.slice(previous.textContent.length));
          next.replaceWith(previous);
        }
      }
      // A streaming row can precede many tools and notes. Keep those siblings in place.
      if(spec.monitor&&cur===existing?.node&&node!==cur)cur.replaceWith(node);
      else if(node!==cur)list.insertBefore(node,cur);
      cur=node.nextElementSibling;
      shown.set(row.id,{node,key});
    }
    for(const [id,v] of old)if(v.node!==shown.get(id)?.node)v.node.remove();
    ui.remember=shown;
    $("empty").hidden=!!rows.length;
    $("empty").textContent=ui.tab===4?tr("在下方留下第一条核查建议。","Leave a review note below."):
      ui.tab?tr("这一页还没有这类消息。","No matching messages on this page."):
      spec.active?tr("任务正在运行，等待第一条记录。","Running. Waiting for the first event."):tr("任务没有可回放的对话记录。","No conversation was recorded.");
    if(ui.follow)bottom();
    else if(keep?.node.isConnected){
      feed.scrollTop+=keep.node.getBoundingClientRect().top-top;
      lastTop=feed.scrollTop;
    }
  }
  function formHint(error=""){
    const box=$("editor").querySelector("textarea");
    $("submit").disabled=!!ui.pending||!box.value.trim();
    $("hint").classList.toggle("error",!!error);
    $("hint").textContent=error||(activeReview()?tr("主审将在下一次适用的评审中看到建议。不会追加模型调用。","Notes go to the next matching review. No extra model call."):
      tr("仅留在任务讨论中，不会重跑或更改已交付样本。","Discussion only. No restart or change to delivered samples."));
  }
  function render(next){
    if(!next||!Array.isArray(next.rows))return;
    spec=next;
    layout(!!spec.monitor);
    const running=activities().filter(row=>row.status==="running");
    readLive(next,running);
    const zh=spec.language!=="en";
    const box=$("editor").querySelector("textarea");
    if(ui.language!==spec.language){
      ui.language=spec.language;document.documentElement.lang=zh?"zh-CN":"en";
      $("tabs").replaceChildren(...(zh?["全部","问答","工具","评审","讨论","智能体操作"]:["All","Q&A","Tools","Review","Notes","Agent actions"])
        .map((s,i)=>{const b=button(s,()=>tab(i));b.setAttribute("aria-selected",String(ui.tab===i));return b}));
      $("older").textContent=tr("更早的记录","Earlier");$("newer").textContent=tr("较新的记录","Newer");
      $("submit").querySelector("span").textContent=tr("发送","Send");
      $("replay").querySelector("span").textContent=tr("重播结算","Replay outcome");
      $("replay").title=tr("仅回放本页评级与任务入库结果","Replay this page’s grade and the run’s package receipt");
      $("feed").ariaLabel=tr("工作对话","Activity chat");
      $("progress").textContent=tr("工作流进度","Progress");
      follow(ui.follow);height();
    }
    if(ui.pending&&ui.pending.serial===spec.ack?.serial){
      const {action}=ui.pending;ui.pending=null;
      if(spec.ack.ok){
        if(action==="note"){box.value="";box.style.height="";reply(null);follow(true);tab(4)}
        if(action==="detail" && spec.full){
          if(ui.full.size>=10)ui.full.delete(ui.full.keys().next().value);
          ui.full.set(spec.full.id,spec.full);
          if(ui.replayId===spec.full.id)requestAnimationFrame(()=>playReasoning(spec.full));
          ui.replayId=null;
        }
        if(action==="older"||action==="newer"){follow(false);feed.scrollTop=0}
        if(action==="latest")follow(true);
        ui.error="";
      }else ui.error=tr("操作未完成，请检查记录或留言后重试。","Action failed. Check the entry and try again.");
    }
    formHint(ui.error);
    $("name").textContent=spec.name;
    $("name").title=spec.run;
    const production=$("production"),totals=spec.production;
    production.hidden=!totals;
    if(totals){
      const {eligible,target,round,attempted,recovering,recent}=totals;
      const parts=[tr("合格 ","Eligible ")+eligible.toLocaleString()+" / "+target.toLocaleString()];
      if(recovering)parts.push(tr("返修第 "+recovering+" 批","Repairing batch "+recovering));
      else if(round)parts.push(tr("第 "+round+" 批","Batch "+round));
      if(attempted!=null)parts.push(tr("已尝试 "+attempted,attempted+" attempted"));
      if(recent)parts.push(tr("近 "+recent.rounds+" 批合格 "+recent.eligible+" 条",
        recent.eligible+" eligible in last "+recent.rounds+" batches"));
      production.textContent=parts.join(" · ");
      production.title=tr("本任务已提交批次的合格产出 / 期望数量，独立恢复任务另计。",
        "Eligible output against the run target. Separate recovery jobs are excluded.");
    }
    $("stats").textContent=spec.calls+" "+tr("次调用",spec.calls===1?"call":"calls");
    const working=running.length, actions=$("tabs").children[5];
    const watchers=spec.watchers||[];
    actions.classList.toggle("watched",!!watchers.length);
    actions.textContent=watchers.length?tr("子智能体值守","Subagent watching")+" · "+watchers.join(", "):
      tr("智能体操作","Agent actions")+(working?" · "+working:"");
    actions.title=actions.textContent;
    actions.hidden=!activities().length&&!spec.notes.some(n=>n.speaker==="supervisor")&&ui.tab!==5;
    $("state").classList.toggle("live",spec.active||working>0);
    $("state").querySelector("span").textContent=spec.active?tr("直播中","Live"):
      working?tr("智能体操作中","Agent working"):tr("任务记录","Recorded");
    box.placeholder=activeReview()?tr("请主审核查…","Ask the reviewer to check…"):tr("添加讨论或返修建议…","Leave a note or revision suggestion…");
    box.ariaLabel=box.placeholder;
    $("older").hidden=!spec.older;$("newer").hidden=!spec.newer;
    updatePages();
    const steps=JSON.stringify([spec.stages,spec.language]);
    if(steps!==ui.steps){
      ui.steps=steps;
      if(spec.monitor){
        const stageList=$("stageList");
        stageList.hidden=!spec.stages.length;
        // The timeline only contains stages that have started. It cannot give a plan total.
        const done=spec.stages.filter(s=>s.status==="completed").length;
        stageList.querySelector("summary").textContent=tr("已完成 "+done+" 个节点",done+" stages completed");
      }
      $("steps").replaceChildren(...spec.stages.map(s=>{
        const row=make("div","step "+s.status);
        row.append(make("i"),make("span","",tr(s.name,stageNames[s.id]||s.name)));
        if(s.total)row.append(make("small","",(s.done||0)+" / "+s.total));
        return row;
      }));
    }
    const first=ui.gradeId===null;
    draw();updateSettlement();
    if(first && !spec.monitor && !spec.active && gradeRow && !working &&
       !activities().some(row=>Date.parse(row.at)>=Date.parse(gradeRow.at)))goto(gradeRow.id);
  }
  $("older").onclick=()=>send("older");$("newer").onclick=()=>send("newer");
  $("verdict").onclick=()=>{if(gradeRow)goto(gradeRow.id)};
  $("reviewLink").onclick=$("verdict").onclick;
  document.addEventListener("click",e=>{
    if(!e.target.closest("#stageList"))$("stageList").open=false;
  });
  $("replay").onclick=()=>{
    if(gradeRow&&!spec.monitor)goto(gradeRow.id);
    settle(gradeRow,!!gradeRow,true);
  };
  $("follow").onclick=()=>{
    stopPlayback();
    if(spec.newer){send("latest");return}
    if(ui.follow){follow(false);return}
    follow(true);bottom();
  };
  // A taller image, a new token or a resized frame can change the remaining
  // distance without the reader having scrolled up.
  function pauseForHistory(){if(feed.scrollTop>0 && ui.follow)follow(false)}
  feed.addEventListener("wheel",e=>{if(e.deltaY<0)pauseForHistory()},{passive:true});
  feed.addEventListener("keydown",e=>{if(["PageUp","Home","ArrowUp"].includes(e.key))pauseForHistory()});
  feed.addEventListener("scroll",()=>{
    const top=feed.scrollTop, gap=feed.scrollHeight-feed.clientHeight-top;
    if(ui.follow && top<lastTop && gap>2)follow(false);
    else if(!ui.follow && top>lastTop && gap<3 && !spec?.newer)follow(true);
    lastTop=top;
  });
  if(window.ResizeObserver){
    const observer=new ResizeObserver(()=>{if(ui.follow)bottom()});
    observer.observe(feed);
    observer.observe($("items"));
  }
  const form=document.querySelector("form"),box=form.querySelector("textarea");
  $("reply").querySelector("button").onclick=()=>reply(null);
  box.oninput=()=>{box.style.height="auto";box.style.height=Math.min(box.scrollHeight,110)+"px";ui.error="";formHint()};
  box.onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();form.requestSubmit()}};
  form.onsubmit=e=>{
    e.preventDefault();
    if(!box.value.trim()||ui.pending)return;
    send("note",{text:box.value.trim(),reply_to:ui.reply?.kind==="note"?ui.reply.id:"",unit_id:ui.reply?.unit_id||""});
    formHint();
  };
  window.addEventListener("message",e=>{if(e.source===parent&&e.data?.type==="streamlit:render")render(e.data.args?.spec)});
  window.addEventListener("resize",height);
  if(window.frameElement){
    parent.addEventListener("resize",height);
    window.addEventListener("pagehide",()=>parent.removeEventListener("resize",height),{once:true});
  }
  post("streamlit:componentReady",{apiVersion:1});
})();
