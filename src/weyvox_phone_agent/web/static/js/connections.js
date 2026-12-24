// Tools of other services for the agent, and this program as a tool for other agents.

import { t } from "./texts.js"
import { api, ask, block, change, field, h, heading, icon, openWindow, run, secret, select, tick, toast, toggle } from "./ui.js"

const careful = () => h("p", { class: "note" }, t("Any caller can use what is allowed on calls."))

export function connectionsPage(app) {
  const place = h("div", { class: "steps" })

  async function load() {
    const { connections } = await api("GET", "/api/connections")
    place.replaceChildren(
      connections.length
        ? h("ul", { class: "list" }, connections.map((item) => h("li", null, row(item))))
        : h("div", { class: "empty" }, h("h2", null, t("No connections yet"))),
    )
  }

  function row(item) {
    const tools = item.kind === "mcp" ? item.settings.tools : [item.settings]
    const use = (place, words) => {
      const count = tools.filter((tool) => tool[place]).length
      return count && (item.kind === "mcp" ? `${words}: ${count}` : words)
    }
    const used = [use("on_calls", t("On calls")), use("in_chat", t("In the chat"))].filter(Boolean)
    return h(
      "div",
      { class: "item" },
      icon("plug"),
      h("div", { class: "body" }, h("p", null, h("strong", null, item.name)), h("p", { class: "mute" }, used.join(" · ") || t("Not used anywhere yet"))),
      h("button", { onclick: () => (item.kind === "mcp" ? mcp : webhook)(load, item) }, t("Change")),
      h("button", { class: "quiet remove", "aria-label": t("Delete {name}", item), onclick: () => ask(t("Delete this connection?"), item.name, t("Delete"), async () => (await api("DELETE", `/api/connections/${item.id}`), load())) }, icon("trash")),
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
        h("header", { class: "head" }, h("h1", null, t("Connections"))),
        others(app),
        place,
        h("div", { class: "row" }, h("button", { onclick: () => mcp(load) }, icon("plus"), t("MCP server")), h("button", { onclick: () => webhook(load) }, icon("plus"), t("Web address"))),
      ),
    ),
    event() {},
  }
}

function others(app) {
  const command = JSON.stringify({ mcpServers: { phone: app.mcp } }, null, 2)
  return block(
    t("Calls for other AI agents"),
    h("pre", null, command),
    h("div", { class: "row" }, h("button", { onclick: async () => (await navigator.clipboard.writeText(command), toast(t("Copied."))) }, icon("copy"), t("Copy"))),
    toggle(t("Call without asking me"), app.setup.calls_without_asking, (on, input) =>
      change(app, "/api/options", { calls_without_asking: on }).catch((error) => {
        input.checked = !on
        toast(error.message)
      }),
    ),
  )
}

function access(item) {
  const key = secret(t("Key, often “Bearer …”"), item?.has_secret)
  const header = field(t("Header of the key"), h("input", { value: item?.settings.header ?? "Authorization", spellcheck: "false", autocomplete: "off" }))
  return {
    node: h("div", { class: "two" }, key, header),
    read: () => ({ secret: key.value, header: header.value }),
  }
}

const where = (tool) => {
  const calls = tick(t("On calls"), tool?.on_calls)
  const chat = tick(t("In the chat"), tool?.in_chat ?? !tool)
  return { node: h("div", { class: "row" }, calls.node, chat.node), read: () => ({ on_calls: calls.input.checked, in_chat: chat.input.checked }) }
}

function mcp(done, item) {
  openWindow(item ? item.name : t("MCP server"), (close) => {
    const name = field(t("Name"), h("input", { value: item?.name ?? "", maxlength: "60" }))
    const url = field(t("Address, https://…"), h("input", { type: "url", value: item?.settings.url ?? "", spellcheck: "false" }))
    const key = access(item)
    const place = h("div", { class: "steps" })
    let picked = []
    const show = (tools) => {
      picked = tools.map((tool) => ({ tool, use: where({ on_calls: false, in_chat: false, ...tool }) }))
      place.replaceChildren(
        careful(),
        h("ul", { class: "tools" }, picked.map(({ tool, use }) => h("li", null, h("div", null, h("strong", null, tool.name), h("p", null, h("small", null, tool.description.split("\n")[0].slice(0, 200)))), use.node))),
        h("div", { class: "row end" }, h("button", { type: "button", class: "main-action", onclick: (event) => run(event.currentTarget, store) }, t("Save"))),
      )
    }
    const find = async () => {
      const { secret, header } = key.read()
      const { tools } = await api("POST", "/api/connections/discover", { url: url.value, header, secret, id: item?.id })
      if (!tools.length) throw new Error(t("This server offers no tools."))
      const known = new Map(item?.settings.tools.map((tool) => [tool.name, tool]))
      show(tools.map((tool) => ({ ...tool, on_calls: known.get(tool.name)?.on_calls ?? false, in_chat: known.get(tool.name)?.in_chat ?? false })))
    }
    const store = async () => {
      const { secret, header } = key.read()
      const tools = picked.map(({ tool, use }) => ({ ...tool, ...use.read() }))
      await api("POST", "/api/connections", { id: item?.id, kind: "mcp", name: name.value, secret, settings: { url: url.value, header, tools } })
      close()
      await done()
    }
    if (item) show(item.settings.tools)
    return [name, url, key.node, h("div", { class: "row" }, h("button", { type: "submit", onclick: (event) => run(event.currentTarget, find) }, item ? t("Look for tools again") : t("Connect"))), place]
  })
}

function webhook(done, item) {
  openWindow(item ? item.name : t("Web address"), (close) => {
    const now = item?.settings
    const name = field(t("Name in English, such as book_table"), h("input", { value: item?.name ?? "", maxlength: "40", spellcheck: "false" }))
    const description = field(t("What it does and when to use it"), h("textarea", { rows: "3" }, now?.description ?? ""))
    const url = field(t("Address, https://…"), h("input", { type: "url", value: now?.url ?? "", spellcheck: "false" }))
    const method = select(t("Method"), [["POST", "POST"], ["GET", "GET"]], now?.method ?? "POST")
    const key = access(item)
    const use = where(now)
    const list = h("ul", { class: "tools", hidden: true })
    const parameters = []
    const add = (values = {}) => {
      const label = field(t("Name in English"), h("input", { value: values.name ?? "", spellcheck: "false" }))
      const type = select(t("Type"), [["string", t("Text")], ["number", t("Any number")], ["integer", t("Whole number")], ["boolean", t("Yes or no")]], values.type ?? "string")
      const about = field(t("Description"), h("input", { value: values.description ?? "" }))
      const needed = tick(t("Required"), values.required ?? true)
      const entry = { read: () => ({ name: label.value, type: type.value(), description: about.value, required: needed.input.checked }) }
      const node = h("li", null, h("div", { class: "two" }, label, type), about, h("div", { class: "row" }, needed.node, h("button", { type: "button", class: "quiet remove", onclick: () => (parameters.splice(parameters.indexOf(entry), 1), node.remove(), (list.hidden = !parameters.length)) }, t("Remove"))))
      parameters.push(entry)
      list.append(node)
      list.hidden = false
    }
    now?.parameters.forEach(add)
    const store = async () => {
      const { secret, header } = key.read()
      await api("POST", "/api/connections", {
        id: item?.id,
        kind: "webhook",
        name: name.value,
        secret,
        settings: { url: url.value, header, method: method.value(), description: description.value, parameters: parameters.map((entry) => entry.read()), ...use.read() },
      })
      close()
      await done()
    }
    return [
      name,
      description,
      h("div", { class: "two" }, url, method),
      key.node,
      heading(t("What the agent has to fill in")),
      list,
      h("div", { class: "row" }, h("button", { type: "button", onclick: () => add() }, icon("plus"), t("Add a value"))),
      heading(t("Where it may be used")),
      use.node,
      careful(),
      h("div", { class: "row end" }, h("button", { type: "submit", class: "main-action", onclick: (event) => run(event.currentTarget, store) }, t("Save"))),
    ]
  })
}
