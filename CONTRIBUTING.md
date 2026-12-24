# Contributing

Bug reports, fixes and translations are welcome. For a larger change, open an issue first so that we can
agree on it before you spend time.

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

- The tests need no keys and no internet: `tests/fake_telnyx.py` is a small phone company with TLS, SRTP and STUN, and
  `tests/fake_ai.py` plays both voices and the brain, `tests/fake_claude.py` plays Claude Code. Please keep it that way, and
  cover what you change.
- Never commit keys, real phone numbers or transcripts of real calls. Numbers in tests are ones that do not
  exist, such as +1 555 010 0123.
- The web interface has no build step and loads nothing from other servers.
- What a person reads is written in English in the code, as `t("The text")`, both in Python and in the page. Its translations
  are in `src/weyvox_phone_agent/locales/<code>.json`, with the English text as the key. After a change of a text, change it
  there, too: `uv run pytest tests/test_texts.py` names what is missing.
- To add a language, add a file with the translations and its names to `LANGUAGES` and `IN_ENGLISH` in
  `src/weyvox_phone_agent/texts.py`. The same test compares it with the texts in the code.
- New libraries need a good reason. Versions younger than two weeks are not used.

By contributing you agree that your work is published under the Apache License 2.0.
