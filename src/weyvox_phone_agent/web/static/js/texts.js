// The language of the page. The English text is the key of its translation; the same files serve the program (texts.py).

export const language = document.documentElement.lang
const translations = language === "en" ? {} : await (await fetch(`/static/locales/${language}.json`)).json()

// Dates, times and numbers follow the person's own region, if the browser names one for this language.
export const locale = navigator.languages.find((tag) => tag.split("-")[0] === language) ?? language

const pieces = (text, values) => (translations[text] ?? text).split(/\{(\w+)\}/).map((piece, index) => (index % 2 ? values[piece] : piece))

// The text in the language of the page, with the values in place of {their names}.
export const t = (text, values) => pieces(text, values).join("")

// The same for a sentence with a link in it. What comes back is put into the page piece by piece.
export const parts = (text, values) => pieces(text, values)

const countries = new Intl.DisplayNames([language], { type: "region" })
export const countryName = (code) => countries.of(code)
