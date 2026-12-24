"""Countries by calling code: which ones the agent may call, and in which language it greets there."""

from __future__ import annotations

# code, name, calling code, language; the first country of a shared calling code is the one a number is counted to. Where
# several languages are at home it is the most common one, or the one that is understood in the whole country.
COUNTRIES: tuple[tuple[str, str, str, str], ...] = tuple(
    tuple(row.split("|"))
    for row in """\
US|United States|1|en-US
CA|Canada|1|en
PR|Puerto Rico|1787|es
EG|Egypt|20|ar
ZA|South Africa|27|en
GR|Greece|30|el
NL|Netherlands|31|nl
BE|Belgium|32|nl
FR|France|33|fr
ES|Spain|34|es
HU|Hungary|36|hu
IT|Italy|39|it
RO|Romania|40|ro
CH|Switzerland|41|de
AT|Austria|43|de
GB|United Kingdom|44|en-GB
DK|Denmark|45|da
SE|Sweden|46|sv
NO|Norway|47|no
PL|Poland|48|pl
DE|Germany|49|de
PE|Peru|51|es
MX|Mexico|52|es
AR|Argentina|54|es
BR|Brazil|55|pt-BR
CL|Chile|56|es
CO|Colombia|57|es
MY|Malaysia|60|ms
AU|Australia|61|en-AU
ID|Indonesia|62|id
PH|Philippines|63|fil
NZ|New Zealand|64|en-AU
SG|Singapore|65|en-SG
TH|Thailand|66|th
JP|Japan|81|ja
KR|South Korea|82|ko
VN|Vietnam|84|vi
TR|Turkey|90|tr
IN|India|91|en-IN
MA|Morocco|212|ar
TN|Tunisia|216|ar
NG|Nigeria|234|en-NG
KE|Kenya|254|sw
PT|Portugal|351|pt-PT
LU|Luxembourg|352|fr
IE|Ireland|353|en-GB
IS|Iceland|354|is
MT|Malta|356|mt
CY|Cyprus|357|el
FI|Finland|358|fi
BG|Bulgaria|359|bg
LT|Lithuania|370|lt
LV|Latvia|371|lv
EE|Estonia|372|et
MD|Moldova|373|ro
UA|Ukraine|380|uk
RS|Serbia|381|sr
HR|Croatia|385|hr
SI|Slovenia|386|sl
CZ|Czechia|420|cs
SK|Slovakia|421|sk
LI|Liechtenstein|423|de
CR|Costa Rica|506|es
PA|Panama|507|es
EC|Ecuador|593|es
PY|Paraguay|595|es
UY|Uruguay|598|es
HK|Hong Kong|852|zh-Hant
TW|Taiwan|886|zh-Hant
SA|Saudi Arabia|966|ar
AE|United Arab Emirates|971|ar
IL|Israel|972|he
GE|Georgia|995|ka""".splitlines()
)

# What both voices speak: the code as Google knows it, and the name for the models.
# https://ai.google.dev/gemini-api/docs/live-api/capabilities, "Supported languages"
LANGUAGES: dict[str, str] = dict(
    entry.split(" ", 1)
    for entry in """\
af Afrikaans|sq Albanian|am Amharic|ar Arabic|hy Armenian|az Azerbaijani|eu Basque|be Belarusian|bn Bengali|bs Bosnian
bg Bulgarian|my Burmese|ca Catalan|zh-Hans Mandarin Chinese|zh-Hant Chinese: Cantonese in Hong Kong, Mandarin in Taiwan
hr Croatian|cs Czech|da Danish|nl Dutch|en English|en-US American English|en-GB British English|en-AU Australian English
en-IN Indian English|en-NG Nigerian English|en-SG Singapore English|et Estonian|fil Filipino|fi Finnish|fr French|gl Galician
ka Georgian|de German|el Greek|gu Gujarati|ha Hausa|he Hebrew|hi Hindi|hu Hungarian|is Icelandic|id Indonesian|ga Irish
it Italian|ja Japanese|kn Kannada|kk Kazakh|km Khmer|ko Korean|ku Kurdish|ky Kyrgyz|lo Lao|lv Latvian|lt Lithuanian
mk Macedonian|ms Malay|ml Malayalam|mt Maltese|mr Marathi|mn Mongolian|ne Nepali|no Norwegian|ps Pashto|fa Persian|pl Polish
pt-BR Brazilian Portuguese|pt-PT European Portuguese|pa Punjabi|ro Romanian|ru Russian|sr Serbian|si Sinhala|sk Slovak
sl Slovenian|so Somali|es Spanish|sw Swahili|sv Swedish|tg Tajik|ta Tamil|te Telugu|th Thai|tr Turkish|tk Turkmen|uk Ukrainian
ur Urdu|uz Uzbek|vi Vietnamese|cy Welsh|yo Yoruba|zu Zulu""".replace("\n", "|").split("|")
)

CODES = {code for code, *_ in COUNTRIES}
_CANADA = set(
    [
        "204",
        "226",
        "236",
        "249",
        "250",
        "257",
        "263",
        "289",
        "306",
        "343",
        "354",
        "365",
        "367",
        "368",
        "382",
        "403",
        "416",
        "418",
        "428",
        "431",
        "437",
        "438",
        "450",
        "468",
        "474",
        "506",
        "514",
        "519",
        "548",
        "579",
        "581",
        "584",
        "587",
        "604",
        "613",
        "639",
        "647",
        "672",
        "683",
        "705",
        "709",
        "742",
        "753",
        "778",
        "780",
        "782",
        "807",
        "819",
        "825",
        "867",
        "873",
        "879",
        "902",
        "905",
    ]
)


def country_of(number: str) -> str:
    """The country of an international number, or an empty string."""
    digits = number.lstrip("+")
    if digits.startswith("1") and digits[1:4] in _CANADA:
        return "CA"
    for length in (4, 3, 2, 1):
        for code, _, calling_code, _ in COUNTRIES:
            if len(calling_code) == length and digits.startswith(calling_code):
                return code
    return ""


_QUEBEC = ("263", "354", "367", "418", "438", "450", "468", "514", "579", "581", "819", "873")


def language_of(number: str) -> str:
    """The language of the country of a number, as a key of LANGUAGES, or an empty string."""
    country = country_of(number)
    if country == "CA" and number.lstrip("+")[1:4] in _QUEBEC:
        return "fr"
    return next((language for code, _, _, language in COUNTRIES if code == country), "")


def find_language(told: str) -> str:
    """A key of LANGUAGES for what a model or a program wrote: "pl", "pl-PL" or "Polish". An empty string if there is none."""
    told = told.strip().lower().replace("_", "-")
    known = {code.lower(): code for code in LANGUAGES}
    if found := known.get(told) or known.get(told.split("-")[0]):
        return found
    for code, name in LANGUAGES.items():
        if told and (told == name.lower() or told in name.lower().split() or told == code.split("-")[0]):
            return code
    return ""
