// What the program needs from outside: the phone line, the voice, the brain. To enter it and to change it later is the same form.

import { countryName, language, parts, t } from "./texts.js"
import { api, ask, change, choices, field, form, h, heading, icon, line, price, row, run, secret, select, submit, toast } from "./ui.js"
import { voiceService } from "./voices.js"

const outside = { target: "_blank", rel: "noreferrer" }
const link = (address, words) => h("a", { href: address, ...outside }, words)
const goto = (address, words) => h("a", { class: "button quiet", href: address, ...outside }, words)
const portal = (path, words) => goto(`https://portal.telnyx.com/#/${path}`, words)

function countryPicker(app, chosen) {
  const names = new Map(app.options.countries.map((code) => [code, countryName(code)]))
  const codes = new Set(chosen)
  const chips = h("div", { class: "chips" })
  const list = select(t("Add a country"), [], "", (code) => (codes.add(code), draw()))
  function draw() {
    chips.replaceChildren(
      ...[...codes].map((code) =>
        h(
          "span",
          { class: "chip" },
          names.get(code) ?? code,
          h("button", { type: "button", "aria-label": t("Remove {name}", { name: names.get(code) }), onclick: () => (codes.delete(code), draw()) }, icon("close")),
        ),
      ),
    )
    chips.hidden = !codes.size
    list.offer([...names].filter(([code]) => !codes.has(code)).sort((a, b) => a[1].localeCompare(b[1], language)), "")
  }
  draw()
  return { nodes: [heading(t("Countries the agent may call")), chips, list], codes: () => [...codes] }
}

const limitField = (value) => {
  const input = h("input", { type: "number", min: "1", max: "1000", step: "1", value, inputmode: "decimal" })
  return { input, node: line(t("Daily limit for calls, $"), input) }
}

// The country of the person, by the clock of the computer: they will want to be called there, so the agent may from the start.
const home = (app) => {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
  return app.options.countries.find((code) => new Intl.Locale(`und-${code}`).getTimeZones?.()?.includes(zone))
}

const OURS = "ours" // the number that is connected already

export function lineForm(app, done) {
  const place = h("div", { class: "steps" })
  const otherKey = () => h("button", { type: "button", class: "quiet", onclick: askKey }, t("Use another key"))
  const looking = (words, kind) => h("button", { type: "button", class: kind, onclick: (event) => run(event.currentTarget, async () => numbers(await load())) }, words)
  const load = () => api("POST", "/api/setup/telnyx", { key: "" })
  const { once, monthly } = app.options.first_number
  // The program buys it by itself, so the price is said before.
  const costs = () => h("p", { class: "mute" }, t("If the account has no number, it gets an American one: {once} and {monthly} a month.", { once: price(once), monthly: price(monthly) }))

  function askKey() {
    const key = secret(t("{service} API key", { service: "Telnyx" }))
    place.replaceChildren(form(async () => numbers(await api("POST", "/api/setup/telnyx", { key: key.value })), key, !app.setup.line && costs(), row(submit(t("Connect")), portal("api-keys", t("Get a key")))))
  }

  async function numbers({ numbers: found }) {
    if (found.length) choose(found)
    else if (app.setup.line) without("not the first")
    else await getOne()
  }

  async function getOne() {
    place.replaceChildren(h("p", { role: "status" }, t("Getting a number…")), h("div", { class: "waiting", "aria-hidden": "true" }, h("i"), h("i"), h("i")))
    try {
      await change(app, "/api/setup/number", { country: home(app) ?? "" })
    } catch (error) {
      place.replaceChildren(h("p", { class: "problem", role: "alert" }, error.message), row(looking(t("Check again")), otherKey()))
      return
    }
    const { number, active, why } = app.first_number
    if (!number) return without(why)
    toast(active ? t("The agent's number is {number}.", { number }) : t("The agent's number is {number}. Telnyx is still activating it.", { number }))
    if (place.isConnected) done() // the person may have gone on to another step meanwhile
  }

  // There is no number, and the program cannot get one.
  function without(why) {
    const country = why === "country"
    place.replaceChildren(
      h("p", null, country ? t("Telnyx gives this account numbers of its own country only, until it is verified.") : t("There is no number in this Telnyx account.")),
      row(looking(t("Check again")), portal("numbers/buy-numbers", t("Buy a number")), country && portal("account/account-levels", t("Verify the account")), otherKey()),
    )
  }

  // With a line that works already, its own number is there at once, and the others follow when Telnyx has named them.
  function choose(found) {
    const now = app.setup.line && app.setup.line_settings
    let chosen = (found.find((item) => item.ours) ?? found.find((item) => !item.connection_name) ?? found[0]).id
    const used = (item) => {
      if (item.ours) return ""
      if (!item.active) return t("Not activated yet")
      return item.connection_name && t("Used by “{name}”", { name: item.connection_name })
    }
    const numbers = h("div")
    const show = (all) => numbers.replaceChildren(choices("number", all.map((item) => ({ id: item.id, title: item.number, note: used(item) })), chosen, (id) => (chosen = id)))
    show(found)
    const countries = countryPicker(app, now?.countries ?? [found.find((item) => item.id === chosen).country, home(app)].filter(Boolean))
    const limit = limitField(now?.daily_limit ?? 5)
    place.replaceChildren(
      form(
        async () => {
          await change(app, "/api/setup/line", { number_id: chosen === OURS ? "" : chosen, countries: countries.codes(), daily_limit: limit.input.value })
          done()
        },
        heading(t("The agent's number")),
        numbers,
        countries.nodes,
        limit.node,
        row(submit(now ? t("Save") : t("Connect")), otherKey(), now && h("button", { type: "button", class: "quiet remove", onclick: disconnect }, t("Disconnect"))),
      ),
    )
    return show
  }

  const disconnect = () =>
    ask(t("Disconnect the phone line?"), t("The number stays in your Telnyx account."), t("Disconnect"), async () => {
      await change(app, "/api/setup/line", {}, "DELETE")
      begin()
    })

  function begin() {
    if (app.setup.line) {
      const own = { id: OURS, number: app.setup.line_settings.number, ours: true }
      const show = choose([own])
      const others = ({ numbers }) => show([own, ...numbers.filter((item) => !item.ours)])
      load().then(others, (error) => place.append(h("p", { class: "problem", role: "alert" }, error.message)))
    } else if (app.setup.telnyx_key) place.replaceChildren(costs(), row(looking(t("Get a number"), "main-action"), otherKey()))
    else askKey()
  }

  begin()
  return place
}

// What a minute costs.
const VOICES = {
  openai: ({ minute }) => t("{price} for a minute of a call", { price: price(minute) }),
  google: ({ heard, spoken }) => t("{heard} for a minute it hears, {spoken} for a minute it speaks", { heard: price(heard), spoken: price(spoken) }),
}

export function voiceForm(app, done) {
  const { recommended_voice: recommended, voices } = app.options
  let chosen = app.setup.voice ? app.setup.voice_service : recommended
  let key
  const place = h("div", { class: "steps" })
  const draw = () => {
    const service = voiceService(app, chosen)
    key = secret(t("{service} API key", { service: service.company }), app.setup.voice_keys[chosen])
    place.replaceChildren(key, h("p", { class: "mute" }, VOICES[chosen](service.prices)), row(submit(t("Save")), goto(service.key_page, t("Get a key"))))
  }
  draw()
  return form(
    async () => {
      await change(app, "/api/setup/voice", { service: chosen, key: key.value })
      done()
    },
    choices(
      "voice",
      voices.map((item) => ({ id: item.id, title: t("{name} by {company}", item) })),
      chosen,
      (id) => {
        chosen = id
        draw()
      },
    ),
    place,
  )
}

export const WHO_THINKS = {
  claude_code: t("Claude subscription"),
  anthropic: t("{name} by {company}", { name: "Claude", company: "Anthropic" }),
  openai: t("{name} by {company}", { name: "GPT", company: "OpenAI" }),
  google: t("{name} by {company}", { name: "Gemini", company: "Google" }),
  other: t("Your own model"),
}

// The name of a model: all the service has, and a way to write any other. `offer` takes a newer list.
function modelPicker(names, chosen, changed = () => {}) {
  const written = field(t("Name of the model"), h("input", { value: chosen ?? "", spellcheck: "false", autocomplete: "off", oninput: () => changed(value()) }))
  const list = select(t("Model"), [], "", (name) => (name ? (chosen = name) : write(), changed(value())))
  const place = h("div", null, written)
  const value = () => (place.contains(list) ? list.value() : written.value.trim())
  function write() {
    written.value = chosen ?? ""
    place.replaceChildren(written)
    written.select()
  }
  function offer(found) {
    if (!found.length || (place.contains(written) && document.activeElement === written)) return
    chosen = value() || found[0]
    const all = found.includes(chosen) ? found : [chosen, ...found]
    list.offer([...all.map((name) => [name, name]), ["", t("Another name…")]], chosen)
    if (!place.contains(list)) place.replaceChildren(list) // put in anew, a list that is open would close
  }
  offer(names)
  changed(value())
  return { node: place, value, offer }
}

// Asks the service which models there are. The known ones are on the page already, so a failure needs no words.
const offerAll = async (model, entered) => {
  try {
    model.offer((await api("POST", "/api/setup/brain/models", entered)).models)
  } catch {}
}

// Claude Code is the person's own program. This page only says whether it is ready.
function claudeCodeFields(app, now, use) {
  const place = h("div", { class: "steps" }, h("p", { class: "mute" }, t("Looking for Claude Code…")))
  const look = async () => {
    const found = await api("GET", "/api/setup/claude-code")
    if (!found.signed_in) {
      use(null)
      const command = h("code", null, "claude auth login")
      place.replaceChildren(
        h("p", null, found.installed ? parts("Open a terminal, type {command} and sign in.", { command }) : parts("Install Claude Code, then type {command} in a terminal and sign in.", { command })),
        row(
          h("button", { type: "button", onclick: (event) => run(event.currentTarget, look) }, t("Check again")),
          !found.installed && goto("https://code.claude.com/docs/en/setup", t("How to install it")),
        ),
      )
      return
    }
    const model = modelPicker(app.options.providers.find((item) => item.id === "claude_code").models, now?.model)
    use(() => ({ model: model.value() }))
    offerAll(model, { provider: "claude_code" })
    place.replaceChildren(model.node, row(submit(t("Save"))))
  }
  look().catch((error) => place.replaceChildren(h("p", { class: "problem", role: "alert" }, error.message)))
  return place
}

export function brainForm(app, done) {
  const now = app.setup.brain_settings
  let provider = now?.provider ?? app.options.providers[0].id
  const place = h("div", { class: "steps" })
  let values = null // what the open form would save
  const drawClaudeCode = () => {
    const fields = claudeCodeFields(app, now?.provider === provider ? now : null, (read) => provider === "claude_code" && (values = read))
    place.replaceChildren(fields)
  }
  const drawService = () => {
    const about = app.options.providers.find((item) => item.id === provider)
    const same = now?.provider === provider
    const own = provider === "other"
    const key = secret(t("API key"), same || app.setup.voice_keys[provider])
    const address = field(t("API address, https://…/v1"), h("input", { type: "url", value: (same && now.base_url) || "" }))
    const entered = () => ({ provider, key: key.value, base_url: own ? address.value : "" })
    const costs = h("p", { class: "mute" })
    const model = modelPicker(about.models, same ? now.model : about.models[0], (name) => {
      const known = app.options.prices[name]
      costs.textContent = known ? t("{input} for a million tokens it reads, {output} for a million it writes", { input: price(known.input), output: price(known.output) }) : ""
      costs.hidden = !known
    })
    place.replaceChildren(...[own && address, key, model.node, costs, row(submit(t("Save")), about.key_page && goto(about.key_page, t("Get a key")))].filter(Boolean))
    // The key goes out when it is complete: a known service gets it soon after it was pasted, any other when the person moves on.
    let soon
    const ask = () => (own ? address.value : key.value || same || app.setup.voice_keys[provider]) && offerAll(model, entered())
    if (own) for (const input of [address, key]) input.addEventListener("change", ask)
    else key.addEventListener("input", () => (clearTimeout(soon), (soon = setTimeout(ask, 600))))
    ask()
    values = () => ({ ...entered(), model: model.value() })
  }
  const draw = () => {
    values = null
    provider === "claude_code" ? drawClaudeCode() : drawService()
  }
  const node = form(
    async () => {
      await change(app, "/api/setup/brain", { provider, ...values() })
      done()
    },
    choices(
      "provider",
      app.options.providers.map((item) => ({ id: item.id, title: WHO_THINKS[item.id] })),
      provider,
      (id) => {
        provider = id
        draw()
      },
    ),
    place,
  )
  draw()
  return node
}

// Changing the language of the program loads the page anew: every text on it changes.
export const programLanguage = (app) => select(t("Language of the program"), Object.entries(app.options.program_languages), language, (code) => api("POST", "/api/options", { language: code }))
