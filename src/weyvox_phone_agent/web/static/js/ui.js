// Small helpers for building the pages. Everything that comes from outside is put in as text, never as markup.

import { locale, t } from "./texts.js"

const PATHS = {
  chat: "M4 5h16v11H10l-4.5 4v-4H4z",
  phone: "M5 4h4l2 5-2.5 1.7a12 12 0 0 0 4.8 4.8L15 13l5 2v4a1.5 1.5 0 0 1-1.6 1.5A16 16 0 0 1 3.5 5.6 1.5 1.5 0 0 1 5 4z",
  incoming: "M5 4h4l2 5-2.5 1.7a12 12 0 0 0 4.8 4.8L15 13l5 2v4a1.5 1.5 0 0 1-1.6 1.5A16 16 0 0 1 3.5 5.6 1.5 1.5 0 0 1 5 4zM20.5 3.5 15 9m0-4.5V9h4.5",
  outgoing: "M5 4h4l2 5-2.5 1.7a12 12 0 0 0 4.8 4.8L15 13l5 2v4a1.5 1.5 0 0 1-1.6 1.5A16 16 0 0 1 3.5 5.6 1.5 1.5 0 0 1 5 4zM15 9l5.5-5.5M16 3.5h4.5V8",
  end: "M3 14.5c0-1 .4-2 1.200-2.700a12 12 0 0 1 15.600 0c.8.7 1.200 1.700 1.200 2.700v1.500l-5 1v-3a12 12 0 0 0-8 0v3l-5-1z",
  agent: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c.5-4 3.700-6 8-6s7.500 2 8 6",
  plug: "M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 9.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5zM9 19.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5z",
  plus: "M12 5v14M5 12h14",
  search: "M10.500 17a6.500 6.500 0 1 0 0-13 6.500 6.500 0 0 0 0 13zM15.500 15.500 20 20",
  close: "M6 6l12 12M18 6 6 18",
  check: "M5 12.500 10 17 19 7",
  send: "M12 19V5M6 11l6-6 6 6",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
  listen: "M4 14v-2a8 8 0 0 1 16 0v2M4 14h3v6H5a1 1 0 0 1-1-1zM20 14h-3v6h2a1 1 0 0 0 1-1z",
  mic: "M12 14a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v5a3 3 0 0 0 3 3zM5 11a7 7 0 0 0 14 0M12 18v3",
  globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3.5 9h17M3.5 15h17M12 3c-2.500 2.500-3.500 5.500-3.500 9s1 6.500 3.500 9c2.500-2.500 3.500-5.500 3.500-9S14.500 5.500 12 3z",
  back: "M15 5l-7 7 7 7",
  copy: "M9 9h11v11H9zM5 15H4V4h11v1",
  play: "M8 5.500v13l10.500-6.500z",
  stop: "M7 7h10v10H7z",
}

export function icon(name) {
  const space = "http://www.w3.org/2000/svg"
  const svg = document.createElementNS(space, "svg")
  svg.setAttribute("viewBox", "0 0 24 24")
  svg.setAttribute("class", "icon")
  svg.setAttribute("aria-hidden", "true")
  const path = document.createElementNS(space, "path")
  path.setAttribute("d", PATHS[name])
  svg.append(path)
  return svg
}

export function h(tag, properties, ...children) {
  const node = document.createElement(tag)
  const { value, ...rest } = properties ?? {}
  for (const [key, setting] of Object.entries(rest)) {
    if (setting === undefined || setting === null || setting === false) continue
    if (key.startsWith("on")) node.addEventListener(key.slice(2), setting)
    else if (key === "class") node.className = setting
    else node.setAttribute(key, setting === true ? "" : setting)
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false))
  if (value !== undefined) node.value = value // after the children: a list needs its options first
  return node
}

export async function api(method, path, body) {
  const request = { method, headers: {} }
  if (body instanceof Blob) request.body = body
  else if (body !== undefined) {
    request.body = JSON.stringify(body)
    request.headers["Content-Type"] = "application/json"
  }
  let response
  try {
    response = await fetch(path, request)
  } catch {
    throw new Error(t("The program does not answer. Is it still running?"))
  }
  if (response.status === 401) location.reload()
  const answer = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(answer.error || t("Something went wrong."))
  return answer
}

// Changes a setting. The answer carries the new settings, so the page can go on with them at once.
export async function change(app, path, body, method = "POST") {
  Object.assign(app, await api(method, path, body))
}

export function toast(text) {
  const note = h("div", { class: "toast" }, text)
  document.getElementById("toasts").append(note)
  setTimeout(() => note.remove(), 6000)
}

// Runs the work of a button: shows that it goes on, and puts a refusal next to the button.
export async function run(button, work) {
  const place = button.closest("[data-problems]") ?? button.closest("form, .card, .block, .body")
  place?.querySelector(":scope > .problem")?.remove()
  button.disabled = true
  button.setAttribute("aria-busy", "true")
  try {
    return await work()
  } catch (error) {
    if (!place) toast(error.message)
    else {
      const note = h("p", { class: "problem", role: "alert" }, error.message)
      const row = [...place.children].find((child) => child.contains(button))
      place.insertBefore(note, row ?? null)
    }
  } finally {
    button.disabled = false
    button.removeAttribute("aria-busy")
  }
}

// A field shows its name inside, until something is entered.
export function field(name, input) {
  input.placeholder = name
  input.setAttribute("aria-label", name)
  return input
}

// What is stored is never shown: the dots say that it is there, and it stays if nothing is entered.
export const secret = (name, stored) => field(stored ? `${name} ••••••••` : name, h("input", { type: "password", autocomplete: "off", spellcheck: "false", "data-1p-ignore": true }))

// The name of what stands below it.
export const heading = (name) => h("h3", { class: "heading" }, name)

// A form whose button shows that its work goes on. `row` holds its buttons.
export function form(work, ...children) {
  return h("form", { class: "steps", onsubmit: (event) => (event.preventDefault(), run(event.submitter ?? event.target.querySelector("[type=submit]"), work)) }, children)
}
export const submit = (words) => h("button", { type: "submit", class: "main-action" }, words)
export const row = (...children) => h("div", { class: "row" }, children)

// A few words with a short control beside them: a number, a list or a button.
export function line(name, control) {
  if (control.matches("input")) control.setAttribute("aria-label", name)
  return h("div", { class: "line" }, h("span", null, name), control)
}

// A list to choose from. `options` are pairs of a value and its title, and if needed `{ note, before }`: a few words after
// the title, and a function that makes a button before it. With nothing chosen the list shows `unset`.
export function select(name, options, chosen, change = () => {}, { unset = name, closed = () => {} } = {}) {
  const shown = h("span")
  const button = h("button", { type: "button", "aria-haspopup": "listbox" }, shown)
  const menu = h("div", { popover: "auto", class: "menu", role: "listbox", "aria-label": name })
  const node = h("div", { class: "select" }, button, menu)
  button.popoverTargetElement = menu
  let typed = ""
  let timer

  function draw() {
    const title = options.find(([value]) => value === chosen)?.[1]
    shown.textContent = title ?? unset
    button.setAttribute("aria-label", title ? `${name}: ${title}` : name)
    node.classList.toggle("unset", !title)
  }
  const pick = (value) => {
    menu.hidePopover()
    button.focus()
    if (value === chosen) return
    chosen = value
    draw()
    change(value)
  }
  // The menu stands still, so it closes when the page moves its button away.
  let stood = {}
  const away = () => {
    const { left, top } = button.getBoundingClientRect()
    if (Math.abs(left - stood.left) + Math.abs(top - stood.top) > 2) menu.hidePopover()
  }

  menu.addEventListener("beforetoggle", ({ newState }) => {
    if (newState !== "open") return
    menu.replaceChildren(
      h("b", null, name),
      ...options.map(([value, title, about]) => {
        const option = h("button", { type: "button", role: "option", "aria-selected": String(value === chosen), onclick: () => pick(value) }, h("span", null, title, about?.note && h("small", null, about.note)), value === chosen && icon("check"))
        return about?.before ? h("div", { class: "option" }, about.before(), option) : option
      }),
    )
    const { left, top, bottom, width } = button.getBoundingClientRect()
    stood = { left, top }
    const below = innerHeight - bottom - 20
    const up = below < Math.min(options.length * 45 + 60, 320) && top > below
    const wide = Math.max(width, options[0]?.[2] ? 320 : 230)
    Object.assign(menu.style, {
      left: `${Math.max(8, Math.min(left, innerWidth - wide - 8))}px`,
      width: `${wide}px`,
      top: up ? "auto" : `${bottom + 6}px`,
      bottom: up ? `${innerHeight - top + 6}px` : "auto",
      maxHeight: `${Math.min(420, up ? top - 20 : below)}px`,
    })
  })
  menu.addEventListener("toggle", ({ newState }) => {
    const open = newState === "open"
    for (const type of ["scroll", "resize"]) (open ? addEventListener : removeEventListener)(type, away, true)
    if (open) (menu.querySelector("[aria-selected=true]") ?? menu.querySelector("[role=option]"))?.focus()
    else closed()
  })
  // The arrows go through the list, and letters go to the next title that begins with them.
  menu.addEventListener("keydown", (event) => {
    const rows = [...menu.querySelectorAll("[role=option]")]
    const at = rows.indexOf(document.activeElement)
    let next = { ArrowDown: rows[at + 1], ArrowUp: rows[at - 1], Home: rows[0], End: rows.at(-1) }[event.key]
    if (event.key.length === 1 && event.key !== " ") {
      clearTimeout(timer)
      timer = setTimeout(() => (typed = ""), 800)
      typed += event.key.toLocaleLowerCase()
      next = rows.find((row) => row.textContent.toLocaleLowerCase().startsWith(typed))
    }
    if (!next) return
    event.preventDefault()
    next.focus()
  })
  draw()
  return Object.assign(node, {
    value: () => chosen,
    // Other options, and what is chosen among them.
    offer(others, value) {
      options = others
      chosen = value
      draw()
    },
  })
}

export function toggle(title, checked, change) {
  const input = h("input", { type: "checkbox", role: "switch", checked, onchange: () => change(input.checked, input) })
  return h("label", { class: "line" }, h("span", null, title), input)
}

export function tick(label, checked) {
  const input = h("input", { type: "checkbox", checked })
  const node = h("label", { class: "check" }, input, label)
  return { node, input }
}

// One of several, all in sight. An option can have something before its title and a few words after it.
export const choices = (name, options, chosen, change) =>
  h(
    "div",
    { class: "choices", role: "radiogroup" },
    options.map(({ id, title, note, before }) =>
      h(
        "label",
        { class: "choice" },
        before,
        h("b", null, title),
        note && h("small", null, note),
        h("input", { type: "radio", name, value: id, checked: id === chosen, onchange: () => change(id) }),
      ),
    ),
  )

// A part of a page: its name, if it needs one, and a block with what belongs to it.
export const block = (title, ...contents) => h("section", { class: "part" }, title && heading(title), h("div", { class: "block" }, contents))

// A window over the page. `build(close)` returns its contents; the window is closed with the cross or by the contents.
export function openWindow(title, build) {
  const close = () => {
    dialog.close()
    dialog.remove()
  }
  const form = h("form", { method: "dialog", onsubmit: (event) => event.preventDefault() })
  const dialog = h("dialog", { "aria-label": title }, form)
  form.append(
    h("header", null, h("h2", null, title), h("button", { type: "button", class: "quiet round", "aria-label": t("Close"), onclick: close }, icon("close"))),
    ...[build(close)].flat().filter(Boolean),
  )
  dialog.addEventListener("cancel", (event) => event.preventDefault())
  document.body.append(dialog)
  dialog.showModal()
  form.querySelector("input, textarea")?.focus()
  return close
}

export function ask(title, text, action, work) {
  openWindow(title, (close) => [
    text && h("p", null, text),
    h(
      "div",
      { class: "row end" },
      h("button", { type: "button", onclick: close }, t("Cancel")),
      h(
        "button",
        {
          type: "button",
          class: "danger",
          onclick: (event) =>
            run(event.currentTarget, async () => {
              await work()
              close()
            }),
        },
        action,
      ),
    ),
  ])
}

// Whose program this is.
export const brand = (app) =>
  h(
    "div",
    { class: "brand" },
    h("img", { src: "/static/icon.svg", alt: "" }),
    h("div", null, h("p", null, `Weyvox Phone Agent ${app.version}`), h("a", { href: "https://weyvox.com", target: "_blank", rel: "noreferrer" }, "weyvox.com")),
  )

// The few marks that models put into plain answers.
export function formatted(text) {
  const nodes = []
  let list = null
  for (const line of text.split("\n")) {
    const point = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)/)
    if (point) {
      if (!list) nodes.push((list = h("ul")))
      list.append(h("li", null, inline(point[1])))
    } else {
      list = null
      if (line.trim()) nodes.push(h("p", null, inline(line.replace(/^#+\s+/, ""))))
    }
  }
  return nodes
}

function inline(text) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((part) => {
    if (part.startsWith("**") && part.length > 4) return h("strong", null, part.slice(2, -2))
    if (part.startsWith("`") && part.length > 2) return h("code", null, part.slice(1, -1))
    return part
  })
}

export const clock = (seconds) => {
  const whole = Math.max(0, Math.floor(seconds))
  const tail = `${String(Math.floor(whole / 60) % 60).padStart(whole >= 3600 ? 2 : 1, "0")}:${String(whole % 60).padStart(2, "0")}`
  return whole >= 3600 ? `${Math.floor(whole / 3600)}:${tail}` : tail
}
export const time = (at) => new Date(at * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })
export const day = (at) => {
  const date = new Date(at * 1000)
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86400000)
  if (days < 2) return [t("Today"), t("Yesterday")][Math.max(0, days)]
  return date.toLocaleDateString(locale, { weekday: "long", day: "numeric", month: "long", year: days > 300 ? "numeric" : undefined })
}
const money = (amount, digits) =>
  new Intl.NumberFormat(locale, { style: "currency", currency: "USD", currencyDisplay: "narrowSymbol", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(amount)
export const dollars = (amount) => money(amount, amount < 0.01 && amount > 0 ? 4 : 2)
export const price = (amount) => money(amount, Math.max(2, String(amount).split(".")[1]?.length ?? 0)) // exactly as it is

const ENDINGS = {
  agent_hung_up: t("Completed"),
  they_hung_up: t("Completed"),
  hung_up: t("Ended by you"),
  time_limit: t("Time limit reached"),
  silence: t("Nobody spoke"),
  busy: t("Busy"),
  no_answer: t("No answer"),
  declined: t("Declined"),
  cancelled: t("They hung up before the answer"),
  refused: t("Not connected"),
  failed: t("Failed"),
  missed: t("Missed"),
}
export const ending = (call) => ENDINGS[call.ending] ?? t("Ended")
export const wentWrong = (call) => ["busy", "no_answer", "declined", "refused", "failed", "missed", "cancelled"].includes(call.ending)
export const who = (call) => call.name || call.number || t("Hidden number")
