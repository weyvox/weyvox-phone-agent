# Security

## Reporting a problem

Please use **Security → Report a vulnerability** on GitHub. The report is private until there is a fix. Do not open a public
issue for a security problem, and do not include real keys, numbers or transcripts.

Only the latest version gets fixes.

## What the program protects, and how

| What | How |
|---|---|
| Keys | Kept in the system's key store (Windows Credential Manager, macOS Keychain, Secret Service). Without one, in a file only your user account can read. They are never sent to the browser and never written to the log. |
| The page | Listens on `127.0.0.1` only. The address, the origin of each request and a session token are checked, so other web pages open in your browser cannot reach it. A strict content security policy allows no foreign scripts. |
| The phone line | One outgoing TLS connection to Telnyx, encrypted sound (SRTP). No port is opened to the internet. |
| Money | Only countries on your list, a daily limit that Telnyx itself enforces, one call at a time, at most 15 minutes for a call. The program buys one thing: the first number of an empty Telnyx account, once, for $1 and $1 a month at most, and the page says so before you connect the account. |
| Claude Code, if you use it | Runs as Anthropic publishes it, signed in by you; the program never sees the sign-in and does not pass its own keys on. Its built-in tools, hooks and commands are off, so a caller cannot reach your files through it. It finds the tools of a conversation at an address on this computer with a secret in it, which ends with the conversation. |
| Calls | A person confirms every outgoing call, unless you switch that off for other agents. Emergency numbers and short codes are refused. |

## What you should know

- **Whoever calls can try to talk the agent into things.** It only knows what you told it in the chat to remember,
  and it can only use the tools you allowed on calls. Put nothing there that a stranger must not hear, and allow no tool a
  stranger must not use.
- **A caller's number can be faked.** The agent uses it to recognise earlier calls: whoever calls back from it is told why the
  agent had called. It is told to keep everything else about those calls to itself. Do not use the number as proof of who is
  calling.
- **Programs that run under your user account can read what you can read**, including the data folder.
- `--host` with anything but `127.0.0.1` makes the page reachable from other computers, over plain HTTP. Do that only
  behind something that adds HTTPS and a login of its own.
