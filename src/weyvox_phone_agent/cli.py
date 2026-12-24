"""Starting the program: `weyvox-phone-agent`, or `weyvox-phone-agent mcp` for other agents on this computer."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import secrets
import socket
import sys
import webbrowser
from pathlib import Path

import uvicorn

from . import __version__, texts
from .agent import PhoneAgent
from .keys import KeyStore
from .store import Store, data_folder
from .texts import t
from .web.server import create_app

PORT = 4780
LOCAL_FILE = "local.json"  # the address and the token of the running program, for `mcp`


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="weyvox-phone-agent",
        description="An AI phone agent on your own computer. Without a command it starts and opens in the browser.",
    )
    parser.add_argument(
        "command", nargs="?", choices=["run", "mcp"], default="run", help="mcp: let another AI agent use it"
    )
    parser.add_argument("--port", type=int, default=int(os.environ.get("PHONE_AGENT_PORT") or PORT))
    parser.add_argument(
        "--host",
        default=os.environ.get("PHONE_AGENT_HOST") or "127.0.0.1",
        help="the address to listen on; keep the default unless the program runs in a container",
    )
    parser.add_argument("--no-browser", action="store_true", help="only print the link")
    parser.add_argument("--verbose", action="store_true", help="show more of what happens")
    parser.add_argument("--version", action="version", version=__version__)
    arguments = parser.parse_args()
    if arguments.command == "mcp":
        from .mcp_server import run

        run()
        return
    sys.stdout.reconfigure(errors="replace")  # a window or a log file that cannot show every letter
    logging.basicConfig(
        level=logging.DEBUG if arguments.verbose else logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S"
    )
    for name in ("httpx2", "httpcore2", "websockets", "uvicorn.access", "keyring", "asyncio", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run(arguments.host, arguments.port, not arguments.no_browser))


async def _run(host: str, port: int, open_browser: bool) -> None:
    folder = data_folder()
    texts.choose(texts.of_this_computer())
    if _taken(host, port):
        running = _running(folder)
        if running and running["port"] == port:
            print(f"\n  {t('The program is already running. Open it here:')}\n\n  {running['link']}\n")
            if open_browser:
                webbrowser.open(running["link"])
            return
        sys.exit(
            t(
                "Port {port} is used by another program. Start with another one, for example: --port {next}",
                port=port,
                next=port + 1,
            )
        )
    store = Store(folder / "phone-agent.db")
    keys = KeyStore(folder)
    agent = PhoneAgent(store, keys)
    token = keys.get("session") or secrets.token_urlsafe(32)
    keys.set("session", token)
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
    hosts |= {
        name.strip().lower() for name in os.environ.get("PHONE_AGENT_ALLOWED_HOSTS", "").split(",") if name.strip()
    }
    link = f"http://localhost:{port}/open?token={token}"
    local = folder / LOCAL_FILE
    _write_private(local, {"port": port, "token": token, "link": link})
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(agent, token, hosts),
            host=host,
            port=port,
            log_level="warning",
            ws="websockets-sansio",
            timeout_graceful_shutdown=5,  # a browser that was killed must not keep the program from closing
        )
    )
    await agent.start(f"http://{_reachable(host)}:{port}")
    words = [
        f"\n  Weyvox Phone Agent {__version__}\n\n  {t('Open it in the browser:')}\n  {link}\n",
        f"  {t('Keep this window open: the agent answers the phone while the program is running.')}",
        f"  {t('To stop it, press Ctrl+C.')}\n",
    ]
    if not _is_local(host):
        warning = t(
            "The program listens on every network address. Make sure that only you can reach port {port}.", port=port
        )
        words.append(f"  {warning}\n")
    # At once, also when the output goes to a file or to a service's log.
    print("\n".join(words), flush=True)
    if open_browser:
        asyncio.get_running_loop().call_later(0.8, webbrowser.open, link)
    try:
        await server.serve()
    finally:
        with contextlib.suppress(OSError):
            local.unlink()
        await agent.stop()


def _is_local(host: str) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _taken(host: str, port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((_reachable(host), port)) == 0


def _reachable(host: str) -> str:
    """The name under which this computer reaches the program itself."""
    return "127.0.0.1" if host in ("0.0.0.0", "localhost") else host


def _running(folder: Path) -> dict | None:
    try:
        return json.loads((folder / LOCAL_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def _write_private(path: Path, data: dict) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        json.dump(data, file)
