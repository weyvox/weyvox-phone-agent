// The voices of the agent: a list to choose from, with a button before each one to hear it.

import { playStream } from "./sound.js"
import { t } from "./texts.js"
import { h, icon, line, select } from "./ui.js"

export const voiceService = (app, id = app.setup.voice_service) => app.options.voices.find((item) => item.id === id)

let quiet = () => {} // ends the voice that is speaking: one at a time

// `agentName()` is what the voice introduces itself with.
export function voicePicker(app, chosen, agentName, change) {
  const problem = h("p", { class: "problem", role: "alert", hidden: true })

  function listen(voice, button) {
    const again = button.classList.contains("speaking")
    quiet()
    if (again) return
    problem.hidden = true
    const show = (speaking, waiting = false) => {
      button.replaceChildren(icon(speaking ? "stop" : "play"))
      button.classList.toggle("speaking", speaking)
      button.setAttribute("aria-busy", waiting)
      button.setAttribute("aria-label", speaking ? t("Stop") : t("Listen to {name}", voice))
    }
    const end = playStream(
      `/ws/voice-sample?${new URLSearchParams({ voice: voice.id, name: agentName() })}`,
      () => show(true),
      (said) => {
        show(false)
        quiet = () => {}
        if (!said || !button.isConnected) return
        problem.textContent = said
        problem.hidden = false
        button.closest(".menu").hidePopover()
      },
    )
    quiet = end
    show(true, true)
  }

  const option = (voice) => {
    const before = () => {
      const button = h("button", { type: "button", class: "listen", "aria-label": t("Listen to {name}", voice), onclick: () => listen(voice, button) }, icon("play"))
      return button
    }
    return [voice.id, voice.name, { note: voice.origin && t(voice.origin), before }]
  }
  const { voices } = voiceService(app)
  const name = t("The agent's voice")
  const options = ["feminine", "masculine"].flatMap((kind) => voices.filter((voice) => voice.presentation === kind).map(option))
  return [line(name, select(name, options, chosen, change, { unset: t("Choose"), closed: hush })), problem]
}

export const hush = () => quiet()
