// Exercise the monitor iframe without a browser, server, or generation request.
import assert from "node:assert/strict";
import fs from "node:fs";
import {JSDOM} from "jsdom";

const base=new URL("../lib/components/workflow_monitor/",import.meta.url);
const read=name=>fs.readFileSync(new URL(name,base),"utf8");
const {window}=new JSDOM(read("index.html"),{runScripts:"outside-only",pretendToBeVisual:true});
const $=selector=>window.document.querySelector(selector);
window.ResizeObserver=class {
  constructor(callback){this.resize=callback}
  observe(element){element.testResize=this.resize}
  disconnect(){}
};
// jsdom has no layout engine. Give each scrollable pane an independent height.
Object.defineProperties(window.HTMLElement.prototype,{
  clientHeight:{get(){return 100}},
  scrollHeight:{get(){return (this.extraHeight||0)+300+this.textContent.length}},
  scrollTop:{get(){return this.topPosition||0},set(value){
    this.topPosition=Math.min(value,this.scrollHeight-this.clientHeight);
  }}
});
window.HTMLDialogElement.prototype.showModal??=function(){this.open=true};
window.HTMLDialogElement.prototype.close??=function(){this.open=false;this.onclose()};
const events=[];
window.postMessage=message=>events.push(message);
for(const file of ["publication.js","reader.js","settlement.js","board.js"])window.eval(read(file));
function show(spec){
  window.dispatchEvent(new window.MessageEvent("message",{source:window,data:{type:"streamlit:render",args:{spec}}}));
}
const preview="data:image/jpeg;base64,/9j/2Q==";
const opening={ids:{},truncated_fields:[],question:"<image>\n读图",answer:"蓝色",image_previews:[preview]};
const run={id:"one",status:"completed",targets:["multiturn"],name:"看图问答"};
const sample={stage:"multiturn",ids:{},truncated_fields:[],
  turns:[opening,{ids:{},truncated_fields:[],question:"继续",answer:"好"}]};
show({language:"zh",layout:4,query:"",counts:{all:1},pins:[],panes:[{id:run.id,run,sample}]});
assert.equal($('.ask[data-turn="1"] img').src,preview);
assert.equal($('.ask[data-turn="2"] img'),null);
assert.equal($(".ask p").textContent,"读图");
$(".question-images button").click();
assert.equal($("dialog[open] img").src,preview);
$("dialog button").click();
assert.equal($("dialog[open]"),null);

const watch={actor:"reader",parent_actor:"lead",action:"runs.supervise",status:"running",at:"2026-01-01T00:00:00Z"};
const tip={actor:"reader",parent_actor:"lead",speaker:"supervisor",status:"assigned",unit_id:"case-11",
  text:"Check source",at:"2026-01-01T00:01:00Z"};
function supervision(active){
  show({language:"zh",layout:4,query:"",counts:{all:1,watching:Number(active)},pins:[],panes:[
    {id:run.id,run:{...run,active:true,watchers:active?["reader"]:[]},sample,
      activity:[{...watch,status:active?"running":"completed"}],notes:[tip]}
  ]});
}
supervision(true);
assert.match($("article.watched .activity-head").textContent,/子智能体值守.*reader.*case-11.*主审已领取/);
$(".activity-head").click();
assert.match($(".operations").textContent,/Check source/);
supervision(false);
assert.equal($("article.watched"),null);
assert.equal($(".watch-filter"),null);
assert.match($(".operations").textContent,/Check source/);
$(".activity-head").click();

const stream={id:"writer",stage:"multiturn",status:"active",reasoning:"Thinking",text:"",updated_at:""};
const liveSample={...sample,turns:[{...opening,reasoning:"Previous reasoning",ids:{reasoning:"previous"}}]};
function update(request,production){
  show({language:"zh",layout:4,query:"",counts:{all:1,active:1},pins:[],panes:[
    {id:run.id,run:{...run,status:"running",active:true,production},request,sample:liveSample}
  ]});
}
const pending={...stream,reasoning:"",text_chars:0,reasoning_chars:0};
update(pending,{eligible:0,target:10,round:1,attempted:0});
assert.equal($(".production progress").value,0);
update({...pending,reasoning_chars:123},{eligible:1,target:10,round:2,attempted:1});
assert.equal($(".production progress").position,0.1);
assert.match($(".production").textContent,/合格 1 \/ 10.*第 2 批.*已尝试 1/);
assert.match($(".request-activity").textContent,/思考中 123/);
update(pending,{eligible:96,target:1000,round:148,attempted:147,recent:{rounds:6,eligible:2}});
assert.match($(".production").textContent,/近 6 批合格 2 条/);
update(pending,{eligible:96,target:1000,round:148,attempted:147,recovering:140});
assert.match($(".production").textContent,/返修第 140 批/);
assert.doesNotMatch($(".production").textContent,/第 148 批/);
update(pending);
assert.equal($(".stream-wait p").textContent,"等待模型返回首段");
update({...pending,structured_buffering:true});
assert.equal($(".stream-wait p").textContent,"等待结构化结果 · 服务端整段返回");
update(stream);
assert.equal($(".stream-wait"),null);
assert.ok($(".reasoning").open);
const thought=$(".think.stream p");
assert.equal(thought.textContent,"Thinking");
update({...stream,reasoning:"Thinking more"});
assert.equal($(".think.stream p"),thought);
assert.equal(thought.textContent,"Thinking more");
$(".reasoning").open=false;
await new Promise(resolve=>window.setTimeout(resolve,5));
update({...stream,reasoning:"Thinking more",text:"Answer"});
assert.equal($(".answer.stream p").textContent,"Answer");
assert.equal($(".reasoning").open,false);

const pane=()=>$(".buffer");
const gap=()=>pane().scrollHeight-pane().clientHeight-pane().scrollTop;
assert.equal(gap(),0);
update({...stream,status:"completed",text:"Final reply"});
assert.equal(gap(),0,"the gap between requests must not reset the scroll position");
update({...stream,id:"reviewer",stage:"review",reasoning:"Checking"});
pane().extraHeight=150;
pane().testResize();
assert.equal(gap(),0,"late layout follows the current output");
const move=top=>{pane().scrollTop=top;pane().dispatchEvent(new window.Event("scroll"))};
move(20);
update({...stream,id:"reviewer",stage:"review",reasoning:"Checking more",text:"Review"});
assert.equal(pane().scrollTop,20,"manual pause survives a channel switch");
assert.equal($(".jump").hidden,false);
move(pane().scrollHeight);
update({...stream,id:"next",stage:"multiturn",reasoning:"Next turn"});
assert.equal(gap(),0,"manual return to bottom re-enables following");
move(30);$(".jump").click();
assert.equal(gap(),0);
const done={language:"zh",layout:4,query:"",counts:{all:1},pins:[],panes:[{id:run.id,run,sample}]};
show(done);
assert.equal(gap(),0);
$(".timeline").click();
const history=events.findLast(event=>event.value?.action==="history").value;
const rows=[{id:"record",kind:"user",text:"Opening",truncated_fields:[]},
            {id:"verdict",kind:"verdict",text:"Latest review",truncated_fields:[]}];
show({...done,response:{serial:history.serial,pane:run.id,payload:{page:{rows,depth:0}}}});
assert.equal(gap(),0,"history opens on its latest row");
move(25);show(done);
assert.equal(pane().scrollTop,25,"the history reader can still browse older rows");
$(".timeline").click();
assert.equal(gap(),0,"returning to a completed overview shows the last response");

const globalBoard={...done,scope:"",group:"",watch:"",groups:[["Main",2],["<Loaded>",1]]};
show(globalBoard);
assert.equal($("#taskGroup").hidden,false);
assert.equal($("#taskGroup").options[2].textContent,"<Loaded> · 1");
$("#taskGroup").value="Main";
$("#taskGroup").dispatchEvent(new window.Event("change"));
assert.equal(events.at(-1).value.action,"group");
assert.equal(events.at(-1).value.value,"Main");
const isolated={...globalBoard,watch:run.id,groups:[],panes:[{id:run.id,run:{
  ...run,status:"needs_attention",attention_kind:"manual",status_label:"待人工审核"},sample}]};
show(isolated);
assert.equal($("#taskGroup").hidden,true);
assert.equal($("#lookup").hidden,true);
assert.equal($(".status").textContent,"待人工审核");
for(const [id,action] of [["process","process"],["manage","manage"],["allRuns","all_runs"]]){
  assert.equal($("#"+id).hidden,false);
  $("#"+id).click();
  assert.equal(events.at(-1).value.action,action);
  assert.equal(events.at(-1).value.watch,run.id);
}
show({...isolated,counts:{all:0},panes:[]});
assert.match($(".empty").textContent,/找不到此批次/);
assert.equal($("#manage").hidden,true);
assert.equal($("#allRuns").hidden,false);
show(done);

const record={images:["images/"+"a".repeat(64)+".png"],
  messages:sample.turns.flatMap(turn=>[{role:"user",content:turn.question},{role:"assistant",content:turn.answer}])};
const publication={record,target:"multiturn",name:run.name,offset:0,counts:{multiturn:2},image_previews:[preview]};
show({scope:run.id,language:"en",publication});
assert.equal($(".transcript .turn[data-role=user] img").alt,"Question image 1");
assert.equal(window.document.querySelectorAll(".transcript img").length,1);
$("#recordJson").click();
assert.deepEqual(JSON.parse($(".raw").textContent),record);
$("#recordJson").click();
$("#next").click();
assert.equal(events.findLast(event=>event.value?.action==="record").value.value.offset,1);
show({scope:run.id,language:"en",publication:{...publication,image_previews:["https://example.org/file.png"]}});
assert.equal($(".transcript img"),null);
assert.equal($(".transcript .cut").textContent,"Image unavailable");
show({scope:run.id,language:"en",publication:{...publication,offset:1,image_previews:undefined,
  record:{messages:[{role:"user",content:"Text only"}]}}});
assert.equal($(".transcript .question-images"),null);
window.close();
