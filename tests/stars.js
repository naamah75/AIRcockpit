const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const stars = vm.runInNewContext(fs.readFileSync("airbridge/dashboard_ui/stars.js", "utf8") + "\npreviewStars");
function field(sigma, intensity = 140) {
  const img = new Uint8Array(160 * 160).fill(20);
  for (const x0 of [24,64,104]) for (const y0 of [24,64,104]) {
    for (let y=-9; y<=9; y++) for (let x=-9; x<=9; x++) {
      img[(y0+y)*160+x0+x] += Math.round(intensity * Math.exp(-(x*x+y*y)/(2*sigma*sigma)));
    }
  }
  return stars(img, 160, 160);
}
assert.equal(field(1,0), null);
assert.equal(field(.1), null);
assert.equal(field(1,235), null);
assert.equal(field(1.3).count, 9);
assert.ok(Math.abs(field(1.3).hfd - 2.355*1.3) < .5);
assert.ok(field(2).hfd > field(1.3).hfd);
console.log("Synthetic preview tests passed");
