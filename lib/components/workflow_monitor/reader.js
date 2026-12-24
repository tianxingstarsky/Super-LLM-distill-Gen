/* Each window has its own scroll position, open thoughts and one page of history. */
function createPaneReader({node,t,control,send,clock,stage,excerpt,refresh}){
  function button(text,action,cls=""){
    const b=node("button",cls,text);
    b.onclick=action;
    return b;
  }
  function load(view,action,item){
    if(view.pending)return;
    view.problem=false;
    const serial=send(action,{pane:view.id,item});
    view.pending={serial,action};
    view.el.classList.add("loading");
    view.el.setAttribute("aria-busy","true");
    clearTimeout(view.timeout);
    view.timeout=setTimeout(()=>receive(view,{serial,payload:null}),12000);
  }
  function receive(view,response){
    if(!view.pending||response?.serial!==view.pending.serial)return;
    clearTimeout(view.timeout);
    const {action}=view.pending;
    view.pending=null;
    const {page,item}=response.payload||{};
    if(page){
      view.page=page;
      view.position=action==="newer"?"start":action==="history"?"recent":"end";
      view.open.clear();view.full.clear();
    }else if(item){
      view.full.set(item.id,item);
    }else view.problem=true;
    view.version++;
    refresh();
  }
  function latest(view){
    if(view.page){
      view.page=null;view.open.clear();view.full.clear();
      view.position=view.live?"end":"start";view.version++;refresh();
    }else{
      const box=view.el.querySelector(".buffer");
      box.scrollTop=box.scrollHeight;
    }
  }
  function output(p,view,open,scope){
    const content=node("div","readout");
    const line=(label,value,kind,original=false)=>{
      const div=node("div","line "+kind);
      const body=node("p");
      if(original)body.textContent=value;
      else excerpt(body,value,kind);
      div.append(node("b","",label),body);
      content.append(div);
      return div;
    };
    function more(id,field,holder){
      const full=view.full.get(id);
      if(!id)return;
      if(full){
        if(full.truncated_fields.includes(field))holder.append(node("span","cut",t("已到记录上限","Record limit reached")));
        return;
      }
      const label=field==="question"?t("查看原提问","Original question"):t("展开全文","Read full text");
      holder.append(button(label,()=>load(view,"message",id),"expand"));
    }
    function reasoning(label,value,id,truncated){
      if(!value&&!(id&&truncated))return;
      const details=node("details","reasoning");
      details.open=view.open.has(id);
      const head=node("summary");
      head.append(node("span","",label),node("span","hint",value?.replace(/\s+/g," ")||t("查看记录","Read")));
      details.append(head,node("p","",value));
      if(truncated)more(id,"reasoning",details);
      details.ontoggle=()=>{
        if(!details.isConnected)return;
        if(details.open){
          view.open.add(id);
          if(truncated&&!view.full.has(id))load(view,"message",id);
        }else view.open.delete(id);
      };
      content.append(details);
    }
    function journal(page){
      const labels={task:["目标","Goal"],user:["提问","User"],assistant:["回答","Reply"],repair:["修订","Edit"],
        verdict:["评审","Review"],event:["进度","Event"],note:["留言","Note"],tool:["工具","Tool"],tool_call:["调用","Call"]};
      const header=node("div","marker");
      header.append(page.older?button(t("↑ 加载更早记录","↑ Older entries"),()=>load(view,"older")):
        node("span","",t("已到最早记录","First entry")));
      content.append(header);
      for(const item of page.rows){
        const r=view.full.get(item.id)||item, isUser=r.kind==="user";
        const label=t(...(labels[r.kind]||["记录","Entry"]));
        const meta=node("div","journal-meta");
        meta.dataset.kind=r.kind;
        meta.append(node("b","",label),node("span","",[stage(r.stage),r.tool,r.grade].filter(Boolean).join(" · ")),
                    node("time","",clock(r.at,false)));
        content.append(meta);
        if(r.question)line(t("提问","User"),r.question,"ask",true);
        reasoning(t("思考","Thinking"),r.reasoning,r.id,r.truncated_fields.includes("reasoning"));
        if(r.text)content.append(node("p",isUser?"journal-text ask":"journal-text",r.text));
        for(const key of ["text","question"])if(r.truncated_fields.includes(key))more(r.id,key,content);
      }
      const foot=node("div","marker");
      foot.append(button(page.depth?t("较新记录 ↓","Newer ↓"):t("回到概览 ↓","Overview ↓"),
        ()=>page.depth?load(view,"newer"):latest(view)));
      content.append(foot);
    }
    if(view.page){journal(view.page);return content}
    const r=p.request,s=p.sample,run=p.run;
    if(s&&(!run.active||!r||s.turns?.length||s.question)){
      function entry(turn,key,label,kind){
        const id=turn.ids[key],item=view.full.get(id);
        const value=(key==="question"&&item?.revision?item.question:item?.text)||turn[key];
        const clipped=turn.truncated_fields.includes(key);
        if(!value&&!clipped)return;
        const row=line(label,value,kind,!!item);
        if(clipped)more(id,key==="question"?"question":"text",row);
        return row;
      }
      function thought(turn,key,label){
        const id=turn.ids[key];
        reasoning(label,view.full.get(id)?.reasoning||turn[key],id,turn.truncated_fields.includes(key));
      }
      const turns=s.turns?.length?s.turns:[s];
      turns.forEach((turn,i)=>{
        const label=turns.length>1?t("第"+(i+1)+"轮","Turn "+(i+1)):t("提问","User");
        const question=entry(turn,"question",label,"ask");
        if(question&&turns.length>1)question.dataset.turn=i+1;
        thought(turn,"reasoning",t("回答推理","Reasoning"));
        entry(turn,"answer",turn.revised?t("修订","Edited"):t("回答","Reply"),"answer");
      });
      thought(s,"review_reasoning",t("评审推理","Review reasoning"));
      entry(s,"review",t("评审","Review"),"check");
    }
    if(run.inputs_blocked&&!scope){
      line(t("输入","Input"),t("输入已隔离，没有可供生成的内容。","Input quarantined. No usable content for generation."),"event");
    }
    if(r){
      if(r.status==="active")content.classList.add("live");
      if(r.reasoning)line(t("思考","Think"),r.reasoning,"think stream",true);
      if(r.text)line(t("输出","Output"),r.text,"answer stream",true);
      if(r.truncated)content.append(button(t("部分记录 · 查看请求","Partial · View request"),open,"expand"));
      if(!r.text&&!r.reasoning&&r.status==="active"){
        line(t("状态","Status"),t("等待模型输出","Waiting for output"),"event stream-wait");
      }
    }
    if(!content.childElementCount){
      if(run.stage_label)line(t("节点","Stage"),t(run.stage_label,stage(run.stage)),"event");
      line(t("状态","Status"),r?t("暂无可预览的正文，打开请求查看记录。","Open the request for details."):
        run.active?t("等待模型输出","Waiting for output"):run.status==="queued"?t("等待启动","Waiting to start"):
          t("暂无对话记录","No conversation recorded"),"event");
    }
    return content;
  }
  function attach(view,p,article,bar,open,scope){
    const buffer=node("div","buffer"),journal=view.page;
    buffer.tabIndex=0;
    buffer.setAttribute("aria-label",p.run.name);
    const body=output(p,view,open,scope);
    buffer.append(body);
    const move=node("div","move"),pos=node("span","position");
    const up=node("button"),down=node("button");
    const canRewind=!scope&&(!journal||journal.older);
    const live=!journal&&p.request?.status==="active";
    const max=()=>buffer.scrollHeight-buffer.clientHeight;
    const bottom=()=>max()-buffer.scrollTop<4;
    const top=()=>buffer.scrollTop<2;
    const previous=()=>{if(canRewind)load(view,journal?"older":"history")};
    function step(dir){
      if(dir<0&&top())previous();
      else if(dir>0&&bottom()&&journal)journal.depth?load(view,"newer"):latest(view);
      else buffer.scrollBy(0,dir*Math.max(30,buffer.clientHeight-30));
    }
    const jump=button(t("↓ 最新","↓ Latest"),()=>latest(view),"jump");
    const timeline=button(journal?t("返回概览","Overview"):t("↑ 记录","↑ History"),
      ()=>journal?latest(view):previous(),"timeline");
    timeline.title=journal?t("退出历史，回到当前记录","Back to current output"):t("在本窗向上翻工作记录","Browse earlier messages in this pane");
    if(!scope)move.append(timeline);
    if(view.problem)move.append(node("span","cut",t("读取失败，请重试","Retry")));
    control(up,t("上一屏","Page up"),"up",()=>step(-1));
    control(down,t("下一屏","Page down"),"down",()=>step(1));
    move.append(up,pos,down);
    bar.prepend(move);
    function sync(){
      const height=Math.max(30,buffer.clientHeight-30);
      const pages=Math.max(1,Math.ceil(max()/height)+1);
      const page=bottom()?pages:Math.min(pages-1,1+Math.round(buffer.scrollTop/height));
      pos.textContent=page+"/"+pages;
      pos.title=t("当前窗口的内容页","Pages in this window");
      up.disabled=top()&&!canRewind;down.disabled=bottom()&&!journal;
      up.hidden=down.hidden=pos.hidden=pages===1&&!journal;
      jump.hidden=!live||bottom();
      if(top()&&canRewind)up.title=t("向上翻工作记录","Earlier work entries");
      else up.title=t("上一屏","Page up");
    }
    buffer.onscroll=sync;
    buffer.onkeydown=e=>{
      if(e.target!==buffer||!["PageUp","PageDown"].includes(e.key))return;
      e.preventDefault();step(e.key==="PageUp"?-1:1);
    };
    buffer.onwheel=e=>{
      // Avoid skipping a page when a trackpad coasts after reaching the top.
      const now=performance.now();
      if(!e.ctrlKey&&e.deltaY<0&&top()&&canRewind&&now-(view.lastWheel??-Infinity)>240)previous();
      view.lastWheel=now;
    };
    view.observer?.disconnect();
    view.observer=new ResizeObserver(sync);
    view.observer.observe(body);view.observer.observe(buffer);
    article.append(buffer,jump,bar);
    view.sync=sync;
  }
  return {attach,receive};
}
