const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const {focusLog,focusSteps,focusBest} = vm.runInNewContext(
  fs.readFileSync("airbridge/dashboard_ui/stars.js", "utf8") + "\n({focusLog,focusSteps,focusBest})");
const runs = focusLog([
  "2026/12/20 18:33:05 [AutoFocus|Begin]: AF",
  "Find Focus Star: star HFD 1.0 , EAF position 3000",
  "Calculate V-Curve: star HFD 5,0 , EAF position 3100",
  "Calculate V-Curve: star HFD 2.1 , EAF position 3050",
  "Find Focus Point: star HFD 2.0 , EAF position 3055",
  "[AutoFocus|End]: Auto focus succeeded",
  "[AutoFocus|Begin]: AF",
  "Find Focus Star: star HFD 0.0 , EAF position 3080",
  "[AutoFocus|End]: Auto focus failed"
].join("\r\n"));
assert.equal(runs.length,2);
assert.equal(runs[0].status,"Fallito");
assert.equal(runs[0].skipped,1);
assert.equal(focusBest(runs[0]),null);
assert.equal(runs[1].status,"Riuscito");
assert.equal(runs[1].points[1].value,5);
assert.equal(focusBest(runs[1]).pos,3055);
assert.throws(()=>focusLog("not an autofocus log"));
const step = {step:1, focuser:321, score:3, metric:"sharpness", higher_is_better:true};
const other = {...step,step:2, focuser:322,score:7};
assert.equal(focusBest(focusSteps([step,other])[0]).pos,322);
assert.equal(focusBest(focusSteps([step,{...other,rejected:true}])[0]).pos,321);
assert.equal(focusBest(focusSteps([{step:1,focuser:333,star_width_px:2.2}])[0]).value,2.2);
assert.throws(()=>focusSteps([step,step]));
assert.throws(()=>focusSteps([step,{...other,unit:"px"}]));
assert.throws(()=>focusSteps([{...step,focuser:null}]));
assert.throws(()=>focusSteps([{...step,score:Infinity}]));
console.log("Focus imports passed");
