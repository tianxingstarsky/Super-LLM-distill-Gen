/* Window controls affect the reader only. The application owns all run and request identifiers. */
(() => {
  "use strict";
  const $=id=>document.getElementById(id);
  const node=(tag,cls,text)=>{
    const el=document.createElement(tag);
    if(cls)el.className=cls;
    if(text!=null)el.textContent=text;
    return el;
  };
  const post=(type,payload={})=>parent.postMessage({isStreamlitMessage:true,type,...payload},"*");
  let spec, language, controlsKey, lastHeight, searchTimer, pausedAt;
  const t=(zh,en)=>language==="en"?en:zh;
  function send(action,value=null){
    const serial=crypto.getRandomValues(new Uint32Array(1))[0];
    post("streamlit:setComponentValue",{dataType:"json",value:{scope:spec.scope,watch:spec.watch,group:spec.group,action,value,serial}});
    return serial;
  }
  function icon(name){
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    svg.setAttribute("aria-hidden","true");
    const use=document.createElementNS(svg.namespaceURI,"use");
    use.setAttribute("href","#svg-"+name);svg.append(use);return svg;
  }
  function control(el,label,glyph,fn,caption){
    el.title=label;el.setAttribute("aria-label",label);el.onclick=fn;
    el.replaceChildren();
    if(glyph)el.append(icon(glyph));
    if(caption)el.append(document.createTextNode(caption));
    return el;
  }
  const expanded=()=>document.documentElement.classList.contains("expanded");
  function resize(){
    if(document.fullscreenElement||expanded())return;
    let height=720;
    try{
      const top=Math.max(0,window.frameElement.getBoundingClientRect().top);
      height=Math.max(480,Math.floor(parent.innerHeight-Math.min(top,200)-9));
    }catch{}
    if(height===lastHeight)return;
    lastHeight=height;
    document.documentElement.style.setProperty("--height",height+"px");
    post("streamlit:setFrameHeight",{height:height+1});
  }
  const statusLabels={
    running:["执行中","Running"],active:["输出中","Streaming"],queued:["排队中","Queued"],
    cancelled:["已停止","Stopped"],interrupted:["已中断","Interrupted"],completed:["已完成","Done"],
    needs_attention:["待处理","Attention"],failed:["失败","Failed"],unavailable:["状态未知","Unknown"]
  };
  const attentionLabels={partial:"Partially complete",input:"Quarantined input",manual:"Manual review",
    review:"Invalid review format",quality:"Quality check"};
  const stages={sft:["SFT","SFT"],review:["评审","Review"],director:["指导员","Director"],
    multiturn:["多轮","Multi-turn"],cpt:["CPT","CPT"],cot:["CoT","CoT"],ingest:["输入解析","Input"],
    jev:["评分","Scoring"],package:["打包","Package"],trim:["修剪","Editing"],preference:["偏好","Preference"]};
  function stage(key){return stages[key]?t(...stages[key]):String(key||"").toUpperCase()}
  function role(r){
    if(r.stage==="ingest")return r.role==="vision"?t("图片识别","Vision"):t("输入解析","Input");
    if(r.role==="question")return t("样本用户","User");
    if(r.role==="judge"||r.role==="jev")return t("评审员","Reviewer");
    if(r.stage==="review")return t("主编","Lead");
    return r.stage==="director"?t("指导员","Director"):t("回答者","Author");
  }
  function progressStrip(run){
    const {eligible,target,round,attempted,recovering,recent}=run.production;
    const strip=node("div","production");
    const label=t("合格 ","Eligible ")+eligible.toLocaleString()+" / "+target.toLocaleString();
    const percent=(eligible/target).toLocaleString(undefined,{style:"percent",maximumFractionDigits:2});
    const track=node("progress");
    track.max=target;track.value=eligible;
    track.setAttribute("aria-label",t("本任务合格产出占期望数量的比例","Eligible output against the run target"));
    strip.append(node("strong","",label),track,node("b","",percent));
    if(recovering)strip.append(node("b","batch",t("返修第 "+recovering+" 批","Repairing batch "+recovering)));
    else if(round)strip.append(node("span","batch",t("第 "+round+" 批","Batch "+round)));
    if(attempted!=null)strip.append(node("span","attempted",t("已尝试 "+attempted,attempted+" attempted")));
    if(recent)strip.append(node("span","recent",t("近 "+recent.rounds+" 批合格 "+recent.eligible+" 条",
      recent.eligible+" eligible in last "+recent.rounds+" batches")));
    strip.title=Array.from(strip.children,x=>x.textContent).filter(Boolean).join(" · ")+
      t("\n仅统计本任务已提交批次，独立恢复任务另计。最终入库以交付清单为准。",
        "\nCommitted batches in this run only. Separate recovery jobs are excluded. See the final manifest for saved records.");
    return strip;
  }
  function updateActivity(el,r){
    const activity=el.querySelector(".request-activity");
    if(!activity)return;
    const count=(r.reasoning_chars||0)+(r.text_chars||0);
    const phase=r.text_chars?t("输出中","Writing"):r.reasoning_chars?t("思考中","Thinking"):
      r.structured_buffering?t("等待结构化结果","Buffering"):t("等待响应","Waiting");
    const label=stage(r.stage)+" · "+phase+(count?" "+count.toLocaleString()+t(" 字符"," chars"):"");
    if(activity.textContent!==label)activity.textContent=label;
  }
  function clock(at,withDate){
    const d=new Date(at);
    if(!Number.isFinite(d.valueOf()))return "";
    const time=d.toLocaleTimeString("en-GB",{hour12:false});
    const date=[d.getMonth()+1,d.getDate()].map(n=>String(n).padStart(2,"0")).join("-");
    return withDate?date+" "+time.slice(0,5):time;
  }
  function fillWorkspace(enable){
    // Embedded desktop browsers may deny native full screen even after a user click.
    if(!window.frameElement)return;
    window.frameElement.toggleAttribute("data-monitor-expanded",enable);
    document.documentElement.classList.toggle("expanded",enable);
    fullButton();resize();
  }
  async function toggleScreen(){
    if(expanded())return fillWorkspace(false);
    if(document.fullscreenElement)return document.exitFullscreen();
    if(document.fullscreenEnabled){
      try{await document.documentElement.requestFullscreen();return}catch{}
    }
    fillWorkspace(true);
  }
  function fullButton(){
    const full=!!document.fullscreenElement||expanded();
    $("fullscreen").hidden=!document.fullscreenEnabled&&!window.frameElement;
    control($("fullscreen"),full?t("退出全屏","Exit full screen"):t("全屏监看","Full screen"),
      full?"restore":"expand",toggleScreen);
  }
  const query=$("lookup").querySelector("input");
  function search(){
    clearTimeout(searchTimer);
    if(query.value.trim()!==spec.query)send("search",query.value);
  }
  query.oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(search,280)};
  query.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)search()};
  let groupKey;
  function toolbar(){
    const {parent:run,counts,paused,scope}=spec;
    const single=!!spec.watch&&!scope;
    const key=JSON.stringify([scope,spec.watch,spec.group,spec.groups,run?.watchers,language,counts,paused,spec.filter,spec.layout,spec.query,spec.page,spec.pages]);
    if(key===controlsKey)return;
    controlsKey=key;
    document.documentElement.lang=language==="en"?"en":"zh-CN";
    const heading=document.querySelector("h1");
    const taskWatch=run?.watchers?.length?t("子智能体值守","Watched")+" · "+run.watchers.join(", ")+" · ":"";
    heading.hidden=!run&&!single;
    heading.textContent=run?taskWatch+run.name:single?t("当前批次","Run")+" · "+spec.watch.slice(0,8):"";
    heading.classList.toggle("watched",!!taskWatch);
    heading.title=heading.textContent;
    document.querySelector("header").classList.toggle("scope",!!run);
    $("allRuns").hidden=!run&&!single;
    $("allRuns").disabled=paused&&!single;
    const back=single?t("全部监看","All runs"):spec.watch?t("返回批次","Back to run"):t("返回任务阵列","Back to tasks");
    control($("allRuns"),back,"back",()=>send(single?"all_runs":"back"),single?back:null);
    $("manage").hidden=$("process").hidden=!single||!counts.all;
    control($("manage"),t("打开工作管理","Manage run"),"open",()=>send("manage"),t("工作管理","Manage run"));
    control($("process"),t("查看工作过程","View process"),"stream",()=>send("process",spec.watch),t("工作过程","Process"));
    const picker=$("taskGroup");
    picker.hidden=single||!!scope||!spec.groups?.length;
    if(!picker.hidden){
      const nextKey=JSON.stringify([language,spec.groups]);
      if(groupKey!==nextKey){
        const all=node("option","",t("全部任务","All tasks"));all.value="";
        picker.replaceChildren(all,...spec.groups.map(([name,count])=>{
          const option=node("option","",name+" · "+count);option.value=name;return option;
        }));
        groupKey=nextKey;
      }
      picker.value=spec.group||"";picker.disabled=paused;
      picker.setAttribute("aria-label",t("按任务筛选批次","Filter runs by task"));
      picker.title=picker.selectedOptions[0]?.textContent||"";
      picker.onchange=()=>{clearTimeout(searchTimer);query.value="";send("group",picker.value)};
    }
    $("filters").hidden=$("lookup").hidden=$("layouts").hidden=single;
    for(const id of ["prev","range","next"])$(id).hidden=single;
    const filters={all:t("全部","All"),active:t("进行中","Active")};
    if(!run&&(counts.watching||spec.filter==="watching"))filters.watching=t("子智能体值守","Watched");
    Object.assign(filters,{attention:t("待处理","Attention"),completed:t("已完成","Done")});
    if(!run||counts.errors||spec.filter==="errors")filters.errors=t("异常","Errors");
    if(!run||counts.cancelled||spec.filter==="cancelled")filters.cancelled=t("已停止","Stopped");
    $("filters").replaceChildren(...Object.entries(filters).map(([k,name])=>{
      const b=node("button","",name);
      if(k==="watching"){
        b.className="watch-filter";
        b.title=t("仅显示有子智能体持续监看的任务","Only tasks with a live subagent watch");
      }
      if(k==="errors")b.title=t("执行失败、请求中断或状态未知","Failed, interrupted or unavailable");
      b.append(node("b","",counts[k]));b.setAttribute("aria-pressed",String(k===spec.filter));
      b.onclick=()=>send("filter",k);b.disabled=paused;return b;
    }));
    query.placeholder=scope?t("搜索请求","Find request"):t("搜索批次","Find run");
    query.setAttribute("aria-label",query.placeholder);query.disabled=paused;
    if(document.activeElement!==query)query.value=spec.query;
    $("layouts").setAttribute("aria-label",t("布局","Layout"));
    $("layouts").replaceChildren(...[2,4,6].map(n=>{
      const b=control(node("button"),t(n+" 窗",n+" panes"),n,()=>send("layout",n),String(n));
      b.setAttribute("aria-pressed",String(n===spec.layout));b.disabled=paused;return b;
    }));
    control($("pause"),paused?t("继续刷新","Resume"):t("暂停画面，任务继续运行","Pause display only"),
      paused?"play":"pause",()=>send("pause"));
    $("pause").setAttribute("aria-pressed",String(paused));
    fullButton();
    control($("prev"),t("上一组","Previous group"),"left",()=>send("page",spec.page-1),t("上一组","Previous"));
    control($("next"),t("下一组","Next group"),"right",()=>send("page",spec.page+1),t("下一组","Next"));
    $("prev").disabled=paused||!spec.page;$("next").disabled=paused||spec.page+1>=spec.pages;
    $("range").textContent=(spec.page+1)+" / "+spec.pages;
    $("range").title=t("滚动窗框或底栏翻组","Scroll the pane frame or footer to change groups");
    $("sync").classList.toggle("paused",paused);
    pausedAt=paused?(pausedAt||Date.now()):null;
  }
  let lastWheel=-Infinity;
  document.addEventListener("wheel",e=>{
    if(!spec||spec.publication||spec.paused||e.ctrlKey||!e.deltaY||e.target.closest(".buffer,.operations,input,select,dialog"))return;
    const now=performance.now(),rested=now-lastWheel>320;
    lastWheel=now;
    const page=spec.page+Math.sign(e.deltaY);
    if(rested&&page>=0&&page<spec.pages)send("page",page);
  },{passive:true});
  // Present only the excerpt as rich text. Leave the underlying record and live deltas intact.
  function excerpt(el,body,cls){
    let text=body.trim().replace(/\n\s*\n/g,"\n");
    if(cls==="ask")text=text.replace(/^(?:用户消息|问题|User message|Question)[：:]\s*\n\s*/i,"");
    for(const [i,part] of text.split(/\*\*([^\n]+?)\*\*/g).entries()){
      el.append(i%2?node("strong","",part):document.createTextNode(part));
    }
  }
  function questionImages(holder,row){
    if(!row?.image_previews?.length)return;
    const strip=node("span","question-images");
    row.image_previews.forEach((src,i)=>{
      if(typeof src!=="string"||!src.startsWith("data:image/jpeg;base64,")){
        strip.append(node("span","cut",t("配图不可用","Image unavailable")));
        return;
      }
      const title=t("提问配图","Question image")+" "+(i+1);
      const image=node("img");
      image.src=src;image.alt=title;
      const zoom=node("button");
      zoom.title=t("放大配图","Enlarge image");
      zoom.setAttribute("aria-label",zoom.title+" "+(i+1));
      zoom.onclick=()=>{
        const dialog=node("dialog","question-zoom");
        dialog.setAttribute("aria-label",title);
        const close=node("button","",t("关闭","Close"));
        dialog.append(close,image.cloneNode());
        dialog.onclick=()=>dialog.close();
        dialog.onclose=()=>dialog.remove();
        document.body.append(dialog);dialog.showModal();
      };
      zoom.append(image);strip.append(zoom);
    });
    holder.prepend(strip);
  }
  const reader=createPaneReader({node,t,control,send,clock,stage,excerpt,questionImages,refresh:draw});
  function supervision(p,view,article){
    // Run-level reads do not imply that each request has its own supervisor.
    const watchers=spec.scope?[]:p.run.watchers||[];
    const changes=(p.activity||[]).filter(op=>!spec.scope||!op.parent_actor).map(op=>{
      const outcome={running:t("执行中","Running"),completed:t("操作完成","Done"),
        failed:t("失败","Failed"),interrupted:t("中断","Interrupted")};
      return {...op,text:t(op.label,op.label_en),badge:outcome[op.status]};
    });
    const speakers={lead:t("主审","Lead"),user:t("我","Me"),supervisor:t("监督员","Supervisor")};
    const progress={pending:p.run.accepts?t("待领取","Pending"):t("未送审","Unassigned"),
      assigned:t("主审已领取","Assigned"),answered:t("已回复","Answered")};
    for(const note of p.notes||[]){
      changes.push({...note,actor:note.actor||speakers[note.speaker],
        badge:note.speaker==="lead"?t("主审回复","Lead reply"):progress[note.status]});
    }
    if(p.run.tool&&!spec.scope&&p.run.tool_at){
      changes.push({at:p.run.tool_at,actor:t("工具","Tool"),text:p.run.tool,badge:t("调用记录","Tool event")});
    }
    if(!changes.length)return;
    changes.sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
    const group=node("div","supervision"),toggle=node("button","activity-head");
    const list=node("div","operations");
    const display=op=>[op.parent_actor,op.actor].filter(Boolean).join(" → ");
    // A background read should not displace an intervention or a lead's reply.
    const latest=changes.find(op=>op.speaker||op.status==="failed"||op.status==="interrupted")||changes[0];
    const delegated=changes.find(op=>op.parent_actor);
    const watching=watchers.length>0;
    const isWatch=op=>op.action==="runs.supervise"&&op.status==="running"&&op.parent_actor&&watchers.includes(op.actor);
    const tip=[t("查看单元动态","Unit activity")];
    if(watching){
      article.classList.add("watched");
      const label=t("子智能体值守","Subagent watching");
      toggle.append(node("span","watch-label",label),node("strong","",watchers.join(", ")));
      tip.push(label+" · "+watchers.join(", "));
      const note=changes.find(op=>op.speaker==="supervisor"&&op.parent_actor&&watchers.includes(op.actor));
      if(note){
        toggle.append(node("span","action-text",t("建议","Note")+(note.unit_id?" #"+note.unit_id.slice(0,8):"")),
          node("span","op-status",note.badge));
        if(note!==latest)tip.push(note.text);
      }else{
        const op=changes.find(op=>watchers.includes(op.actor));
        toggle.append(node("span","action-text",op?.text));
      }
    }else{
      if(delegated)toggle.append(node("span","past-watch",t("子智能体已参与","Subagent history")));
      toggle.append(node("strong","",latest.actor),node("span","action-text",latest.text),
        node("span","op-status",latest.badge));
      group.classList.toggle("working",latest.status==="running");
    }
    toggle.append(icon(view.operations?"up":"down"));
    toggle.title=[...tip,display(latest),latest.text].join(" · ");
    toggle.setAttribute("aria-expanded",String(!!view.operations));
    toggle.onclick=()=>{view.operations=!view.operations;view.version++;draw()};
    group.append(toggle);
    if(view.operations){
      const priority=op=>isWatch(op)?2:op.speaker?1:0;
      if(watching)changes.sort((a,b)=>priority(b)-priority(a));
      for(const op of changes){
        const item=node("div","operation");
        item.dataset.status=op.status||"reply";
        const line=node("div","op-meta");
        line.append(node("time","",clock(op.at,false)),node("strong","",display(op)));
        if(op.unit_id){
          const target=node("span","", "#"+op.unit_id.slice(0,10));target.title=op.unit_id;
          line.append(target);
        }
        line.append(node("span","op-status",op.badge));
        item.append(line,node("div","op-text",isWatch(op)?t("子智能体正在值守此任务","Subagent watching this task"):op.text));
        list.append(item);
      }
      article.append(list);
    }
    article.classList.add("supervised");
    article.append(group);
  }
  function pane(p,view){
    const run=p.run,r=p.request,s=p.sample, pin=spec.pins.includes(p.id);
    const open=()=>send("open",p.id),article=node("article");
    const status=spec.scope?r.status:run.active?"running":run.status;
    article.dataset.status=status==="running"?"active":status;
    article.dataset.id=p.id;
    const rail=node("div","rail");
    const name=spec.scope?stage(r.stage)+" · "+role(r)+"  #"+r.id.slice(0,6):run.name;
    const label=spec.scope?t("打开请求","Inspect request"):t("查看任务详情","View task details");
    const title=control(node("button","title"),name+" · #"+run.id.slice(0,8),null,open,name);
    if(!spec.scope && run.source){
      title.replaceChildren(node("span","batch-name",name),node("span","batch-source",run.source));
      title.title=name+" · "+run.source+" · #"+run.id.slice(0,8);
      title.setAttribute("aria-label",title.title);
    }
    const fallback=t(...(statusLabels[status]||statusLabels.unavailable));
    const labelText=spec.scope?fallback:t(run.status_label||fallback,attentionLabels[run.attention_kind]||fallback);
    rail.append(title,node("span","status",labelText));
    if(!spec.scope)paneSettlement(p,view,rail,article,{node,icon,t});
    const pinButton=control(node("button","icon"),pin?t("取消置顶","Unpin"):t("置顶","Pin"),"pin",()=>send("pin",p.id));
    pinButton.setAttribute("aria-pressed",String(pin));pinButton.disabled=spec.paused;
    if(!spec.watch||spec.scope)rail.append(pinButton);
    rail.append(control(node("button","icon"),label,"open",open));
    const meta=node("div","meta"),bar=node("div","bar");
    if(spec.scope){
      meta.append(node("span","","#"+r.unit.slice(0,10)),node("span","",stage(r.stage)));
      meta.title=r.unit;
    }else{
      const count=s?.turns?.length;
      const current=run.active?(r?role(r):stage(run.stage)):count>1?t("共 "+count+" 轮",count+" turns"):
        stage(s?.stage)||run.targets.map(stage).join(" / ");
      if(run.active&&r?.status==="active")meta.append(node("span","request-activity"));
      else if(current)meta.append(node("span","",current));
      if(run.total&&!run.production)meta.append(node("span","",t("节点 ","Stages ")+run.done+"/"+run.total));
      meta.append(node("span","",t("已计 "+run.calls+" 次调用",run.calls+" calls recorded")));
    }
    const at=(r&&r.updated_at)||run.updated_at;
    const time=node("time","",clock(at,!run.active));
    time.title=new Date(at).toLocaleString();
    if(r?.reasoning_repeats>=3)meta.prepend(node("span","",t("推理长段重复","Repeated passage")+" ×"+r.reasoning_repeats));
    bar.append(meta,node("div","spacer"),time);
    if(!spec.scope&&p.requests){
      const b=control(node("button"),t("查看并行与最近请求","Live and recent requests"),"stream",()=>send("requests",p.id),
        p.streaming?t(p.streaming+" 路并行",p.streaming+" live"):t("请求 "+p.requests,p.requests===1?"1 request":p.requests+" requests"));
      b.disabled=spec.paused;bar.append(b);
    }
    const heading=node("div","pane-heading");
    heading.append(rail);
    if(!spec.scope&&run.production&&(run.active||!p.delivery?.total))heading.append(progressStrip(run));
    article.append(heading);
    supervision(p,view,article);
    reader.attach(view,p,article,bar,open,spec.scope);
    return article;
  }
  const saved=new Map();
  function draw(){
    const grid=$("grid");
    const count=spec.panes.length;
    grid.dataset.layout=spec.layout;
    grid.classList.toggle("stacked",count>2&&!(spec.layout===6&&count===3));
    const cols=Math.min(count,spec.layout===6&&count!==4?3:2)||1;
    grid.style.setProperty("--cols",cols);grid.style.setProperty("--rows",Math.ceil(count/cols)||1);
    const wanted=new Set(spec.panes.map(p=>p.id));
    for(const [id,v] of saved)if(!wanted.has(id)){
      clearTimeout(v.dismiss);clearTimeout(v.timeout);
      v.observer?.disconnect();v.el.remove();saved.delete(id);
    }
    grid.querySelector(".empty")?.remove();
    if(!count){
      const empty=node("div","empty");
      empty.append(node("div","",spec.filter==="watching"&&!spec.counts.watching?t("当前没有子智能体值守","No active subagent watches"):
        !spec.counts.all?(spec.scope?t("当前任务没有留存请求","No retained requests"):
          spec.watch?t("当前工作区找不到此批次","Run unavailable in this workspace"):t("暂无工作流任务","No workflows yet")):
        spec.filter==="active"&&!spec.query?t("当前没有正在运行的单元","No active units"):t("没有匹配的记录","No matches")));
      if(spec.counts.all&&!spec.paused){
        const clear=node("button","",t("显示全部","Show all"));
        clear.onclick=()=>send("reset");empty.append(clear);
      }
      grid.append(empty);
    }
    spec.panes.forEach((p,index)=>{
      const view=saved.get(p.id)||{id:p.id,version:0,follow:true,open:new Set(),closed:new Set(),full:new Map()};
      const old=view.el,prev=old?.querySelector(".buffer");
      view.readScroll?.();
      const top=prev?.scrollTop||0;
      const streaming=p.request?.status==="active";
      const live=!view.page&&streaming;
      // Keep the same scrollable DOM while this request streams. Update the
      // window layout only on a channel transition or a change in task state.
      const {request,run,...snapshot}=p;
      const header=spec.scope?[run.id,run.name,run.active,run.accepts]:
        [run.name,run.source,run.active,run.accepts,run.stage,run.calls,run.done,run.total,run.tool,run.tool_at,run.production];
      const meta=streaming?[snapshot,header,request.id,!!request.text,!!request.reasoning,
        request.truncated,request.reasoning_repeats]:spec.scope?[snapshot,header,request]:p;
      const stamp=JSON.stringify([meta,language,spec.pins.includes(p.id),spec.layout,spec.paused,view.version]);
      const refresh=view.stamp!==stamp;
      const el=refresh?pane(p,view):old;
      if(streaming)updateActivity(el,request);
      if(live){
        const wait=el.querySelector(".stream-wait p");
        if(wait){
          const chars=request.text_chars+request.reasoning_chars;
          const seconds=Math.floor((spec.observed_at-Date.parse(request.started_at))/1000);
          const waiting=request.structured_buffering===true?
            t("等待结构化结果 · 服务端整段返回","Waiting for the server to return the full structured response"):
            t("等待模型返回首段","Waiting for first response");
          const label=chars?t("已接收 "+chars+" 字符，等待可显示的正文",chars+" characters received · Waiting for visible text"):
            waiting+(seconds>=0?" · "+seconds+" s":"");
          if(wait.textContent!==label)wait.textContent=label;
        }
      }
      el.style.gridColumn=index===count-1&&count%cols?"span "+(cols-count%cols+1):"";
      const focused=prev&&document.activeElement===prev;
      if(live&&!refresh){
        let changed=false;
        for(const [channel,cls] of [["text","answer"],["reasoning","think"]]){
          const text=request[channel],dst=prev.querySelector(".stream."+cls+" p");
          if(!text||!dst||text===dst.textContent)continue;
          if(text.startsWith(dst.textContent))dst.firstChild.appendData(text.slice(dst.textContent.length));
          else dst.textContent=text;
          changed=true;
        }
        if(changed)view.align();
      }
      if(streaming&&!refresh&&view.requestTime!==request.updated_at){
        const time=el.querySelector(".bar time");
        time.textContent=clock(request.updated_at,false);
        time.title=new Date(request.updated_at).toLocaleString();
      }
      view.requestTime=request?.updated_at;
      if(old&&refresh){
        const strip=old.querySelector(".settlement");
        if(strip&&!el.querySelector(".settlement"))el.append(strip);
        old.replaceWith(el);
      }
      if(grid.children[index]!==el)grid.insertBefore(el,grid.children[index]||null);
      if(refresh){
        const ops=el.querySelector(".operations"),previousOps=old?.querySelector(".operations");
        if(ops&&previousOps&&previousOps.scrollTop>0)
          ops.scrollTop=previousOps.scrollTop+ops.scrollHeight-previousOps.scrollHeight;
        const buffer=el.querySelector(".buffer");
        view.align(view.position==="start"?0:view.position==="end"?buffer.scrollHeight:top);
        if(focused)buffer.focus({preventScroll:true});
        Object.assign(view,{el,stamp,position:null});
        saved.set(p.id,view);
      }
    });
  }
  function render(next){
    if(spec&&(spec.scope!==next.scope||spec.group!==next.group||spec.watch!==next.watch)){
      clearTimeout(searchTimer);
      query.value=next.query||"";
    }
    spec=next;language=spec.language;
    if(spec.publication){
      document.documentElement.lang=language==="en"?"en":"zh-CN";
      renderPublication(spec.publication,{$,t,node,control,send,excerpt,questionImages});
      fullButton();resize();return;
    }
    toolbar();
    const engine=$("engine"), progress=spec.engine;
    if(engine){
      engine.hidden=!progress;
      engine.textContent=progress?t("Strata 引擎 · 当前请求 ","Strata engine · current request ")+
        progress.generated.toLocaleString()+" tokens"+
        (Number.isFinite(progress.speed)?" · "+progress.speed.toFixed(1)+" tok/s":""):"";
      engine.title=t("共享引擎正在处理的请求，不代表某一批次的用量。",
                     "Server-wide activity. These counters do not belong to any specific batch.");
    }
    const response=spec.response, view=response&&saved.get(response.pane);
    if(view&&view.pending?.serial===response.serial)reader.receive(view,response);
    else draw();
    resize();
    const refresh=spec.paused?t("画面已暂停","Paused"):spec.counts.active?t("实时更新","Live"):t("最近刷新","Updated");
    $("sync").textContent=refresh+" "+clock(pausedAt||spec.observed_at||Date.now(),false);
    $("total").textContent=spec.scope?t("最近请求 · "+spec.matches,"Recent requests · "+spec.matches)
      :t("共 "+spec.matches+" 个批次",spec.matches===1?"1 run":spec.matches+" runs");
  }
  window.addEventListener("message",e=>{
    if(e.source===parent&&e.data?.type==="streamlit:render"&&e.data.args?.spec)render(e.data.args.spec)
  });
  document.addEventListener("fullscreenchange",()=>{fullButton();resize()});
  document.addEventListener("keydown",e=>{if(e.key==="Escape"&&expanded())fillWorkspace(false)});
  window.addEventListener("resize",resize);
  // A fixed-height iframe may not get a resize event when only the host
  // viewport height changes, particularly while the last snapshot is idle.
  if(window.frameElement){
    parent.addEventListener("resize",resize);
    window.addEventListener("pagehide",()=>parent.removeEventListener("resize",resize),{once:true});
  }
  post("streamlit:componentReady",{apiVersion:1});
})();
