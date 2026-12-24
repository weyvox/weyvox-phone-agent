// The frame around the pages, and the connection to the program.

import { callPage, callsPage } from "./calls.js"
import { chatPage } from "./chat.js"
import { connectionsPage } from "./connections.js"
import { finished, settingsPage } from "./settings.js"
import { language, t } from "./texts.js"
import { api, brand, clock, h, icon, run, who } from "./ui.js"
import { hush } from "./voices.js"

const PAGES = [
  ["chat", t("Chat"), "chat", chatPage],
  ["calls", t("Calls"), "phone", callsPage],
  ["connections", t("Connections"), "plug", connectionsPage],
  ["settings", t("Settings"), "settings", settingsPage],
]

const app = { redraw: () => page?.redraw?.() }
let page = null
let at = {} // the page that is open: its name, and the call it shows

const menu = h("nav", { "aria-label": t("Pages") })
const status = h("div", { class: "status" })
const now = h("div", { class: "now", hidden: true })
const place = h("main", { class: "main" })
const gone = h("div", { class: "gone", role: "alert" }, h("h1", null, t("The program is not running")), h("p", { class: "mute" }, t("Start it again, and this page comes back by itself.")))

function address() {
  const [name, id] = location.hash.replace(/^#\//, "").split("/")
  return { name: PAGES.some(([key]) => key === name) ? name : finished(app.setup) ? "chat" : "settings", id: Number(id) || null }
}

function show() {
  at = address()
  document.querySelectorAll("dialog").forEach((dialog) => dialog.remove())
  hush()
  const before = page?.node
  page = at.name === "calls" && at.id ? callPage(app, at.id) : PAGES.find(([key]) => key === at.name)[3](app)
  if (before) before.replaceWith(page.node)
  else place.append(now, page.node)
  drawFrame()
}

function drawFrame() {
  menu.replaceChildren(...PAGES.map(([key, title, mark]) => h("a", { href: `#/${key}`, "aria-current": key === at.name && "page" }, icon(mark), title)))
  const { online, number, problem } = app.line
  const words = !online ? t("Line is off") : !finished(app.setup) ? t("Line is working") : app.profile.answer_calls ? t("Answering calls") : t("Not answering calls")
  status.replaceChildren(h("p", null, h("span", { class: `dot${online ? " on" : ""}` }), words), h("p", null, online ? number : problem))
  drawNow()
}

// The call that is going on, above every page but its own: a click opens it, with what is being said.
function drawNow() {
  const call = app.live
  now.hidden = !call || (at.name === "calls" && at.id === call.id)
  document.title = call ? `${who(call)}: ${call.state === "ringing" ? t("ringing") : t("on the phone")}` : "Weyvox Phone Agent"
  if (!call) return
  const length = h("span", { class: "number" })
  const count = () => (length.textContent = call.answered_at ? clock(Date.now() / 1000 - call.answered_at) : call.incoming ? t("is calling") : t("ringing"))
  count()
  clearInterval(drawNow.timer)
  drawNow.timer = setInterval(count, 1000)
  now.replaceChildren(
    h("a", { href: `#/calls/${call.id}` }, h("span", { class: "mark" }, icon(call.incoming ? "incoming" : "outgoing")), h("strong", null, who(call)), length),
    h("button", { class: "danger round", "aria-label": t("Hang up"), onclick: (event) => run(event.currentTarget, () => api("POST", "/api/hang-up", {})) }, icon("end")),
  )
}

const handlers = {
  setup: (data) => (app.setup = data),
  profile: (data) => (app.profile = data),
  line: (data) => (app.line = data),
  language: (data) => data !== language && location.reload(),
  thinking: (data) => (app.thinking = data),
  chat_cleared: () => (app.chat = []),
  chat(data) {
    const at = app.chat.findIndex((item) => item.id === data.id)
    if (at < 0) app.chat.push(data)
    else app.chat[at] = data
  },
  call(data) {
    app.live = data.state === "ended" ? null : data
  },
  words(data) {
    if (app.live?.id === data.call_id) app.live.lines[data.index] = data // also while another page is open
  },
}

function connect() {
  const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/events`)
  const early = []
  let ready = false
  socket.onopen = async () => {
    const state = await api("GET", "/api/state")
    if (app.version && app.version !== state.version) return location.reload()
    Object.assign(app, state, { live: state.call })
    gone.remove()
    if (!place.isConnected)
      document.getElementById("app").append(
        h("div", { class: "frame" }, h("aside", { class: "side" }, brand(app), menu, status), place),
      )
    show()
    ready = true
    early.forEach(take)
  }
  const take = ({ type, data }) => {
    handlers[type]?.(data)
    if (type === "setup" || type === "line" || type === "profile" || type === "call") drawFrame()
    page.event(type, data)
  }
  socket.onmessage = ({ data }) => {
    const event = JSON.parse(data)
    if (ready) take(event)
    else early.push(event)
  }
  socket.onclose = () => {
    if (app.version) document.body.append(gone)
    setTimeout(connect, 1500)
  }
}

addEventListener("hashchange", () => app.setup && show())
connect()
