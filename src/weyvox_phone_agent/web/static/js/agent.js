// The agent: its name, how it answers, and its voice.

import { t } from "./texts.js"
import { change, field, form, h, line, row, select, submit, toggle } from "./ui.js"
import { voicePicker } from "./voices.js"

const seconds = (count) => (count ? t("{count} seconds", { count }) : t("At once"))

export function agentForm(app, done) {
  const now = app.profile
  // The agent cannot do without a name and a voice, so they are always sent; of the rest, what was changed.
  const changes = { name: now.name, voice: now.voice }
  const set = (name) => (value) => (changes[name] = value)
  const name = field(t("Name"), h("input", { value: now.name, maxlength: "60", required: true, autocomplete: "off", oninput: () => set("name")(name.value) }))
  const howSoon = t("How quickly to answer a call")
  const wait = line(howSoon, select(howSoon, app.options.answer_after.map((count) => [count, seconds(count)]), now.answer_after, set("answer_after")))
  wait.hidden = !now.answer_calls
  const answers = (on) => {
    changes.answer_calls = on
    wait.hidden = !on
  }
  return form(
    async () => {
      await change(app, "/api/profile", changes)
      done()
    },
    name,
    toggle(t("Always introduces itself as an AI agent"), now.says_ai, set("says_ai")),
    toggle(t("Answer incoming calls"), now.answer_calls, answers),
    wait,
    voicePicker(app, now.voice, () => changes.name, set("voice")),
    row(submit(t("Save"))),
  )
}
