// Exercise the shipped iframe, including tool-only reviews and a late delta poll.
import assert from "node:assert/strict";
import fs from "node:fs";
import {JSDOM} from "jsdom";

const base = new URL("../lib/components/workflow_conversation/", import.meta.url);
const read = name => fs.readFileSync(new URL(name, base), "utf8");
const {window} = new JSDOM(read("index.html"), {runScripts:"outside-only",pretendToBeVisual:true});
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
stream(0,32,"核对");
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
assert.equal(outgoing.filter(x=>x.type==="streamlit:setComponentValue").length,0);
window.close();
console.log("Live channels, recorded review, replay and package receipt passed.");
