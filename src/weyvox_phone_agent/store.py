"""Everything the program remembers, in one SQLite file on this computer."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

_SCHEMA = """
create table if not exists settings (key text primary key, value text not null);

create table if not exists calls (
    id integer primary key autoincrement,
    incoming integer not null,
    number text not null,
    name text not null default '',
    task text not null default '',
    started_at real not null,
    answered_at real,
    ended_at real,
    ending text not null default '',
    detail text not null default '',
    title text not null default '',
    summary text not null default '',
    todo text not null default '',
    messages text not null default '[]',
    problems text not null default '[]',
    cost real,
    voice_seconds real not null default 0
);
create index if not exists calls_by_number on calls (number, started_at desc);

create table if not exists lines (
    call_id integer not null references calls (id) on delete cascade,
    position integer not null,
    who text not null,
    text text not null,
    at real not null,
    primary key (call_id, position)
) without rowid;

create table if not exists chat (
    id integer primary key autoincrement,
    role text not null,
    text text not null,
    card text,
    created_at real not null
);

create table if not exists connections (
    id integer primary key autoincrement,
    kind text not null,
    name text not null,
    settings text not null,
    created_at real not null
);
"""


def data_folder() -> Path:
    """The folder of this program on this computer, created on first use and readable only by its owner."""
    if chosen := os.environ.get("PHONE_AGENT_HOME"):
        folder = Path(chosen).expanduser()
    elif sys.platform == "win32":
        folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "WeyvoxPhoneAgent"
    elif sys.platform == "darwin":
        folder = Path.home() / "Library" / "Application Support" / "WeyvoxPhoneAgent"
    else:
        folder = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "weyvox-phone-agent"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


class Store:
    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript("pragma journal_mode = wal; pragma foreign_keys = on; pragma secure_delete = on;")
        self._db.executescript(_SCHEMA)
        if path != ":memory:" and sys.platform != "win32":
            os.chmod(path, 0o600)

    def close(self) -> None:
        self._db.close()

    # Settings.

    def get(self, key: str, default: Any = None) -> Any:
        row = self._db.execute("select value from settings where key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self._db.execute(
            "insert into settings (key, value) values (?, ?) on conflict (key) do update set value = excluded.value",
            (key, json.dumps(value)),
        )

    # Calls.

    def new_call(self, incoming: bool, number: str, name: str, task: str) -> int:
        return self._db.execute(
            "insert into calls (incoming, number, name, task, started_at) values (?, ?, ?, ?, ?)",
            (int(incoming), number, name, task, time.time()),
        ).lastrowid

    def end_open_calls(self, detail: str) -> None:
        """For calls that were going on when the program was closed."""
        self._db.execute(
            "update calls set ended_at = coalesce(answered_at, started_at), ending = 'failed', detail = ?"
            " where ended_at is null",
            (detail,),
        )

    def update_call(self, call_id: int, **values: Any) -> None:
        for key in ("messages", "problems"):
            if key in values:
                values[key] = json.dumps(values[key])
        columns = ", ".join(f"{key} = ?" for key in values)
        self._db.execute(f"update calls set {columns} where id = ?", (*values.values(), call_id))

    def set_line(self, call_id: int, position: int, line: dict) -> None:
        self._db.execute(
            "insert into lines (call_id, position, who, text, at) values (?, ?, ?, ?, ?)"
            " on conflict (call_id, position) do update set text = excluded.text",
            (call_id, position, line["who"], line["text"], line["at"]),
        )

    def call(self, call_id: int, with_lines: bool = True) -> dict | None:
        row = self._db.execute("select * from calls where id = ?", (call_id,)).fetchone()
        if row is None:
            return None
        call = self._call(row)
        if with_lines:
            lines = self._db.execute("select who, text, at from lines where call_id = ? order by position", (call_id,))
            call["lines"] = [dict(line) for line in lines]
        return call

    def calls(self, limit: int = 50, before: int | None = None, query: str = "", number: str = "") -> list[dict]:
        conditions, values = ["1"], []
        if before:
            conditions.append("id < ?")
            values.append(before)
        if number:
            conditions.append("number = ?")
            values.append(number)
        if query.strip():
            pattern = "%" + query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            conditions.append(
                "(number like ? escape '\\' or name like ? escape '\\'"
                " or title like ? escape '\\' or summary like ? escape '\\'"
                " or exists (select 1 from lines where call_id = calls.id and text like ? escape '\\'))"
            )
            values += [pattern] * 5
        rows = self._db.execute(
            f"select * from calls where {' and '.join(conditions)} order by id desc limit ?", (*values, limit)
        )
        return [self._call(row) for row in rows]

    @staticmethod
    def _call(row: sqlite3.Row) -> dict:
        call = dict(row)
        call["incoming"] = bool(call["incoming"])
        call["messages"], call["problems"] = json.loads(call["messages"]), json.loads(call["problems"])
        return call

    def delete_call(self, call_id: int) -> None:
        self._db.execute("delete from calls where id = ?", (call_id,))

    def delete_all_calls(self) -> None:
        self._db.executescript("delete from calls; vacuum;")

    # The chat with the agent.

    def add_chat(self, role: str, text: str, card: dict | None = None) -> dict:
        message_id = self._db.execute(
            "insert into chat (role, text, card, created_at) values (?, ?, ?, ?)",
            (role, text, json.dumps(card) if card else None, time.time()),
        ).lastrowid
        return self.chat_message(message_id)

    def chat_message(self, message_id: int) -> dict | None:
        row = self._db.execute("select * from chat where id = ?", (message_id,)).fetchone()
        return self._message(row) if row else None

    def set_card(self, message_id: int, card: dict) -> dict | None:
        self._db.execute("update chat set card = ? where id = ?", (json.dumps(card), message_id))
        return self.chat_message(message_id)

    def chat(self, limit: int = 100) -> list[dict]:
        rows = self._db.execute("select * from (select * from chat order by id desc limit ?) order by id", (limit,))
        return [self._message(row) for row in rows]

    @staticmethod
    def _message(row: sqlite3.Row) -> dict:
        message = dict(row)
        message["card"] = json.loads(message["card"]) if message["card"] else None
        return message

    def clear_chat(self) -> None:
        self._db.executescript("delete from chat; vacuum;")

    # Connections to other services.

    def connections(self) -> list[dict]:
        rows = self._db.execute("select * from connections order by id")
        return [{**dict(row), "settings": json.loads(row["settings"])} for row in rows]

    def save_connection(self, kind: str, name: str, settings: dict, connection_id: int | None = None) -> int:
        if connection_id:
            self._db.execute(
                "update connections set name = ?, settings = ? where id = ?",
                (name, json.dumps(settings), connection_id),
            )
            return connection_id
        return self._db.execute(
            "insert into connections (kind, name, settings, created_at) values (?, ?, ?, ?)",
            (kind, name, json.dumps(settings), time.time()),
        ).lastrowid

    def delete_connection(self, connection_id: int) -> None:
        self._db.execute("delete from connections where id = ?", (connection_id,))
