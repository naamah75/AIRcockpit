const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const code = fs.readFileSync("airbridge/dashboard_ui/i18n.js","utf8");
for (const language of ["it-IT","it-CH","en-US","en-GB","de-DE"]) {
  const italian = language.startsWith("it");
  const label = {data: "  Pianificazione "};
  const draft = {defaultValue: "Nuovo piano"};
  const document = {
    documentElement: {lang: "it"},
    createTreeWalker() { const nodes = [label]; return {nextNode: () => nodes.pop()}; },
    querySelectorAll: () => [],
    getElementById: id => id === "draft-name" ? draft : null,
  };
  const ctx = {document, navigator: {language}, NodeFilter: {SHOW_TEXT:4}};
  vm.runInNewContext(code, ctx);
  assert.equal(document.documentElement.lang, italian ? "it" : "en");
  assert.equal(label.data, italian ? "  Pianificazione " : "  Planning ");
  assert.equal(draft.defaultValue, italian ? "Nuovo piano" : "New plan");
  assert.equal(ctx.tr("EAF"), "EAF");
  assert.equal(ctx.readerStatus("disabled"), italian ? "Disattivato" : "Disabled");
  assert.equal(ctx.readerStatus("authentication_required"), italian ? "Autenticazione richiesta" : "Authentication required");
  assert.equal(ctx.readerStatus("partial"), italian ? "Letture parziali" : "Partial readings");
  assert.equal(ctx.readerStatus(), italian ? "Stato sconosciuto" : "Unknown status");
  assert.equal(ctx.tr(" fa"), italian ? " fa" : " ago");
  if (!italian) {
    assert.equal(ctx.translatedError("Riga 2: Il target deve avere un nome"), "Row 2: The target must have a name");
    assert.equal(ctx.translatedError("Telescopius ha restituito HTTP 403"), "Telescopius returned HTTP 403");
  }
}
console.log("Locale tests passed");
