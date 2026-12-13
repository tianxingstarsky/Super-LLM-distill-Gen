// Night Crossing. The animated SVG and the film use the same periodic transforms.
"use strict";
const fs = require("node:fs/promises");
const path = require("node:path");
const { parseArgs } = require("node:util");
const W = 1440, H = 810, SECONDS = 12;
const span = 400, spansPerLoop = 10, turnsPerSpan = 4;
const travel = span * spansPerLoop;
const radius = span / (Math.PI * 2 * turnsPerSpan);
const round = n => Number(n.toFixed(4));
const many = (n, draw) => Array.from({ length: n }, (_, i) => draw(i)).join("");
const use = (id, x, y = 0) => `<use xlink:href="#${id}" x="${x}" y="${y}"/>`;
const gradient = (name, stops, radial = false, horizontal = false) => {
  const kind = radial ? "radialGradient" : "linearGradient";
  const axis = radial || horizontal ? "" : ' x1="0" y1="0" x2="0" y2="1"';
  return `<${kind} id="${name}"${axis}>${stops.map(([at, color, opacity = 1]) =>
    `<stop offset="${at}" stop-color="#${color}" stop-opacity="${opacity}"/>`).join("")}</${kind}>`;
};

function sunset() {
  return [
    gradient("air", [[0,"081633"],[.32,"224577"],[.65,"86759f"],[.82,"e09896"],[1,"ffc780"]]),
    gradient("haze", [[0,"fff3bd",.75],[.43,"ffce9c",.29],[1,"ffb196",0]], true),
    gradient("moon", [[0,"fffbe1"],[1,"ffdaa0"]]),
    gradient("sea", [[0,"7974a2"],[.18,"37537e"],[.58,"163762"],[1,"061a36"]]),
    gradient("glass", [[0,"e17155"],[.32,"ffd28c"],[1,"ffbd67"]]),
    gradient("cream", [[0,"fff4c6"],[.7,"ebd7b3"],[1,"adaac2"]]),
    gradient("paint", [[0,"228487"],[.28,"126372"],[1,"14334e"]]),
    gradient("flare", [[0,"fffdd8"],[.18,"ffc364",.8],[1,"ff9d68",0]],true),
    gradient("lamp", [[0,"ffe6a7",.72],[1,"ffca93",0]],false,true),
    gradient("pier", [[0,"2f3659"],[1,"0e2441"]]),
  ].join("");
}

function scene(phase = 0, animate = false, width = W) {
  // Reset once per picture so stars and window seats stay in the same places.
  let seed = 731;
  const rand = n => Math.floor(((seed = (1664525 * seed + 1013904223) >>> 0) / 4294967296) * n);
  const defs = [sunset()];
  function move(id, type, from, to, body) {
    const value = round(from + (to - from) * phase);
    const attr = 'attributeName="transform" type="' + type + '"';
    const tags = animate ? `<animateTransform ${attr} from="${from}" to="${to}" dur="${SECONDS}s" repeatCount="indefinite"/>` : "";
    return `<g id="${id}" transform="${type}(${value})">${tags}${body}</g>\n`;
  }
  function belt(id, period, repeats, drawing) {
    defs.push(`<g id="${id}-tile">${drawing}</g>`);
    // One copy before and two beyond the viewport accommodate overhanging scenery.
    const copies = many(Math.ceil(W / period) + repeats + 3, i => use(id + "-tile", (i - 1) * period));
    return move(id, "translate", 0, -period * repeats, copies);
  }

  const stars = many(102, i => {
    const x = rand(W), y = 8 + rand(266);
    if (i % 16 === 0) return `<path d="M${x} ${y}l1-6 1 6 5 1-5 1-1 7-1-7-5-1Z"/>`;
    return `<circle cx="${x}" cy="${y}" r="${.55 + rand(10) / 10}" opacity="0.${3 + rand(7)}"/>`;
  });
  const sky = `
<rect width="1440" height="470" fill="url(#air)"/>
<g fill="#fff3db">${stars}</g>
<circle cx="355" cy="194" r="274" fill="url(#haze)"/>
<circle cx="355" cy="194" r="106" fill="url(#moon)"/>
<g fill="#ffe0b7" opacity=".27">
<path d="M0 128L166 132 0 134ZM35 142L274 146 106 146ZM586 89L1120 85 914 90ZM781 102L1042 98 975 102ZM1208 220L1440 217V222Z"/>
</g>`;
  const cloud = belt("cirrus", 520, 1, `
<path fill="#ffc2a8" opacity=".52" d="M0 233L86 231 126 224 157 225 174 221 214 224 233 228 265 228 304 234ZM65 241L228 237 274 242Z"/>
<path fill="#fec7b5" opacity=".45" d="M284 274L356 267 371 263 387 264 419 253 455 259 478 268 517 275ZM391 282L500 279 461 284Z"/>
<path fill="#bd9bbb" opacity=".4" d="M238 171L308 170 360 164 382 168 433 169 447 172Z"/>`);
  const peaks = belt("ridges", 760, 1, `
<path fill="#555787" d="M0 384L81 376 167 343 200 344 260 315 285 328 352 347 434 371 504 380 574 368 647 350 693 370 760 384V467H0Z"/>
<path fill="#a187aa" d="M140 354L260 315 301 332 259 327 224 339 212 339 174 351ZM578 367L648 350 693 370 645 357Z"/>
<path fill="#3c4778" d="M0 417L70 375 104 372 189 390 246 404 294 398 395 358 432 354 455 349 521 374 578 390 664 408 723 407 760 417V464H0Z"/>`);
  const town = many(44, i => {
    const x = i * 33, h = 5 + rand(25), y = 434 - h;
    return `<path fill="#242f59" d="M${x} 447V${y}l13 -7 14 7V447Z"/>
     <path fill="#ffd594" opacity="0.${4+rand(6)}" d="M${x+5} ${y+4}h4v4h-4ZM${x+13} ${y+4}h7v4h-7Z"/>`;
  });
  const headland = belt("headland", 1440, 1, `
    ${town}
    <g transform="translate(1217 355)">
      <circle cy="-81" r="74" fill="url(#flare)" opacity=".65"/>
      <path fill="#29395f" d="M-21 38L-11-62H11L23 38Z"/>
      <path fill="#f4cbab" d="M-20 37L-10-62H-1L-4 37Z"/>
      <path fill="#d85d57" d="M-18 9L-15-20H13L16 9ZM-13-38L-11-60H9L12-38Z"/>
      <path fill="#172849" d="M-20-68H20V-62H-20ZM-14-68V-93H14V-68ZM-21-93L0-106 21-93ZM-2-105V-117H2V-105Z"/>
      <path fill="#fff5bc" d="M-11-87H-2V-71H-11ZM1-87H10V-71H1Z"/>
      <path fill="#1b2b4a" d="M25 28V-5L52-18 82-5V28Z"/>
      <path fill="#ffcb72" d="M32 12V2H41V12ZM54 12V2H63V12Z"/>
    </g>
    <path fill="#15284e" d="M0 424L126 437 224 416 275 417 314 403 379 419 406 426 603 435 760 424 884 435 961 426 1104 379 1176 383 1204 364 1250 367 1331 393 1397 407 1440 424V458H0Z"/>
    <path fill="#18284c" d="M1058 395L1074 334 1086 375 1100 322 1112 355 1120 345 1127 382 1142 320 1162 400Z"/>
    <path fill="#9b7490" d="M956 427L1116 378 1140 387 1088 393 1072 404ZM1280 383L1439 423 1337 404Z"/>
  `);
  const water = `<rect y="454" width="1440" height="356" fill="url(#sea)"/>`;
  const tides = belt("water", 1010, 2, many(115, () => {
    const x = rand(1010), y = 456 + rand(352), size = rand(116) + 12;
    return `<path fill="#9fc7ec" opacity=".${1+rand(3)}" d="M${x} ${y}l${size} -1 -${rand(size)} 3Z"/>`;
  }));
  const silver = many(70, i => {
    const spread = 42 + 2 * i, x = 355 + rand(spread * 2) - spread, y = 455 + 5 * i;
    return `<path fill="#fbbfa6" opacity=".${1+rand(5)}" d="M${x} ${y}l${rand(spread)+19} 0 -${rand(spread)+11} 3Z"/>`;
  });
  const arches = belt("bridge", span, spansPerLoop, `
    <path fill="url(#pier)" fill-rule="evenodd" d="M0 546H400V696H358V684C358 546 42 546 42 684V696H0Z"/>
    <path fill="#101f40" d="M0 551H400V567H0ZM0 692H38L94 713 0 710ZM359 692H400V713L317 703Z"/>
    <path fill="#1a2549" d="M15 560H385V691H368V682C368 530 32 530 32 682V691H15Z"/>
    <path fill="#69536c" d="M42 669C56 530 344 530 358 669C343 546 57 546 42 669Z"/>
    <path fill="#273253" d="M0 701H78L24 706 75 711 0 717ZM400 698H354L380 706 346 717H400Z"/>
    <path fill="#12213f" opacity=".5" d="M0 720L59 724 20 729 74 733 17 740 54 747 0 752ZM400 720H343L389 726 329 737 393 741 365 752H400Z"/>
    <path fill="#61aac0" d="M12 711H89L36 713ZM320 698H382L368 700Z"/>
    <rect y="540" width="400" height="19" fill="#101d38"/>
    <rect y="540" width="400" height="3" fill="#ffab75"/>
    <path stroke="#834f67" stroke-width="2" d="M0 550H400"/>
    ${many(10,i=>`<path fill="#304665" d="M${i*40} 547h19v8h-19Z"/>`)}
  `);
  const cars = [];
  function bogie(x) {
    const wheels = [-28, 28].map(offset => {
      const hub = `<circle r="${radius}" fill="#0a172a" stroke="#715563" stroke-width="2"/>
        <circle r="11" fill="#314262"/>
        <path stroke="#101c38" stroke-width="3" d="M-10 0H10M0-10V10"/>
        <circle r="4" fill="#bc7359"/>`;
      return `<g transform="translate(${x+offset} ${round(540-radius)})">${move("axle-"+(x+offset), "rotate", 0,
        360 * spansPerLoop * turnsPerSpan, hub)}</g>`;
    }).join("");
    return wheels + `<path fill="#12203b" d="M${x-54} 510h108l-11 10h-86Z"/>`;
  }
  function pane(x, occupant) {
    const seats = {
      window: `<path fill="#704657" d="M8 43V33Q11 25 21 24L20 22Q14 14 19 9Q27 4 31 12L33 19 29 20 28 25Q38 28 42 43Z"/>
        <path fill="#482e49" d="M7 43V29L19 32 22 43Z"/>`,
      reader: `<path fill="#684258" d="M6 43Q7 21 19 24C10 15 25 5 30 17L28 24 23 25 28 35 36 33 39 43Z"/>
        <path fill="#4a3651" d="M5 43V22L11 24 17 43ZM37 41L30 32 37 33 43 26 40 37Z"/>`,
      pair: `<path fill="#6f4052" d="M5 43Q4 28 12 26C3 13 21 9 22 21L21 25 18 26Q26 32 25 43ZM51 43Q54 31 47 26C53 7 34 8 35 21L34 24 39 26Q29 31 29 43Z"/>
        <path fill="#462f48" d="M5 26L8 27 13 43H5ZM52 26L48 28 44 43H52Z"/>`,
      nap: `<path fill="#805360" d="M50 43L49 31Q45 28 42 29C48 17 33 11 29 23L27 25 32 30 25 33 19 43Z"/>
        <path fill="#482e49" d="M51 43V22L46 25 39 43Z"/>`,
    }[occupant] || "";
    return `<g transform="translate(${x} 410)">
      <rect width="59" height="47" rx="6" fill="#304260"/>
      <rect x="3" y="3" width="53" height="41" rx="4" fill="url(#glass)"/>
      ${seats}
      <path fill="#ffeeb4" d="M8 6H47V9H8Z"/>
      <path stroke="#d78e78" opacity=".8" stroke-width="2" d="M47 3V43"/>
      <path fill="#fffbd0" opacity=".26" d="M40 4L23 43H31L49 4Z"/>
    </g>`;
  }
  function door(x) {
    return `<g transform="translate(${x} 400)">
        <rect width="57" height="111" rx="4" fill="#153953"/>
        <rect x="2" y="2" width="53" height="106" fill="#1b5966"/>
        <path d="M3 4H54V62H3Z" fill="#c7b8a8"/>
        <rect x="8" y="10" width="41" height="46" rx="3" fill="#20334b"/>
        <rect x="12" y="14" width="33" height="38" rx="2" fill="url(#glass)"/>
        <path d="M3 64H54V71H3ZM3 104H54V107H3Z" fill="#db6f48"/>
        <path d="M29 4V106" stroke="#34324a" stroke-width="2"/>
    </g>`;
  }
  for (const origin of [-488, 38]) {
    cars.push(bogie(origin+78),bogie(origin+429),`
    <g transform="translate(${origin})">
      <rect x="502" y="398" width="32" height="109" fill="#131e34"/>
      <path fill="#475373" d="M512 402h4v101h-4ZM519 402h4v101h-4Z"/>
      <rect y="389" width="510" height="126" rx="8" fill="url(#paint)"/>
      <path fill="#111f3b" d="M0 390L17 378H494L510 390ZM145 372H267V379H145ZM350 371H414V381H350Z"/>
      <path fill="url(#cream)" d="M0 393H510V465H0Z"/>
      <path fill="#e66d42" d="M0 463H510V472H0Z"/>
      <path fill="#80b8b1" d="M0 477H510V479H0Z"/>
      <path fill="#15243d" d="M0 510H510V515H385V531H200V516H110V529H59V516H0Z"/>
      ${door(10)}${door(442)}
      ${["","pair","","nap",""].map((person,i)=>pane(82+i*71,person)).join("")}
      <path stroke="#152441" stroke-width="4" d="M229 376L189 352 234 326M211 326H256" fill="none"/>
      <path stroke="#c67b6e" stroke-width="2" d="M190 354L218 372" fill="none"/>
      <path fill="#e19365" d="M0 391H510V395H0Z"/>
      <path stroke="#447882" stroke-width="2" d="M75 496H431M75 501H431"/>
    </g>`);
  }
  const cabin = `
    ${bogie(643)}${bogie(1010)}
    <path fill="#16223b" d="M564 387Q577 375 595 376H929C998 376 1039 419 1082 444L1154 465Q1178 480 1174 505L1150 521H1060L1040 512H681L644 519H564Z"/>
    <path fill="#59677f" d="M577 384L599 364H768L791 380H925Q967 379 1012 401L936 391 663 392Z"/>
    <path fill="#ff9766" d="M598 365H762L780 376H586Z"/>
    <path fill="#20314b" d="M625 368H739L746 373H619Z"/>
    <path fill="#192443" d="M780 523L771 512H945L939 531H750V523Z"/>
    <path fill="url(#paint)" d="M565 392H932Q975 392 1004 411L1059 449 1162 464Q1174 472 1173 502L1156 511H565Z"/>
    <path fill="url(#cream)" d="M565 392H951Q971 392 991 405L1061 449 1163 463 1173 475Q998 465 955 464H565Z"/>
    <path fill="#ff9b62" d="M565 390H958L980 397H565Z"/>
    <path fill="#122741" d="M934 402H979L1045 445 981 437 950 420Z"/>
    <path fill="#648894" d="M956 403H973L1035 442 1013 439Z"/>
    <path fill="#f9aa69" d="M982 403L1069 444 1157 461 1056 448Z"/>
    <path fill="#13435a" d="M1060 452L1133 462 1050 458Z"/>
    <path fill="#f27848" d="M565 463H955L1169 474 1173 483 944 473H565Z"/>
    <path fill="#e6b58e" d="M565 477H935L1172 487 1171 489 940 480H565Z"/>
    <path fill="#dc6039" d="M1071 507L1174 500V508L1151 519H1055Z"/>
    <path fill="#384765" d="M1053 521L1148 517 1164 536H1081Z"/>
    <path fill="#101d35" d="M1121 522H1166L1176 529H1124Z"/>
    ${door(579)}
    ${["reader","","nap","window"].map((person,i)=>pane(651+i*71,person)).join("")}
    ${many(14,i=>`<path fill="#092d43" d="M${661+7*i} 486h3v16h-3Z"/>`)}
    <path fill="#d9c29e" d="M814 491H851L860 484 869 491H907L887 497H869L860 504 851 497H834Z"/>
    <path fill="#f0824e" d="M854 494L860 489 866 494 860 499Z"/>
    <path fill="#39717b" d="M923 498H1050L1101 493 1089 499 1001 502Z"/>
    <path fill="url(#lamp)" d="M1162 473L1440 441V529L1160 488Z"/>
    <circle cx="1166" cy="482" r="56" fill="url(#flare)" opacity=".65"/>
    <circle cx="1168" cy="481" r="9" fill="#fffcdd"/>
    <path fill="#ffe8ae" d="M1106 481H1295L1167 483Z"/>
  `;
  const wires = belt("catenary", 800, travel/800, `
    <path d="M0 288Q400 330 800 288M0 324H800" stroke="#182340" fill="none" stroke-width="2"/>
    <path d="M200 304V324M400 309V324M600 304V324" stroke="#2e3454" stroke-width="1"/>
    <path d="M-11 539L-8 274H0L4 539ZM-38 286H68V292H-38ZM-24 322H42V327H-24Z" fill="#132340"/>
    <path d="M0 321L54 288M0 365L36 324" stroke="#132340" stroke-width="3"/>
    <path d="M-14 277H3V282H-14ZM47 288H58V312H47Z" fill="#303852"/>
  `);
  const posts = belt("rails", 100, travel/100, `<path d="M0 563V525H4V563M0 525H100V527H0Z" fill="#09172d"/>`);
  const shore = belt("nearshore", 1700, 4, `
    <path fill="#0c213b" d="M0 725L133 729 223 747 293 774 466 792 638 785 693 746 840 744 923 778 1018 787 1248 771 1468 729 1590 722 1700 725V810H0Z"/>
    <path fill="#08132b" d="M0 740L133 735 269 781 602 806 768 755 913 802 1203 787 1418 748 1700 740V810H0Z"/>
    ${many(34,i=>{
      const x=40+rand(130),y=620+rand(112),bend=rand(120)-60;
      return `<path d="M${x} 764Q${x} ${y+24} ${x+bend} ${y}Q${x+9} ${y+28} ${x+13} 767Z" fill="#08132b"/>`;
    })}
    ${many(5,i=>`<g transform="translate(${1385+66*i} ${598+rand(139)})">
        <path fill="#08152d" d="M0 0L13 49 5 45 25 77 16 74 38 121 23 110 54 166H-60L-26 108-40 114-14 66-23 73Z"/>
        <path d="M0 2V181" stroke="#08152d" stroke-width="5"/>
    </g>`)}
  `);
  return `<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="${width}" height="${width*H/W}" viewBox="0 0 ${W} ${H}">
<title>渡夜 · 跨海列车</title>
<desc>跟随夜车穿过月光下的海湾，远岸灯塔向后掠过，近岸松林滑出镜头。</desc>
<defs>${defs.join("\n")}</defs>
${sky}${cloud}${peaks}${headland}${water}${tides}${silver}
${arches}<g id="express">${cars.join("")}${cabin}</g>${wires}${posts}${shore}
</svg>\n`.replace(/[ \t]+$/gm,"");
}

async function main() {
  const {values} = parseArgs({options:{
    output:{type:"string"}, fps:{type:"string"}, width:{type:"string",default:"1440"},
    "svg-frames":{type:"boolean"},
  }});
  const width = Number(values.width), fps = Number(values.fps ?? 0);
  if (!values.output || !Number.isInteger(width) || width%32 || width<320 || width>3840 ||
      !Number.isInteger(fps) || (values.fps && (fps<1 || fps>60)) || (values["svg-frames"] && !fps)) {
    throw new Error("Use --output <directory> [--width 1440] [--fps 30 [--svg-frames]]. Width must be a multiple of 32.");
  }
  const out = values.output;
  await fs.mkdir(out, {recursive:true});
  await fs.writeFile(path.join(out,"night-crossing.svg"),scene(0,true,width));
  const sharp = require("sharp");
  sharp.concurrency(2);
  const png = svg => sharp(Buffer.from(svg)).png().toBuffer();
  const first = await png(scene(0,false,width));
  const last = await png(scene(1,false,width));
  await fs.writeFile(path.join(out,"night-crossing.png"),first);
  if (!first.equals(last)) throw new Error("Loop seam mismatch. Check layer periods and wheel turns.");
  console.log("Identical PNG at 0 and", SECONDS, "seconds");
  for (const second of [SECONDS/4, SECONDS/2, SECONDS*3/4]) {
    await fs.writeFile(path.join(out,"phase-"+second+".png"),await png(scene(second/SECONDS,false,width)));
  }
  if (fps) {
    const dir = path.join(out,"frames");
    await fs.mkdir(dir, {recursive:true});
    for (let i=0;i<SECONDS*fps;i++) {
      const base = path.join(dir,String(i).padStart(4,"0"));
      const svg = scene(i/(SECONDS*fps),false,width);
      if (values["svg-frames"]) await fs.writeFile(base+".svg",svg);
      await fs.writeFile(base+".png", i ? await png(svg) : first);
    }
    console.log(SECONDS*fps,"frames rendered at",fps,"fps");
  }
}
module.exports = { scene };
if (require.main===module) main().catch(error=>{console.error(error);process.exitCode=1;});
