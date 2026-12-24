/* A verdict is per candidate. Storage is always the verified total for the run. */
function paneSettlement(p,view,rail,article,{t,node,icon}){
  const s=p.sample||{}, d=p.delivery;
  const grade=s.grade??"",mark=grade||(Number.isFinite(s.score)?String(s.score):"");
  const rated=mark!==""&&!!s.ids?.[grade?"grade":"score"];
  const stored=d?.total>0;
  const key=rated?[s.unit,s.stage,mark,s.decision,s.ids.review].join("|"):"";
  const previous=view.outcome;
  const observed=previous?.observed||p.run.active;
  const newGrade=rated&&previous&&key!==previous.key;
  const newStock=stored&&previous&&d.identity!==previous.identity;
  view.outcome={observed,key,identity:d?.pending?previous?.identity:d?.identity};
  if(!rated&&!stored)return;
  const replay=node("button","outcome");
  const score=(grade?t("评级 ","Grade "):t("评分 ","Score "))+mark;
  const label=d?.partial?t("部分入库","Partial"):t("入库","Saved");
  const storage=label+" "+d?.total;
  const names=[rated&&score,stored&&storage].filter(Boolean);
  const formats=Object.entries(d?.counts||{}).map(([k,v])=>k.toUpperCase()+" × "+v).join(" · ");
  replay.title=[t("重播结算","Replay result"),rated&&t("最近"+score,"Latest "+score),stored&&formats].filter(Boolean).join(" · ");
  replay.setAttribute("aria-label",replay.title);
  if(rated)replay.append(node("span","badge",score));
  if(stored)replay.append(node("span","stock",storage));
  replay.append(icon("play"));
  rail.append(replay);
  function play(award,file){
    if(!award&&!file)return;
    const strip=node("div","settlement");
    strip.setAttribute("role","status");
    strip.setAttribute("aria-label",names.join(" · "));
    if(award){
      const result=node("div","award");
      result.append(node("b","",score));
      const labels={correctness:"正确性",reasoning:"推理",grounding:"依据",instruction:"指令",safety:"安全"};
      for(const [key,n] of Object.entries(s.scores||{})){
        if(!Object.hasOwn(labels,key)||!Number.isFinite(n))continue;
        const metric=node("span","metric",t(labels[key],key)+" "+n);
        if(n>=1&&n<=5)metric.style.setProperty("--fill",20*n+"%");
        result.append(metric);
      }
      if(result.childElementCount===1)result.append(node("span","",t("最近一次评审","Latest review")));
      strip.append(result);
    }
    if(file){
      const receipt=node("div","filed");
      receipt.append(icon("tray"),node("b","",storage),node("span","",formats));
      strip.append(receipt);
    }
    view.el?.querySelector(".settlement")?.remove();
    article.append(strip);
    clearTimeout(view.dismiss);
    view.dismiss=setTimeout(()=>strip.remove(),award&&file?3900:2450);
  }
  replay.onclick=()=>play(rated,stored);
  if(observed&&previous)play(newGrade,newStock);
}
