// The chat: the person says whom to call and why, and asks what was said on the phone.

import { parts, t } from "./texts.js"
import { api, ask, clock, ending, field, formatted, h, heading, icon, run, wentWrong, who } from "./ui.js"

export function chatPage(app) {
  const list = h("ol", { "aria-live": "polite" })
  const scroller = h("div", { class: "messages" }, list)
  const waiting = h("li", { class: "waiting", "aria-label": t("The agent is thinking") }, h("i"), h("i"), h("i"))
  const text = field(t("Message"), h("textarea", {
    rows: "1",
    oninput: grow,
    onkeydown: (event) => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return
      event.preventDefault()
      form.requestSubmit()
    },
  }))
  const button = h("button", { class: "main-action round", "aria-label": t("Send") }, icon("send"))
  const form = h("form", { onsubmit: send }, text, button)
  const clear = h("button", { type: "button", class: "quiet clear", onclick: () => ask(t("Clear the chat?"), t("This cannot be undone."), t("Clear"), () => api("DELETE", "/api/chat")) }, t("Clear the chat"))
  const ready = app.setup.brain
  const node = h(
    "div",
    { class: "chat" },
    scroller,
    h("div", { class: "compose" }, ready ? form : h("p", { class: "note" }, parts("To talk to the agent, {link}.", { link: h("a", { href: "#/settings" }, t("choose a model")) })), clear),
  )

  function grow() {
    text.style.height = "auto"
    if (text.value) text.style.height = `${text.scrollHeight}px`
  }

  function send(event) {
    event.preventDefault()
    const words = text.value.trim()
    if (!words) return
    run(button, async () => {
      await api("POST", "/api/chat", { text: words })
      text.value = ""
      grow()
    }).then(() => text.focus())
  }

  const down = () => requestAnimationFrame(() => (scroller.scrollTop = scroller.scrollHeight))
  const atEnd = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80

  function draw() {
    list.replaceChildren(...(app.chat.length ? app.chat.map(message).filter(Boolean) : [h("li", { class: "empty" }, h("h2", null, t("Whom should I call, and what about?")))]))
    clear.hidden = !app.chat.length
    if (app.thinking) list.append(waiting)
  }

  function message(item) {
    if (item.role === "person") return h("li", { class: "said person" }, item.text)
    const below = item.card && card(item)
    return (item.text || below) && h("li", { class: "said", "data-id": item.id }, item.text && h("div", null, formatted(item.text)), below)
  }

  draw()
  down()
  return {
    node,
    event(type, data) {
      if (type === "chat" || type === "thinking" || type === "chat_cleared") {
        const follow = atEnd() || data?.role === "person"
        const old = type === "chat" && list.querySelector(`[data-id="${data.id}"]`)
        if (old) old.replaceWith(message(data) || "") // a card has changed: what the person types into another one stays
        else draw()
        if (follow) down()
      }
    },
  }
}

const card = (item) => (item.card.type === "call_result" ? result(item.card) : request(item))

function request({ id, card }) {
  if (card.state === "called") return null // the bar above shows the call while it goes on, and the note says how it went
  if (card.state === "dismissed")
    return h("div", { class: "card" }, h("header", null, icon("outgoing"), h("div", null, h("h3", { class: "number" }, card.number), h("small", null, t("Not called")))))
  const title = card.source ? t("Call asked for by {source}", card) : t("New call")
  const number = field(t("Number"), h("input", { value: card.number, inputmode: "tel", autocomplete: "off" }))
  const task = field(t("What the agent should achieve"), h("textarea", { rows: Math.min(8, 2 + Math.ceil(card.task.length / 70)) }, card.task))
  return h(
    "div",
    { class: "card" },
    h("header", null, icon("outgoing"), h("h3", null, title)),
    number,
    task,
    h(
      "div",
      { class: "row" },
      h(
        "button",
        {
          class: "main-action",
          onclick: (event) =>
            run(event.currentTarget, () => api("POST", `/api/chat/${id}/approve`, { number: number.value, task: task.value })),
        },
        icon("phone"),
        t("Call"),
      ),
      h("button", { class: "quiet", onclick: (event) => run(event.currentTarget, () => api("POST", `/api/chat/${id}/dismiss`, {})) }, t("Do not call")),
    ),
  )
}

function result(card) {
  const bad = wentWrong(card)
  return h(
    "div",
    { class: "card" },
    h(
      "header",
      { class: bad && "bad" },
      icon(card.incoming ? "incoming" : "outgoing"),
      h("div", null, h("h3", null, card.title || who(card)), h("small", { class: "number" }, [card.title && who(card), ending(card), card.seconds && clock(card.seconds)].filter(Boolean).join(" · "))),
      h("a", { class: "button", href: `#/calls/${card.call_id}` }, t("Open")),
    ),
    (card.summary || card.detail) && h("p", { class: "task" }, card.summary || card.detail),
    card.messages.length > 0 && h("div", null, heading(t("Message for you")), card.messages.map((words) => h("p", { class: "task" }, words))),
    card.todo && h("div", null, heading(t("To do")), h("p", { class: "task" }, card.todo)),
  )
}
