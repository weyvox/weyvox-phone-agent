// The settings. To set the program up and to change it later is one page: every card opens in its place.

import { agentForm } from "./agent.js"
import { brainForm, lineForm, programLanguage, voiceForm, WHO_THINKS } from "./steps.js"
import { parts, t } from "./texts.js"
import { brand, h, icon, toast } from "./ui.js"
import { voiceService } from "./voices.js"

const speaker = (app) => voiceService(app).voices.find((voice) => voice.id === app.profile.voice)?.name

// Without these the agent cannot work: they are numbered until they are done. `about` says what is set now.
const CARDS = [
  { key: "line", title: t("Phone line"), build: lineForm, about: ({ line }) => [line.number, line.online ? t("Line is working") : line.problem] },
  { key: "voice", title: t("Voice"), build: voiceForm, about: (app) => [t("{name} by {company}", voiceService(app))] },
  { key: "brain", title: t("Brain"), build: brainForm, about: ({ setup }) => [WHO_THINKS[setup.brain_settings.provider], setup.brain_settings.model] },
  { key: "agent", title: t("Agent"), build: agentForm, about: (app) => [app.profile.name, speaker(app)] },
]
export const finished = (setup) => CARDS.every(({ key }) => setup[key])

export function settingsPage(app) {
  const inner = h("div", { class: "inner" })
  const next = () => CARDS.find(({ key }) => !app.setup[key])
  let first = !finished(app.setup) // the person is setting the program up now

  function card({ key, title, build, about }, index) {
    const node = h("li", null, h("header"))
    const done = () => app.setup[key]
    let body = null

    function draw() {
      node.className = `step${done() ? " done" : ""}${body ? " open" : ""}`
      const words = done() ? about(app).filter(Boolean).join(" · ") : ""
      node.firstChild.replaceWith(
        h(
          "header",
          null,
          h("span", { class: "mark" }, done() ? icon("check") : String(index + 1)),
          h("div", null, h("h2", null, title), words && h("p", null, words)),
          body ? h("button", { type: "button", class: "quiet round", "aria-label": t("Close"), onclick: close }, icon("close")) : h("button", { type: "button", onclick: open }, done() ? t("Change") : t("Open")),
        ),
      )
    }
    function open() {
      body = h("div", { class: "body" }, build(app, saved))
      node.append(body)
      draw()
    }
    function close() {
      body?.remove()
      body = null
      draw()
    }
    function saved() {
      close()
      if (!first) return toast(t("Saved."))
      if (next()) cards[CARDS.indexOf(next())].open()
      else {
        first = false
        inner.querySelector(".head").after(firstCall())
      }
    }
    draw()
    return { node, draw, open: () => body || open() }
  }

  const language = h("li", { class: "step done" }, h("header", null, h("span", { class: "mark" }, icon("globe")), h("div", null, h("h2", null, t("Language of the program"))), programLanguage(app)))

  const firstCall = () =>
    h(
      "div",
      null,
      h("p", null, t("Call {number} from your own phone.", app.line)),
      h("p", { class: "mute" }, parts("With a trial account at Telnyx, calls work only with a {link}.", { link: h("a", { href: "https://portal.telnyx.com/#/numbers/verified-numbers", target: "_blank", rel: "noreferrer" }, t("verified number")) })),
    )

  const cards = CARDS.map(card)
  inner.append(brand(app), h("header", { class: "head" }, h("h1", null, t("Settings"))), h("ul", { class: "steps" }, cards.map(({ node }) => node), language))
  if (next()) cards[CARDS.indexOf(next())].open()
  return {
    node: h("div", { class: "page" }, inner),
    event: (type) => ["line", "setup", "profile"].includes(type) && cards.forEach(({ draw }) => draw()),
  }
}
