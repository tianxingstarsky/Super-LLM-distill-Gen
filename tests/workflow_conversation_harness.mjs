// Exercise the shipped iframe, including tool-only reviews and a late delta poll.
import assert from "node:assert/strict";
import fs from "node:fs";
import {JSDOM} from "jsdom";

const base = new URL("../lib/components/workflow_conversation/", import.meta.url);
const read = name => fs.readFileSync(new URL(name, base), "utf8");
const {window} = new JSDOM(read("index.html"), {runScripts:"outside-only",pretendToBeVisual:true});
const css=window.document.createElement("style");
css.textContent=read("panel.css");
window.document.head.append(css);
window.matchMedia = () => ({matches:true});
window.HTMLElement.prototype.scrollTo = function({top}) { this.scrollTop=top };
const outgoing = [];
window.postMessage = msg => outgoing.push(msg);
window.eval(read("panel.js"));
const $ = s => window.document.querySelector(s);
const spec = {run:"one", name:"test", language:"zh", active:true, stages:[], notes:[], calls:1};
function show(rows, opts={}) {
  window.dispatchEvent(new window.MessageEvent("message", {source:window, data:{
    type:"streamlit:render",args:{spec:{...spec,rows,...opts}}
  }}));
}
const row={id:"request",stream_id:"live",speaker:"主编",kind:"assistant",stage:"review",status:"active"};
function stream(offset, next_offset, text){
  show([{...row,reasoning:text}], {deltas:{live:{offset,next_offset,events:[{channel:"reasoning",text}]}}});
}
show([{...row,structured_buffering:true,text:"",reasoning:""}],{monitor:true,
  production:{eligible:3,target:10,round:5,attempted:4}});
assert.match($("#production").textContent,/合格 3 \/ 10.*第 5 批.*已尝试 4/);
assert.match($(".by .live").textContent,/等待结构化结果 · 服务端整段返回/);
assert.equal($(".thought"),null);
assert.ok($(".body").hidden);
show([row],{monitor:true,production:{eligible:96,target:1000,round:148,recovering:146}});
assert.match($("#production").textContent,/返修第 146 批/);
stream(0,32,"核对");
assert.doesNotMatch($(".by .live").textContent,/等待结构化结果/);
const first = $(".thought").firstChild;
stream(32,64,"表头");
stream(32,64,"表头");
assert.equal($(".thought").firstChild,first);
assert.equal(first.data,"核对表头");
assert.ok($(".thinking").open);
const verdict={id:"decision",kind:"verdict",speaker:"主编",stage:"review",grade:"B",
  text:"留意列名",review_decision:"accepted",reasoning:"核对表头",content:"",tool:"admit",detail:"input"};
show([verdict]);
assert.equal($(".thought").textContent, "核对表头");
assert.equal($(".body").textContent, "留意列名");
assert.equal($("#grade").textContent,"B");
assert.ok(!$("#archive").classList.contains("committed"));
show([verdict],{active:false,delivery:{verified:true,counts:{sft:1}}});
$("#replay").click();
assert.ok($("#archive").classList.contains("filing"));
assert.ok($("#result").classList.contains("award"));
$(".play").click();
$(".controls button:last-child").click();
assert.equal($(".thought").textContent, "核对表头");

// The monitor hides its sidebar, so the actual animated nodes must be in the header.
const compact={monitor:true,active:false,stages:[{id:"review",name:"评审",status:"completed"}]};
show([verdict],compact);
assert.equal(window.getComputedStyle($("aside")).display,"none");
assert.equal($("header #reviewLink #grade").textContent,"B");
assert.equal($("header #replay span").textContent,"重播结算");
assert.notEqual(window.getComputedStyle($("#replay")).display,"none");
assert.ok($("header #result.award"));
assert.ok(!$("header #archive").classList.contains("committed"));
assert.ok($("#stageList #steps .completed"));
show([verdict],{...compact,delivery:{verified:false,counts:{sft:1}}});
$("#replay").click();
assert.equal($("#stored").textContent,"清单未核实");
assert.equal($("#archive.filing"),null);
const packed={...compact,delivery:{verified:true,partial:true,counts:{sft:2,multiturn:1}}};
show([verdict],packed);
assert.equal($("header #archive.committed.filing #stored").textContent,"部分入库 · 3 条");
$("#tabs button:nth-child(3)").click();
$("#replay").click();
assert.equal($("#tabs [aria-selected=true]").textContent,"工具");
assert.ok($("#result.award") && $("#archive.filing.afterGrade"));
$("#reviewLink").click();
assert.equal($("#tabs [aria-selected=true]").textContent,"全部");
assert.ok($("article[data-kind=verdict]"));
show([{...row,status:"completed"}],packed);
assert.ok($("#reviewLink").hidden);
$("#replay").click();
assert.equal($("#result.award"),null);
assert.ok($("#archive.filing:not(.afterGrade)"));
show([{...verdict,review_decision:"not_assessed",grade:"",score:null}],
  {...compact,delivery:{verified:true,counts:{sft:0}}});
assert.ok($("#result").hidden && $("#replay").hidden);
assert.equal($("#stored").textContent,"本次无入库");
assert.equal($("#archive.filing"),null);
show([verdict],{active:false});
assert.ok($("aside #result") && $("aside #archive") && $("aside #steps"));
show([verdict],{...compact,language:"en"});
assert.equal($("#stats").textContent,"1 call");
show([verdict],{...compact,language:"en",calls:2});
assert.equal($("#stats").textContent,"2 calls");
assert.equal(outgoing.filter(x=>x.type==="streamlit:setComponentValue").length,0);
window.close();
console.log("Live channels, recorded review, replay and package receipt passed.");
