# Weyvox Phone Agent

An open-source AI phone agent that runs on your own computer. It answers your phone number, makes calls for you, writes down
what was said, and lets you listen, take over or hang up at any moment.

You bring a phone number, a voice and a brain, and open a page in your browser. The voice is GPT-Live or Gemini Live, as you
like. The brain can be your Claude subscription or any model you have an API key for. There is no server to rent, no port to
open and no account with us.

<img src="https://raw.githubusercontent.com/weyvox/weyvox-phone-agent/main/docs/call.png" alt="A call that is going on: the transcript, and buttons to take over, stop listening and hang up. Sample data." width="800">

## What it does

- **Answers calls** to your number: tells callers what you told it to tell, takes messages, and lets the phone ring first if you
  like.
- **Makes calls** you ask for in a chat: "Call the garage and ask when the car is ready." You see the call before it is dialled.
- **Shows every call live**: words appear as they are spoken. Listen in, take the call over with your microphone, give it back.
- **Remembers the last five calls** with a number: whoever calls back is told why the agent had called.
- **Writes a note** after each call: what it was about, messages for you, what is left to do.
- **Uses your tools** on calls and in the chat: any web address or MCP server, such as a calendar or a booking system.
- **Lends its phone to other agents**: Claude and others that speak MCP can ask it to call somebody.
- **Speaks the language of the other person** and changes to it by itself. It greets in the language of the country of their
  number, or in the one you name: "Call them in Polish."
- **Its page and its notes** come in seven languages: English, Ukrainian, French, Russian, German, Spanish and Dutch. The page
  follows the language of your browser until you choose another one.

<table>
<tr><th width="50%">The chat</th><th width="50%">The agent and its settings</th></tr>
<tr>
<td><img src="https://raw.githubusercontent.com/weyvox/weyvox-phone-agent/main/docs/chat.png" alt="The chat: the note about a finished call, and a new call that waits for the button. Sample data."></td>
<td><img src="https://raw.githubusercontent.com/weyvox/weyvox-phone-agent/main/docs/agent.png" alt="The settings: phone line, voice, brain, and the agent with its name, two switches and its voice. Sample data."></td>
</tr>
<tr><th>All calls</th><th>A finished call</th></tr>
<tr>
<td><img src="https://raw.githubusercontent.com/weyvox/weyvox-phone-agent/main/docs/calls.png" alt="The list of calls by day, with what each was about. Sample data."></td>
<td><img src="https://raw.githubusercontent.com/weyvox/weyvox-phone-agent/main/docs/record.png" alt="A finished call: the note, the task and the transcript, here in French. Sample data."></td>
</tr>
</table>

## What you need

| For | Service | What it costs |
|---|---|---|
| The phone line | [Telnyx](https://telnyx.com): an account. The program gets the first number itself, see [The number](#the-number) | $1 for an American number and $1 a month, and [the prices of Telnyx](https://telnyx.com/pricing) for the minutes. The credit of a new account covers the start |
| The voice, recommended | [OpenAI](https://platform.openai.com): a key with access to GPT-Live | $0.05 for a minute of a call |
| or | [Google](https://aistudio.google.com/apikey): a key with billing turned on, for Gemini Live | $0.005 for a minute it hears, $0.018 for a minute it speaks, and more the longer the call: see [The voice](#the-voice) |
| The brain, with a subscription | [Claude Code](https://code.claude.com/docs/en/setup) on the same computer, signed in with your Claude plan | Nothing on top of the plan. It counts towards the plan's limits |
| or with an API key | [Anthropic](https://platform.claude.com), OpenAI, Google, or [your own model](#your-own-model) | The price of the model. Claude Haiku 5.5: $0.10 for a million tokens it reads, $0.50 for a million it writes |

Prices as of December 2026. You pay the services directly; this program is free. No subscription covers the voice: it always
needs a key of OpenAI or Google. That key is enough for the brain, too, if you choose the same company there.

The computer has to be on, awake and online for the agent to answer. During a call the program keeps it awake.

## Start

**Windows.** [Download the ZIP](https://github.com/weyvox/weyvox-phone-agent/archive/refs/heads/main.zip), unpack it and
double-click `start.cmd`. If Windows warns about an unknown program, choose *More info*, then *Run anyway*.

**macOS.** Download the ZIP, unpack it and double-click `start.command`. If macOS blocks it, open *System Settings → Privacy &
Security* and choose *Open Anyway*, or type `sh ` in Terminal, drag `start.sh` into the window and press Enter. We have
tried the program on Windows and Linux, but not on a Mac yet: [tell us](https://github.com/weyvox/weyvox-phone-agent/issues) how
it went.

**Linux.**

```sh
git clone https://github.com/weyvox/weyvox-phone-agent
cd weyvox-phone-agent
./start.sh
```

**With [uv](https://docs.astral.sh/uv/)**, if you have it, on any system:

```sh
uvx weyvox-phone-agent
```

**Docker.**

```sh
docker compose up --build -d
docker compose logs phone-agent   # shows the link to open
```

The first start downloads Python and the libraries into the program's folder and changes nothing else on the computer. Then a
page opens and leads you through four steps. Later you change everything in the same place, in the settings:

1. **Phone line.** Paste the Telnyx key. If the account has no number yet, the program gets an American one and connects it. If
   it has numbers, choose one: a number that is already in use moves to the program and goes back when you disconnect the line.
   The settings say which countries the agent may call and how much it may spend in a day.
2. **Voice.** Choose GPT-Live or Gemini Live and paste the key.
3. **Brain.** Choose who thinks: Claude Code with your subscription, or any model of Anthropic, OpenAI, Google or another
   service with an API key. The model answers one short question before it is saved, so you know that it works.
4. **Agent.** Give it a name and a voice. Press the button next to a voice to hear it. Switches decide whether the
   agent always introduces itself as an AI, and whether it answers incoming calls: at once, or after 5 to 30 seconds.

Now call your number. What callers should know, you tell the agent in the chat, beginning with whom it answers for: "Remember
that you answer for Harbour Café, open every day from 9 to 18." It also forgets what you ask it to forget. While a call goes on,
a bar at the top of every page shows it: click it to read along, listen or take over.

### The number

With an empty Telnyx account, the program buys one American number for you, once: $1 at once and $1 a month from your credit
there. It asks Telnyx first whether the account may have one, and pays no more than that. Further numbers you buy at
[Telnyx](https://portal.telnyx.com/#/numbers/buy-numbers) and choose in the settings.

What an account may do depends on its [level](https://portal.telnyx.com/#/account/account-levels), by the rules of Telnyx:

- A trial or paid account that was opened outside the United States can only have numbers of its own country. Then the page
  tells you how to get one. For some countries Telnyx asks for documents.
- A trial account has one number, connects calls only with the one phone number you have verified there, and loses its number
  within 30 days unless you raise the level.

## The voice

Both models hear the other person and speak by themselves, without a detour through text. You can change your choice at any time
in the settings; each has speakers of its own. To choose a speaker, listen to it: it greets you live, in the language of the
page and with the name of your agent, and sounds the way callers will hear it. The service counts that like a few seconds of a
call; hearing the same greeting again is free until you close the program.

| | GPT-Live by OpenAI (recommended) | Gemini Live by Google |
|---|---|---|
| In a conversation | Listens even while it speaks | Takes turns: hears the person out, answers, stops when it is interrupted |
| Price | $0.05 for a minute of a call | $0.005 for a minute it hears, $0.018 for a minute it speaks. What was said before is counted again with every answer, at a lower price, so a long call costs more per minute than a short one |
| Speakers | 39, many with an accent of their own | 30, each in every language |

For Gemini Live, turn on [billing](https://aistudio.google.com/billing) for the project of the key. Without it, Google may use
what is said on calls to improve its products, and people there may read it; in the European Economic Area, Switzerland and the
United Kingdom its terms require billing. They also allow the service only for professional or business use and not for medical
advice.

## The brain

You can change the brain at any time. The new one goes on where the last one was: the chat, the calls and what the agent was told
to remember are kept by this program, not by the model.

### Your Claude subscription

1. [Install Claude Code](https://code.claude.com/docs/en/setup) on the computer that runs this program.
2. Open a terminal, type `claude auth login` and sign in with your own account.
3. Choose *Claude Code* in the *Brain* step, and a model. Newer models may need a newer Claude Code: `claude update`.

The program then runs Claude Code for every call, for the chat and for the notes. It never sees your sign-in. In these runs
everything Claude Code could do on your computer is switched off: it has the tools of the phone agent and nothing else.

- **Limits.** Thinking counts towards the limits of your plan. When they are used up, the voice goes on talking, but it cannot
  look anything up, and there is no note after the call until they reset. The transcript is always there.
- **Whose phone.** Pro, Max and Ultra are personal plans, meant for ordinary use by one person. Anthropic's terms for consumers
  in the EEA and Switzerland allow private purposes only. For the phone of a company, use a Team or Enterprise plan or an API
  key.
- **Docker.** The container has no Claude Code. Use a model with a key there.

This project is not made or endorsed by Anthropic.

### A key of Anthropic, OpenAI or Google

The list has all their models that can think and use tools, the quickest first. Once there is a key, it shows what this key can
use, new models too. A quick model suits calls best, because a person is waiting for the answer.

### Your own model

Choose *Your own model* and enter an address, a key and the name of a model. Every service whose API is compatible with OpenAI's
will do, as long as the model can use tools. If the service tells its models, you can choose from a list.

| Service | Address |
|---|---|
| Mistral | `https://api.mistral.ai/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| Groq | `https://api.groq.com/openai/v1` |
| Ollama on this computer | `http://localhost:11434/v1`, no key. From Docker Desktop: `http://host.docker.internal:11434/v1` |

Take a quick model. The caller waits while it thinks, and if that takes too long, the agent says that it cannot check right now.

## How it works

```mermaid
flowchart LR
  phone([Phone]) <--> telnyx[Telnyx]
  telnyx <-- "TLS and SRTP" --> program
  subgraph computer [Your computer]
    program[Weyvox Phone Agent] <--> page[Page in the browser]
    program --- data[(Calls, notes, chat)]
  end
  program <-- "sound" --> voice[Voice: GPT-Live or Gemini Live]
  program <-- "words" --> brain[Brain: Claude Code or the model you choose]
```

The program signs in to Telnyx like a desk phone. That is why it works behind a home router: it opens the connection itself and
nobody can connect to it from outside. The voice listens and talks without waiting for anyone; the brain follows the
conversation, uses the tools and tells the voice what to say when something has to be looked up or decided.

## Rules for calling people

You are the one who calls, so the law of your country and of theirs applies to you.

- The agent says at the start of a call that it is an AI. You can switch that off; asked about it, it tells the truth all the
  same. Before you do, look at the law: in the European Union, for example, people have to be told that they are talking to an
  AI ([Article 50 of the AI Act](https://artificialintelligenceact.eu/article/50/)).
- It is made for calls you would make yourself, one at a time. It has no call lists and no automatic redialling, and we will
  not add them. In many places calling people with an artificial voice needs their consent first.
- What is said is written down on your computer. Where the law asks for it, tell people. Sound is not recorded.
- It cannot call emergency numbers. **Never rely on it to get help.**

## Your data

Calls, notes and the chat are in one folder on your computer, and you can delete them on the page. Keys go into the key store of
your system. During a call the sound goes to Telnyx and to the company whose voice you chose, and the words go to the model you
chose as the brain; their terms apply to that. With a personal Claude plan, a setting in your Claude account decides whether
Anthropic may train its models on them. Nothing is sent to Weyvox: no statistics, no error reports.

| System | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\WeyvoxPhoneAgent` |
| macOS | `~/Library/Application Support/WeyvoxPhoneAgent` |
| Linux | `~/.local/share/weyvox-phone-agent` |

How it is protected, and what to watch out for: [SECURITY.md](SECURITY.md).

## Let other agents make calls

The **Connections** page shows the settings to copy into Claude or any other agent that speaks MCP. It gets five tools:
`place_call`, `call_status`, `list_calls`, `get_transcript` and `hang_up`. A call another agent asks for waits in your chat
until you press *Call*. You can switch that off; your countries and your daily limit still apply.

## Settings for servers

| Variable | Meaning |
|---|---|
| `TELNYX_API_KEY`, `OPENAI_API_KEY` or `GEMINI_API_KEY`, `BRAIN_API_KEY` | Keys from the environment. They are used instead of stored ones and are not saved. |
| `PHONE_AGENT_HOME` | The folder for the data |
| `PHONE_AGENT_KEYS=file` | Keep the keys in a file in that folder instead of the system's key store |
| `PHONE_AGENT_PORT`, `PHONE_AGENT_HOST` | Where the page listens. The default is `127.0.0.1:4780` |
| `PHONE_AGENT_ALLOWED_HOSTS` | Other names, with the port, under which the page may be opened, separated by commas |

`weyvox-phone-agent --help` shows the options of the command. Update by downloading the new version; your data stays.

## If something does not work

- **The line stays off.** The reason is on the page, under the menu. The program needs outgoing connections to
  `sip.telnyx.com` on port 5061 (TCP) and outgoing UDP. Some company networks block them.
- **Calls to a country are refused.** Allow the country in the settings. Telnyx may also ask you to verify your account first.
- **The other person hears nothing.** Usually a firewall that stops UDP. Try another network to be sure.
- **Anything else.** Start with `--verbose` and [open an issue](https://github.com/weyvox/weyvox-phone-agent/issues). Remove
  numbers and names first.

## From Weyvox

[Weyvox](https://weyvox.com) is a platform for businesses of any size, on the web and in apps for iPhone and Android. You
connect your email, phone number, social networks and other services, and AI agents do the everyday work in them, within the
permissions you set. This program is a gift to people who want just the phone, on their own computer and with their own keys. If
you would rather not deal with keys at all, Weyvox does the same without them.

## Licence

[Apache 2.0](LICENSE). Use it, change it and build on it, also for money. The name Weyvox and the logo are not part of the
licence: see [NOTICE](NOTICE). The program is provided as it is, without warranty. Weyvox is not affiliated with Telnyx, OpenAI,
Anthropic or Google.

Want to help? [CONTRIBUTING.md](CONTRIBUTING.md).

<!-- mcp-name: io.github.weyvox/weyvox-phone-agent -->
