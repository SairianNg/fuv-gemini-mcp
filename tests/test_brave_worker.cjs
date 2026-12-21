// Exercise the injected function against a synthetic Project UI, without a signed-in browser.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")
const path = require("node:path")
const hook = {addListener() {}}
const origin = "https://vertexaisearch.cloud.google"
const route = "/home/cid/test/r/project/123"
const location = {origin, pathname:route + "/knowledge"}
const visible = {getClientRects:() => [1], getAttribute:() => null}
const tab = {...visible, innerText:"New chat", click() { location.pathname = route }}
const send = {...visible, innerText:"Send", click() { location.pathname = route + "/session/456" }}
const editor = {...visible, textContent:"", querySelector:() => null, focus() {}}
editor.cloneNode = () => ({...editor, querySelectorAll:() => []})
const document = {
  querySelectorAll(selector) {
    if (selector === "*") return []
    return selector.startsWith("textarea") ? [editor] : [tab,send]
  },
  execCommand(cmd, ui, text) { editor.textContent = text; return true },
}
const ctx = vm.createContext({
  location, document, URL, HTMLTextAreaElement: class {}, getComputedStyle:() => ({visibility:"visible"}),
  chrome:{runtime:{onInstalled:hook,onStartup:hook}, action:{onClicked:hook}, alarms:{onAlarm:hook}},
})
vm.runInContext(fs.readFileSync(path.join(__dirname,"../brave-extension/worker.js"),"utf8"), ctx)
const step = stage => ctx.interact(origin + route, stage)
const source = origin + route
assert.equal(ctx.composerURL(source,[{url:source+"/session/4?csesidx=42&unused=x"}]),source+"?csesidx=42")
assert.equal(ctx.composerURL(source,[{url:source.replace("/test/", "/other/")+"?csesidx=42"}]),source)
assert.throws(() => ctx.composerURL(source,[{url:source+"?csesidx=1"},{url:source+"?csesidx=2"}]))
assert.equal(step("compose"), "wait")
location.pathname = route
editor.textContent = "existing draft"
assert.equal(step("compose"), "check-input")
assert.equal(step("check-input"), "draft")
assert.equal(editor.textContent, "existing draft")
for (const label of ["Ask in test", "Ask in Example Project"]) {
  editor.textContent = label
  editor.focus = () => { editor.textContent = label }
  editor.cloneNode = () => {
    const copy = {...editor}
    copy.querySelectorAll = selector => selector.includes("placeholder") ? [{
      textContent:label, matches:() => true, querySelector:() => null,
      remove() { copy.textContent = copy.textContent.replace(label,"") },
    }] : []
    return copy
  }
  assert.equal(step("compose"), "check-input")
  assert.equal(step("check-input"), "submit")
}
assert.equal(editor.textContent, "Reply only OK.")
assert.equal(step("submit"), "sent")
assert.equal(step("sent"), origin + route + "/session/456")
assert.equal(step("compose"), "existing")
location.pathname = route.replace("123","234") + "/session/456"
assert.equal(step("sent"), "outside")
console.log("PASS: new chat, draft protection, fixed greeting, session capture and project isolation")
