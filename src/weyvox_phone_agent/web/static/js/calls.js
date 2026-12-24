// The calls: the list, one call, and the one that is going on now.

import { CallSound } from "./sound.js"
import { t } from "./texts.js"
import { api, ask, block, clock, day, dollars, ending, field, h, heading, icon, openWindow, run, time, toast, wentWrong, who } from "./ui.js"

export function newCall(app) {
  openWindow(t("New call"), (close) => {
    const number = field(t("Number"), h("input", { inputmode: "tel", autocomplete: "off" }))
    const task = field(t("What the agent should achieve"), h("textarea", { rows: "5" }))
    return [
      number,
      task,
      h(
        "div",
        { class: "row end" },
        h(
          "button",
          {
            type: "submit",
            class: "main-action",
            onclick: (event) =>
              run(event.currentTarget, async () => {
                await api("POST", "/api/calls", { number: number.value, task: task.value })
                close()
              }),
          },
          icon("phone"),
          t("Call"),
        ),
      ),
    ]
  })
}

export function callsPage(app) {
  const place = h("div", { class: "steps" })
  const words = field(t("Search"), h("input", { type: "search", oninput: () => (clearTimeout(timer), (timer = setTimeout(load, 200))) }))
  const clean = h("button", { class: "quiet remove", onclick: () => ask(t("Delete all calls?"), t("This cannot be undone."), t("Delete all"), () => api("DELETE", "/api/calls")) }, t("Delete all"))
  let timer
  let asked = 0

  async function load() {
    const mine = ++asked
    const { calls } = await api("GET", `/api/calls?q=${encodeURIComponent(words.value)}`)
    if (mine !== asked) return
    clean.hidden = !calls.length || Boolean(words.value)
    if (!calls.length) {
      place.replaceChildren(h("div", { class: "empty" }, h("h2", null, words.value ? t("Nothing found") : t("No calls yet"))))
      return
    }
    show(calls, true)
  }

  function show(calls, first) {
    if (first) place.replaceChildren()
    place.querySelector(".more")?.remove()
    let last = place.lastElementChild?.previousElementSibling?.textContent
    let list = place.lastElementChild
    for (const call of calls) {
      const today = day(call.started_at)
      if (today !== last) {
        list = h("ul", { class: "list" })
        place.append(heading(today), list)
        last = today
      }
      list.append(h("li", null, line(app, call)))
    }
    if (calls.length === 50)
      place.append(
        h("div", { class: "row more" }, h("button", { onclick: (event) => run(event.currentTarget, async () => show((await api("GET", `/api/calls?before=${calls.at(-1).id}&q=${encodeURIComponent(words.value)}`)).calls)) }, t("Show earlier calls"))),
      )
  }

  load().catch((error) => toast(error.message))
  return {
    node: h(
      "div",
      { class: "page" },
      h(
        "div",
        { class: "inner" },
        h("header", { class: "head" }, h("h1", null, t("Calls")), h("button", { class: "main-action", onclick: () => newCall(app) }, icon("phone"), t("New call"))),
        words,
        place,
        h("div", { class: "row end" }, clean),
      ),
    ),
    event(type, data) {
      if (type === "calls" || (type === "call" && data.state !== "talking")) load().catch(() => {})
    },
  }
}

function mark(call, bad) {
  const node = icon(call.incoming ? "incoming" : "outgoing")
  if (bad) node.classList.add("bad")
  return node
}

function line(app, call) {
  const live = app.live?.id === call.id
  const bad = !live && wentWrong(call)
  return h(
    "a",
    { class: "item", href: `#/calls/${call.id}` },
    mark(call, bad),
    h("div", { class: "body" }, h("p", null, h("strong", null, call.title || who(call))), h("p", { class: "mute" }, live ? t("Going on now") : call.title ? `${who(call)}${call.summary ? ` · ${call.summary}` : ""}` : call.detail || ending(call))),
    h("div", { class: "side-note number" }, h("div", null, time(call.started_at)), h("div", null, call.answered_at && call.ended_at ? clock(call.ended_at - call.answered_at) : bad ? ending(call) : "")),
  )
}

// The sound belongs to the call, not to the page: leaving the page does not cut anybody off.
let sound = null
let levels = [0, 0]

async function listen(app) {
  if (sound) return sound
  const opened = new CallSound(
    (now) => (levels = now),
    () => {
      if (sound === opened) sound = null
      levels = [0, 0]
      app.redraw()
    },
  )
  sound = opened
  try {
    await opened.start()
  } catch (error) {
    opened.stop()
    throw error
  }
  return opened
}

export function callPage(app, id) {
  const inner = h("div", { class: "inner" })
  const lines = h("ol", { class: "lines", "aria-live": "polite" })
  const node = h("div", { class: "page" }, inner)
  let call = app.live?.id === id ? app.live : null
  let shown = [] // the line elements

  const speaker = (item) => ({ agent: app.profile.name || t("Agent"), person: t("You") })[item.who] ?? (call.name || t("Other side"))

  function said(index, item) {
    const next = h("li", { class: item.who }, h("div", { class: "who" }, speaker(item), h("time", null, clock(item.at))), h("p", null, item.text))
    if (shown[index]) shown[index].replaceWith(next)
    else lines.append(next)
    shown[index] = next
  }

  function draw() {
    const live = call.state !== "ended"
    shown = []
    lines.replaceChildren()
    call.lines.forEach((item, index) => said(index, item))
    const bad = !live && wentWrong(call)
    const seconds = call.answered_at && call.ended_at ? clock(call.ended_at - call.answered_at) : ""
    inner.replaceChildren(
      ...[
        h("div", null, h("a", { class: "button", href: "#/calls" }, icon("back"), t("Calls"))),
        h(
          "div",
          { class: "person-line" },
          mark(call, bad),
          h(
            "div",
            null,
            h("h1", null, (!live && call.title) || who(call)),
            h("p", { class: "mute number" }, [(call.title && !live ? who(call) : ""), call.name ? call.number : "", live ? "" : `${day(call.started_at)}, ${time(call.started_at)}`, live ? "" : ending(call), seconds].filter((part, index, all) => part && all.indexOf(part) === index).join(" · ")),
          ),
        ),
        live && controls(),
        !live && call.detail && h("p", { class: bad ? "problem" : "note" }, call.detail),
        call.messages.length > 0 && block(t("Messages for you"), call.messages.map((words) => h("p", null, words))),
        !live && call.summary && block(t("Note"), h("p", null, call.summary)),
        !live && call.todo && block(t("To do"), h("p", null, call.todo)),
        !live && task(),
        call.lines.length > 0 && block(t("Conversation"), lines),
        live && task(),
        call.problems.length > 0 && block(t("What went wrong"), call.problems.map((words) => h("p", null, words))),
        !live && footer(),
      ].filter(Boolean),
    )
  }

  const task = () => call.task && block(t("Task"), h("p", { class: "task" }, call.task))

  function controls() {
    const mine = call.holder === "person"
    const talking = call.state === "talking"
    const bars = [h("i"), h("i")]
    if (sound) {
      const move = () => {
        if (!bars[0].isConnected || !sound) return
        bars.forEach((bar, side) => (bar.style.transform = `scaleX(${Math.min(1, Math.sqrt(levels[side]) * 1.4)})`))
        requestAnimationFrame(move)
      }
      requestAnimationFrame(move)
    }
    return h(
      "section",
      { class: "block" },
      h("p", null, !talking ? t("Ringing") : mine ? t("You are speaking") : t("The agent is speaking")),
      sound && h("div", { class: "meters" }, call.name || t("Other side"), h("div", { class: "meter" }, bars[0]), mine ? t("You") : t("Agent"), h("div", { class: "meter" }, bars[1])),
      h(
        "div",
        { class: "row" },
        talking && !mine && h("button", { class: "main-action", onclick: (event) => run(event.currentTarget, async () => (await (await listen(app)).take(), app.redraw())) }, icon("mic"), t("Take over")),
        talking && mine && sound?.holding && h("button", { class: "main-action", onclick: () => sound.giveBack() }, icon("agent"), t("Give back to the agent")),
        talking && !mine && (sound ? h("button", { onclick: () => sound.stop() }, icon("listen"), t("Stop listening")) : h("button", { onclick: (event) => run(event.currentTarget, async () => (await listen(app), draw())) }, icon("listen"), t("Listen"))),
        h("button", { class: "danger", onclick: (event) => run(event.currentTarget, () => api("POST", "/api/hang-up", {})) }, icon("end"), t("Hang up")),
      ),
    )
  }

  function footer() {
    const text = [...call.lines].map((item) => `${speaker(item)}: ${item.text}`).join("\n")
    return h(
      "div",
      { class: "row" },
      call.cost !== null && call.cost > 0 && h("small", null, t("{price} without the line", { price: `≈ ${dollars(call.cost)}` })),
      text && h("button", { class: "quiet", onclick: async () => (await navigator.clipboard.writeText(text), toast(t("The transcript is copied."))) }, icon("copy"), t("Copy the transcript")),
      h("button", { class: "quiet remove", onclick: () => ask(t("Delete this call?"), t("This cannot be undone."), t("Delete"), async () => (await api("DELETE", `/api/calls/${id}`), (location.hash = "#/calls"))) }, icon("trash"), t("Delete")),
    )
  }

  async function load() {
    try {
      call = await api("GET", `/api/calls/${id}`)
      draw()
    } catch (error) {
      inner.replaceChildren(h("p", { class: "problem" }, error.message), h("div", null, h("a", { class: "button", href: "#/calls" }, t("Calls"))))
    }
  }

  if (call) draw()
  else load()
  return {
    node,
    redraw: () => call && draw(),
    event(type, data) {
      if (type === "call" && data.id === id) {
        call = data
        draw()
      }
      if (type === "words" && data.call_id === id && call) {
        call.lines[data.index] = data
        const follow = node.scrollHeight - node.scrollTop - node.clientHeight < 120
        if (lines.isConnected) said(data.index, data)
        else draw()
        if (follow) node.scrollTop = node.scrollHeight
      }
    },
  }
}
