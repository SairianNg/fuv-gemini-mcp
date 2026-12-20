const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
async function report(id, stage) {
  const reply = await api("progress", {id, result:stage})
  if (!reply.accepted) throw new Error("Provider đã kết thúc yêu cầu này.")
}
const base = "http://127.0.0.1:8799/brave/"
let running = false

async function api(route, body) {
  const response = await fetch(base + route, {
    method: "POST", headers: {"Content-Type":"application/json", "X-FUV-Bridge":"1"},
    body: JSON.stringify(body), credentials: "omit", redirect: "error", cache: "no-store",
    signal: AbortSignal.timeout(23000),
  })
  if (!response.ok) throw new Error("Provider HTTP " + response.status)
  return response.json()
}

// Runs only in the dedicated tab created by this extension. Never read chat transcripts.
function interact(project, stage) {
  const current = location.origin + location.pathname.replace(/\/$/, "")
  if (current !== project && !current.startsWith(project + "/")) return "outside"
  if (/\/session\/\d+$/.test(current)) return stage === "sent" ? current : "existing"
  if (stage === "sent") return "wait"
  const roots = [document]
  for (const root of roots) {
    for (const el of root.querySelectorAll("*")) if (el.shadowRoot) roots.push(el.shadowRoot)
  }
  const elements = selector => roots.flatMap(root => [...root.querySelectorAll(selector)])
    .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden")
  const label = el => [el.getAttribute("aria-label"), el.title, el.innerText]
    .filter(Boolean).map(s => s.trim().replace(/\s+/g, " "))
  const controls = elements('button,a,[role="tab"],[role="button"],[role="link"]')
  if (current !== project) return "wait"
  const editors = elements('textarea:not([disabled]),[contenteditable="true"]')
  if (editors.length !== 1) return "wait"
  const editor = editors[0]
  const greeting = "Reply only OK."
  if (stage === "compose") {
    editor.focus()
    return "check-input"
  }
  // Inspect a copy. Gemini can render its hint and shield inside the rich editor.
  const copy = editor.cloneNode(true)
  for (const el of copy.querySelectorAll('style,script')) el.remove()
  for (const el of copy.querySelectorAll('[contenteditable="false"],[aria-hidden="true"],[class*="placeholder" i],[data-placeholder]')) {
    const hint = el.textContent.trim()
    const isHint = el.matches('[class*="placeholder" i],[data-placeholder],[aria-hidden="true"]') ||
      [editor.getAttribute("placeholder"), editor.getAttribute("aria-placeholder")].includes(hint)
    if (isHint && /^Ask in [^\r\n]+$/i.test(hint) && !el.querySelector('img,video,audio,canvas,[contenteditable="true"]')) el.remove()
    else if (el.matches('svg[aria-hidden="true"]') && !hint) el.remove()
  }
  const input = (editor.value ?? copy.textContent).replace(/[\u200B\uFEFF]/g, "").trim()
  if (copy.querySelector('img,video,audio,canvas,[contenteditable="false"]:not(:empty)')) return "embedded-draft"
  if (stage === "check-input") {
    if (input) return "draft"
    if (editor instanceof HTMLTextAreaElement) {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(editor, greeting)
      editor.dispatchEvent(new Event("input", {bubbles:true, composed:true}))
    } else if (!document.execCommand("insertText", false, greeting)) return "editor"
    return "submit"
  }
  if (input !== greeting) return "draft"
  const send = controls.filter(el => !el.disabled && el.getAttribute("aria-disabled") !== "true" &&
    label(el).some(s => /^(send|submit|send message|send prompt|gửi|gửi tin nhắn)(\s*\(enter\))?$/i.test(s)))
  if (send.length !== 1) return "wait"
  send[0].click()
  return "sent"
}

function composerURL(project, tabs) {
  const target = new URL(project)
  const sameProject = new Set()
  const sameTenant = new Set()
  const tenantPath = new URL(project).pathname.split("/r/")[0] + "/"
  for (const tab of tabs) {
    if (!tab.url) continue
    const page = new URL(tab.url)
    if (page.origin !== target.origin || !page.pathname.startsWith(tenantPath)) continue
    const index = page.searchParams.get("csesidx")
    if (!index || !/^\d+$/.test(index)) continue
    sameTenant.add(index)
    const path = target.pathname
    if (page.pathname === path || page.pathname.startsWith(path + "/")) sameProject.add(index)
  }
  const choices = sameProject.size ? sameProject : sameTenant
  if (choices.size === 1) target.searchParams.set("csesidx", [...choices][0])
  if (choices.size > 1) throw new Error("Có nhiều phiên FUV đang mở. Chỉ giữ tab Project thuộc tài khoản muốn dùng rồi thử lại.")
  return target.href
}

async function create(job) {
  if (!/^https:\/\/vertexaisearch\.cloud\.google\/home\/cid\/[A-Za-z0-9-]+\/r\/project\/\d+$/.test(job.project))
    throw new Error("Project URL không hợp lệ")
  await report(job.id, "open")
  const tabs = await chrome.tabs.query({url:"https://vertexaisearch.cloud.google/*"})
  const tab = await chrome.tabs.create({url:composerURL(job.project,tabs), active:false})
  let stage = "compose"
  let reported = ""
  let outsideSince = 0
  const deadline = Date.now() + 75000
  while (Date.now() < deadline) {
    await pause(700)
    if (reported !== stage) {
      await report(job.id, stage)
      reported = stage
    }
    const live = await chrome.tabs.get(tab.id)
    if (live.status !== "complete") continue
    const address = live.url?.split(/[?#]/)[0]
    if (!address?.startsWith(job.project + "/") && address !== job.project) {
      if (!outsideSince) outsideSince = Date.now()
      if (Date.now() - outsideSince < 15000) continue
      if (!address || address.includes("/initAuth/")) throw new Error("Brave đang ở bước chọn tài khoản. Mở tab Knowledge của Project bằng hồ sơ FUV rồi thử lại.")
      throw new Error("Tab chưa trở lại đúng Project tại bước " + stage + ". Mở tab Knowledge của Project rồi thử lại.")
    }
    outsideSince = 0
    const [row] = await chrome.scripting.executeScript({
      target:{tabId:tab.id}, injectImmediately:true, func:interact, args:[job.project,stage],
    })
    const value = row.result
    if (stage === "sent" && value?.startsWith(job.project + "/session/")) return {url:value, tab:tab.id}
    if (value === "embedded-draft") throw new Error("Ô soạn có thành phần nhúng. Đã dừng trước khi gửi.")
    if (value === "draft") throw new Error("Ô soạn vẫn chứa nội dung sau khi lấy nét. Đã giữ nguyên. Kiểm tra ô nhập trong tab Brave vừa mở.")
    if (["outside","existing","editor"].includes(value))
      throw new Error("Đã dừng tại bước " + stage + " (" + value + "). Kiểm tra tab Brave.")
    if (["compose","check-input","submit","sent"].includes(value)) stage = value
  }
  throw new Error("Hết thời gian tại bước " + stage + ". Kiểm tra tab Brave; có thể dùng FUV-LINK thủ công.")
}

async function badge(text, title) {
  await chrome.action.setBadgeText({text})
  await chrome.action.setTitle({title:"FUV Project Chats — " + title})
}

async function connect() {
  if (running) return
  running = true
  try {
    for (;;) {
      let job
      try {
        job = await api("poll", {})
      } catch (error) {
        await badge("OFF", "kết nối lại provider: " + error.message)
        await pause(3000)
        continue
      }
      await badge("ON", "đã kết nối")
      if (!job.id) continue
      await badge("…", "đang tạo chat")
      let created, result
      try {
        created = await create(job)
        result = created.url
      } catch (error) {
        result = String(error.message).slice(0,200)
      }
      const reply = await api("finish", {id:job.id, result})
      if (created && reply.accepted) {
        const live = await chrome.tabs.get(created.tab)
        if (!live.active && live.url?.split(/[?#]/)[0] === created.url) await chrome.tabs.remove(created.tab)
      }
    }
  } catch (error) {
    await badge("OFF", "kiểm tra provider: " + error.message)
  } finally {
    running = false
  }
}

function start() {
  chrome.alarms.create("reconnect", {periodInMinutes:1})
  void connect()
}
chrome.runtime.onInstalled.addListener(start)
chrome.runtime.onStartup.addListener(start)
chrome.action.onClicked.addListener(start)
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === "reconnect") void connect() })
