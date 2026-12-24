/* Indexed native training records. No trace, review or retry events enter this reader. */
function renderPublication(page,{$,t,node,control,send,excerpt,questionImages}){
  const {record,target,offset,counts}=page;
  const main=document.querySelector("main");
  const grid=$("grid");
  main.classList.add("publication");
  const heading=document.querySelector("h1");
  heading.textContent=page.name;heading.title=page.name;
  const format=key=>key==="multiturn"?t("多轮","Multi-turn"):key==="cot"?"CoT":key.toUpperCase();
  const go=(target,offset)=>send("record",{target,offset});
  $("filters").replaceChildren(...Object.entries(counts).map(([key,count])=>{
    const b=node("button","",format(key));
    b.append(node("b","",count));
    b.setAttribute("aria-pressed",String(key===target));
    b.onclick=()=>{if(key!==target)go(key,0)};
    return b;
  }));
  grid.replaceChildren();
  if(!record){
    const states={
      running:t("仍在生成，完成入库后可在这里查看。","Generation is in progress. Check back after publication."),
      unpublished:t("这次任务还没有入库记录。","No records have been published."),
      unverified:t("无法核实交付文件，请在任务中检查。","Could not verify the delivery. Inspect the task."),
      empty:t("本次没有入库的问答。","No Q&A records in this delivery.")
    };
    grid.append(node("div","empty",states[page.status]));
    $("recordJson").hidden=true;document.querySelector("footer").hidden=true;
    return;
  }
  const input=record.question;
  const messages=record.messages||[
    ...(Array.isArray(input)?input:[{role:"user",content:input}]),
    {role:"assistant",content:record.answer,reasoning_content:record.reasoning}
  ];
  const questions=messages.filter(m=>m.role==="user");
  const turns=questions.length;
  const body=node("div","transcript");body.tabIndex=0;
  body.setAttribute("aria-label",t("最终问答","Final Q&A"));
  const stringify=value=>typeof value==="string"?value:JSON.stringify(value,null,2);
  function fold(label,text,cls){
    const details=node("details",cls);
    details.append(node("summary","",label),node("div","prose",text));
    return details;
  }
  const labels={user:t("提问","Question"),assistant:t("回答","Answer"),system:t("系统","System"),
    tool:t("工具","Tool"),developer:t("开发者","Developer")};
  let oldLabel=false;
  for(const message of messages){
    const role=message.role;
    const row=node("section","turn");
    row.dataset.role=role;
    const content=node("div","utterance");
    const reasoning=message.reasoning_content??message.reasoning;
    if(reasoning?.length){
      content.append(fold(t("推理","Reasoning"),Array.isArray(reasoning)?reasoning.join("\n"):stringify(reasoning),"reasoning"));
    }
    let text=stringify(message.content??"");
    if(message===questions[0]&&page.image_previews){
      questionImages(content,page);
      text=text.replace(/^(?:<image>\s*)+/,"");
    }
    // A historical record still contains its old wrapper. The raw view always shows it verbatim.
    if(page.legacy&&message===questions[0]&&/^(资料：|Source material:)\n/.test(text)){
      const pieces=text.split(/\n\n(?:用户消息：|User message:|问题：|Question:)\n/);
      if(pieces.length===2){
        oldLabel=true;
        content.append(fold(t("阅读原文","Reading passage"),pieces[0],"passage"));
        text=pieces[1];
      }
    }
    if(text&&(role==="system"||role==="developer")){
      content.append(fold(t("查看指令","View instructions"),text,"instructions"));
    }else if(text){
      const prose=node("div","prose");
      if(role==="assistant"&&!text.includes("`")&&text.includes("**"))excerpt(prose,text);
      else prose.textContent=text;
      content.append(prose);
    }
    if(message.tool_calls?.length)content.append(fold(t("工具调用","Tool calls"),stringify(message.tool_calls),"tool"));
    row.append(node("b","sender",labels[role]||role),content);
    body.append(row);
  }
  const raw=node("pre","raw");raw.tabIndex=0;raw.hidden=true;
  grid.append(body,raw);
  const toggle=$("recordJson");
  toggle.hidden=false;
  const showJson=enabled=>{
    if(enabled&&!raw.textContent)raw.textContent=JSON.stringify(record,null,2);
    raw.hidden=!enabled;body.hidden=enabled;
    toggle.setAttribute("aria-pressed",String(enabled));
    toggle.textContent=enabled?t("返回问答","Read Q&A"):t("查看原始 JSON","View JSON");
  };
  toggle.onclick=()=>showJson(raw.hidden);showJson(false);
  document.querySelector("footer").hidden=false;
  $("sync").textContent=page.partial?t("部分入库","Partial delivery"):t("已入库","Published");
  $("total").textContent=[target+".jsonl",t(turns+" 轮",turns+(turns===1?" turn":" turns")),
    oldLabel?t("原文件含旧版提问标签","Original contains a legacy label"):""].filter(Boolean).join(" · ");
  const count=counts[target];
  control($("prev"),t("上一条","Previous"),"left",()=>go(target,offset-1));
  control($("next"),t("下一条","Next"),"right",()=>go(target,offset+1));
  $("prev").disabled=offset===0;
  $("next").disabled=offset+1===count;
  const jump=node("input");
  jump.type="number";jump.min=1;jump.max=count;jump.value=offset+1;
  jump.setAttribute("aria-label",t("跳到第几条","Go to record"));
  jump.disabled=count===1;
  jump.onchange=()=>{
    if(jump.value&&jump.checkValidity()&&Number(jump.value)!==offset+1)go(target,Number(jump.value)-1);
    else jump.value=offset+1;
  };
  jump.onkeydown=e=>{if(e.key==="Enter")jump.blur()};
  $("range").replaceChildren(jump,document.createTextNode(" / "+count));
}
