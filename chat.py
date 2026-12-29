#!/usr/bin/env python3
"""Native terminal client for 360 Chat.

Uses the same Supabase Auth session, profiles, messages, channels, and DM tables
as the 360 web client. Only the Python standard library is required.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import select
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path


SUPABASE_URL = os.environ.get("360_SUPABASE_URL", "https://wiswfpfsjiowtrdyqpxy.supabase.co").rstrip("/")
SUPABASE_ANON_KEY = os.environ.get("360_SUPABASE_ANON_KEY", "")
POLL_INTERVAL = 2.0
PROFILE_FIELDS = (
    "id,username,email,avatar_url,role,tag,banned,muted_until,"
    "birthdate,age_verified,age_exception"
)


class ChatError(Exception):
    """An API or chat error that can be shown directly to the user."""


class SupabaseError(ChatError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Supabase:
    def __init__(self, token: str | None = None):
        if not SUPABASE_ANON_KEY:
            raise ChatError("The CLI could not load its Supabase public API key. Reinstall or update 360 CLI.")
        self.token = token

    def request(self, path, method="GET", params=None, payload=None, prefer=None, token=None):
        url = SUPABASE_URL + "/" + path.lstrip("/")
        if params:
            url += "?" + urllib.parse.urlencode(params, safe="(),.*:")
        headers = {
            "apikey": SUPABASE_ANON_KEY,
            "Authorization": "Bearer " + (token or self.token or SUPABASE_ANON_KEY),
            "Accept": "application/json",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if prefer:
            headers["Prefer"] = prefer
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                detail = json.loads(raw.decode("utf-8"))
                message = (
                    detail.get("message")
                    or detail.get("msg")
                    or detail.get("error_description")
                    or detail.get("error")
                    or raw.decode("utf-8", errors="replace")
                )
            except (ValueError, AttributeError):
                message = raw.decode("utf-8", errors="replace") or str(exc)
            raise SupabaseError(str(message)[:500], exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ChatError("Could not reach 360 Chat: " + str(getattr(exc, "reason", exc))) from None
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return raw.decode("utf-8", errors="replace")

    def sign_in(self, email, password):
        result = self.request(
            "auth/v1/token",
            method="POST",
            params=[("grant_type", "password")],
            payload={"email": email, "password": password},
            token=SUPABASE_ANON_KEY,
        )
        self.token = result.get("access_token")
        return result

    def refresh(self, refresh_token):
        result = self.request(
            "auth/v1/token",
            method="POST",
            params=[("grant_type", "refresh_token")],
            payload={"refresh_token": refresh_token},
            token=SUPABASE_ANON_KEY,
        )
        self.token = result.get("access_token")
        return result

    def sign_out(self):
        if self.token:
            try:
                self.request("auth/v1/logout", method="POST")
            except ChatError:
                pass


def session_path():
    base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return base / "360-cli" / "chat-session.json"


def save_session(session):
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    temp = path.with_suffix(".tmp")
    descriptor = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(
            {
                "refresh_token": session["refresh_token"],
                "user_id": (session.get("user") or {}).get("id"),
                "email": (session.get("user") or {}).get("email"),
            },
            stream,
        )
        stream.write("\n")
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def clear_session():
    try:
        session_path().unlink()
    except FileNotFoundError:
        pass


def restore_session(api):
    path = session_path()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        clear_session()
        return None
    refresh_token = saved.get("refresh_token")
    if not refresh_token:
        clear_session()
        return None
    try:
        session = api.refresh(refresh_token)
        save_session(session)
        return session
    except SupabaseError as exc:
        if exc.status in (400, 401, 403):
            clear_session()
            return None
        raise


def login(api):
    print("Sign in to your 360 account.")
    email = input("Email: ").strip()
    if not email:
        raise ChatError("An email address is required.")
    password = getpass.getpass("Password: ")
    if not password:
        raise ChatError("A password is required.")
    session = api.sign_in(email, password)
    if not session.get("access_token") or not session.get("refresh_token") or not session.get("user", {}).get("id"):
        raise ChatError("360 did not return a complete sign-in session.")
    save_session(session)
    print("Signed in as " + (session["user"].get("email") or email) + ".")
    return session


def postgrest_in(values):
    return "in.(" + ",".join(str(value) for value in values) + ")"


def get_profile(api, user_id):
    rows = api.request(
        "rest/v1/profiles",
        params=[
            ("select", PROFILE_FIELDS),
            ("id", "eq." + user_id),
            ("limit", "1"),
        ],
    )
    if not rows:
        raise ChatError("Your 360 profile could not be found. Open 360 Chat on the website and check your account.")
    return rows[0]


def age_on(birthdate, today=None):
    today = today or date.today()
    years = today.year - birthdate.year
    if (today.month, today.day) < (birthdate.month, birthdate.day):
        years -= 1
    return years


def verify_age(api, profile, user_id):
    if profile.get("age_verified") or profile.get("age_exception"):
        return

    stored = profile.get("birthdate")
    if stored:
        try:
            born = date.fromisoformat(str(stored)[:10])
            age = age_on(born)
            if age >= 13:
                api.request(
                    "rest/v1/profiles",
                    method="PATCH",
                    params=[("id", "eq." + user_id)],
                    payload={"age_verified": True},
                    prefer="return=minimal",
                )
                return
            raise ChatError("360 Chat requires users to be at least 13. Your account is not eligible.")
        except ValueError:
            pass

    print("\n360 Chat requires age verification before access.")
    raw = input("Date of birth (YYYY-MM-DD): ").strip()
    try:
        born = date.fromisoformat(raw)
    except ValueError:
        raise ChatError("Enter a valid date in YYYY-MM-DD format.") from None
    age = age_on(born)
    if age < 13:
        raise ChatError("360 Chat requires users to be at least 13.")
    if age > 120 or born > date.today():
        raise ChatError("That date of birth is not valid.")

    current_year = date.today().year
    birth_month = born.strftime("%B")
    print("\nQuick verification")
    try:
        year_answer = int(input("What year were you born? ").strip())
        age_answer = int(input("How old will you turn this calendar year? ").strip())
    except ValueError:
        raise ChatError("The verification answers must be numeric where requested.") from None
    month_answer = input("What month were you born in? ").strip().lower()
    score = 0
    if year_answer == born.year:
        score += 1
    if age_answer in (current_year - born.year, current_year - born.year - 1):
        score += 1
    if month_answer == birth_month.lower() or (
        len(month_answer) >= 3 and birth_month.lower().startswith(month_answer)
    ):
        score += 1
    if score < 2:
        raise ChatError("The verification answers did not match the date of birth.")
    api.request(
        "rest/v1/profiles",
        method="PATCH",
        params=[("id", "eq." + user_id)],
        payload={"birthdate": raw, "age_verified": True},
        prefer="return=minimal",
    )
    print("Age verified.")


def check_chat_access(profile):
    if profile.get("banned"):
        raise ChatError("Your account is banned from 360 Chat.")
    muted_until = profile.get("muted_until")
    if muted_until:
        try:
            expiry = datetime.fromisoformat(str(muted_until).replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if expiry > datetime.now(timezone.utc):
                raise ChatError("Your account is muted until " + expiry.astimezone().strftime("%Y-%m-%d %H:%M %Z") + ".")
        except ValueError:
            pass


def list_rooms(api, user_id):
    rooms = [
        {
            "type": "public",
            "id": "public",
            "name": "general",
            "label": "#general",
            "server_id": None,
            "server_name": "360 Chat",
        }
    ]

    memberships = api.request(
        "rest/v1/server_members",
        params=[
            ("select", "server_id"),
            ("user_id", "eq." + user_id),
        ],
    ) or []
    server_ids = list(dict.fromkeys(row["server_id"] for row in memberships if row.get("server_id")))
    if server_ids:
        servers = api.request(
            "rest/v1/servers",
            params=[
                ("select", "id,name"),
                ("id", postgrest_in(server_ids)),
                ("order", "name.asc"),
            ],
        ) or []
        server_names = {server["id"]: server.get("name") or "Server" for server in servers}
        channels = api.request(
            "rest/v1/channels",
            params=[
                ("select", "id,name,server_id,position"),
                ("server_id", postgrest_in(server_ids)),
                ("order", "position.asc,name.asc"),
            ],
        ) or []
        for channel in channels:
            server_id = channel.get("server_id")
            rooms.append(
                {
                    "type": "channel",
                    "id": channel["id"],
                    "name": channel.get("name") or "channel",
                    "label": (server_names.get(server_id, "Server") + " / #" + (channel.get("name") or "channel")),
                    "server_id": server_id,
                    "server_name": server_names.get(server_id, "Server"),
                }
            )

    participant_rows = api.request(
        "rest/v1/dm_participants",
        params=[
            ("select", "dm_id"),
            ("user_id", "eq." + user_id),
        ],
    ) or []
    dm_ids = list(dict.fromkeys(row["dm_id"] for row in participant_rows if row.get("dm_id")))
    if dm_ids:
        dms = api.request(
            "rest/v1/direct_messages",
            params=[
                ("select", "id,name,is_group,updated_at,user_a,user_b"),
                ("id", postgrest_in(dm_ids)),
                ("order", "updated_at.desc"),
            ],
        ) or []
        all_parts = api.request(
            "rest/v1/dm_participants",
            params=[
                ("select", "dm_id,user_id"),
                ("dm_id", postgrest_in(dm_ids)),
            ],
        ) or []
        participants = {}
        for row in all_parts:
            participants.setdefault(row["dm_id"], []).append(row["user_id"])
        other_ids = set()
        for dm in dms:
            ids = participants.get(dm["id"]) or [dm.get("user_a"), dm.get("user_b")]
            other_ids.update(value for value in ids if value and value != user_id)
        profile_names = {}
        if other_ids:
            profiles = api.request(
                "rest/v1/profiles",
                params=[
                    ("select", "id,username"),
                    ("id", postgrest_in(sorted(other_ids))),
                ],
            ) or []
            profile_names = {row["id"]: row.get("username") or "User" for row in profiles}
        for dm in dms:
            ids = participants.get(dm["id"]) or [dm.get("user_a"), dm.get("user_b")]
            others = [value for value in ids if value and value != user_id]
            label = dm.get("name") or ", ".join(profile_names.get(value, "User") for value in others) or "Direct message"
            rooms.append(
                {
                    "type": "dm",
                    "id": dm["id"],
                    "name": label,
                    "label": "@" + label,
                    "server_id": None,
                    "server_name": "Direct Messages",
                }
            )
    return rooms


def choose_room(rooms):
    print("\nYour 360 Chat rooms")
    for index, room in enumerate(rooms, start=1):
        marker = "DM" if room["type"] == "dm" else ("#" if room["type"] == "public" else "")
        print("  {:>2}. {} {}".format(index, marker, room["label"]))
    print("  Enter for #general")
    while True:
        choice = input("Room › ").strip()
        if not choice:
            return rooms[0]
        if choice.lower() in ("q", "b", "back"):
            return rooms[0]
        try:
            index = int(choice)
        except ValueError:
            print("Enter a room number, or press Enter for #general.")
            continue
        if 1 <= index <= len(rooms):
            return rooms[index - 1]
        print("That room number is not in the list.")


def open_dm(api, user_id, username):
    matches = api.request(
        "rest/v1/profiles",
        params=[
            ("select", "id,username"),
            ("username", "ilike." + username.lstrip("@")),
            ("limit", "10"),
        ],
    ) or []
    matches = [row for row in matches if row.get("id") != user_id]
    exact = [row for row in matches if (row.get("username") or "").lower() == username.lstrip("@").lower()]
    if exact:
        matches = exact
    if not matches:
        raise ChatError("No 360 user found with that username.")
    if len(matches) > 1:
        print("Several accounts match:")
        for index, row in enumerate(matches, start=1):
            print("  {}. @{}".format(index, row.get("username") or "User"))
        try:
            selected = int(input("Choose a user › ").strip())
        except ValueError:
            raise ChatError("Enter a valid user number.") from None
        if selected < 1 or selected > len(matches):
            raise ChatError("That user number is not valid.")
        target = matches[selected - 1]
    else:
        target = matches[0]

    target_id = target["id"]
    existing = api.request(
        "rest/v1/direct_messages",
        params=[
            ("select", "id"),
            ("or", "(and(user_a.eq.{0},user_b.eq.{1}),and(user_a.eq.{1},user_b.eq.{0}))".format(user_id, target_id)),
            ("order", "updated_at.desc"),
            ("limit", "1"),
        ],
    ) or []
    if existing:
        dm_id = existing[0]["id"]
    else:
        made = api.request(
            "rest/v1/direct_messages",
            method="POST",
            payload={"user_a": user_id, "user_b": target_id, "created_by": user_id},
            prefer="return=representation",
        )
        if not made:
            raise ChatError("360 did not return the new direct-message room.")
        dm_id = made[0]["id"]
        api.request(
            "rest/v1/dm_participants",
            method="POST",
            payload=[
                {"dm_id": dm_id, "user_id": user_id},
                {"dm_id": dm_id, "user_id": target_id},
            ],
            prefer="return=minimal",
        )
    return {
        "type": "dm",
        "id": dm_id,
        "name": target.get("username") or "Direct message",
        "label": "@" + (target.get("username") or "Direct message"),
        "server_id": None,
        "server_name": "Direct Messages",
    }


def discover_server(api):
    servers = api.request(
        "rest/v1/rpc/discover_servers",
        method="POST",
        payload={"p_query": None, "p_category": None, "p_limit": 100, "p_offset": 0},
    ) or []
    if not servers:
        print("No public servers were returned.")
        return
    print("\nDiscover public servers")
    for index, server in enumerate(servers, start=1):
        status = "joined" if server.get("is_member") else ("passcode required" if server.get("has_passcode") else "public")
        print("  {:>2}. {}  ({})".format(index, server.get("name") or "Server", status))
    try:
        selected = int(input("Join server number, or Enter to cancel › ").strip())
    except ValueError:
        return
    if selected < 1 or selected > len(servers):
        return
    server = servers[selected - 1]
    if server.get("is_member"):
        print("You have already joined that server.")
        return
    passcode = None
    if server.get("has_passcode"):
        passcode = getpass.getpass("Server passcode: ")
        result = api.request(
            "rest/v1/rpc/join_server_with_passcode",
            method="POST",
            payload={"p_server_id": server["id"], "p_passcode": passcode or None},
        )
    else:
        result = api.request(
            "rest/v1/rpc/join_server",
            method="POST",
            payload={"p_server_id": server["id"]},
        )
    if not result:
        raise ChatError("360 could not join that server.")
    print("Joined " + (server.get("name") or "the server") + ".")
    return


def safe_text(value):
    output = []
    for char in str(value or ""):
        code = ord(char)
        if char in "\n\t" or (code >= 32 and not 127 <= code <= 159):
            output.append(char)
    return "".join(output).replace("\r", "")


def message_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%H:%M")
    except (TypeError, ValueError):
        return "--:--"


def format_message(message):
    username = safe_text(message.get("username") or "Unknown").replace("\n", " ")
    text = safe_text(message.get("text") or "")
    if text.startswith("enc1:"):
        text = "[encrypted message]"
    attachment = message.get("file_url") or message.get("voice_note_url")
    prefix = "[{}] {}: ".format(message_time(message.get("created_at")), username)
    lines = text.splitlines() or [""]
    rendered = [prefix + lines[0]]
    rendered.extend(" " * len(prefix) + line for line in lines[1:])
    if attachment:
        rendered.append(" " * len(prefix) + "[attachment] " + safe_text(attachment))
    return "\n".join(rendered)


def fetch_messages(api, room):
    table = "dm_messages" if room["type"] == "dm" else "messages"
    params = [("select", "id,user_id,username,text,file_url,voice_note_url,created_at,deleted_at")]
    if room["type"] == "dm":
        params.append(("dm_id", "eq." + room["id"]))
    elif room["type"] == "channel":
        params.extend(
            [
                ("channel_id", "eq." + room["id"]),
                ("thread_id", "is.null"),
            ]
        )
    else:
        params.extend(
            [
                ("channel_id", "is.null"),
                ("dm_id", "is.null"),
                ("server_id", "is.null"),
                ("thread_id", "is.null"),
            ]
        )
    params.extend(
        [
            ("deleted_at", "is.null"),
            ("order", "created_at.desc"),
            ("limit", "50"),
        ]
    )
    rows = api.request("rest/v1/" + table, params=params) or []
    return list(reversed(rows))


def filter_profanity(text):
    substitutions = {
        "a": "[a4@]", "b": "[b8]", "c": "[ck]", "e": "[e3]",
        "f": "[f]", "g": "[g9]", "i": "[i1!|]", "o": "[o0]",
        "s": "[s5$]", "t": "[t7+]",
    }
    words = (
        "".join(chr(value) for value in (102, 117, 99, 107)),
        "".join(chr(value) for value in (115, 104, 105, 116)),
        "".join(chr(value) for value in (98, 105, 116, 99, 104)),
        "".join(chr(value) for value in (99, 117, 110, 116)),
        "".join(chr(value) for value in (98, 97, 115, 116, 97, 114, 100)),
    )
    for word in words:
        parts = [substitutions.get(char, re.escape(char)) for char in word]
        expression = r"[\s_.\-*]*".join(parts)
        pattern = re.compile(r"(?<![a-z])" + expression + r"(?![a-z])", re.IGNORECASE)
        text = pattern.sub(lambda match: "*" * len(match.group(0)), text)
    return text


def send_message(api, user_id, profile, room, text):
    text = filter_profanity(text)
    payload = {
        "user_id": user_id,
        "username": profile.get("username") or profile.get("email") or "User",
        "avatar_url": profile.get("avatar_url"),
        "tag": profile.get("tag"),
        "role": profile.get("role") or "user",
        "text": text,
    }
    if room["type"] == "dm":
        payload["dm_id"] = room["id"]
        api.request("rest/v1/dm_messages", method="POST", payload=payload, prefer="return=minimal")
        api.request(
            "rest/v1/direct_messages",
            method="PATCH",
            params=[("id", "eq." + room["id"])],
            payload={"updated_at": datetime.now(timezone.utc).isoformat()},
            prefer="return=minimal",
        )
    else:
        if room["type"] == "channel":
            payload["channel_id"] = room["id"]
        api.request("rest/v1/messages", method="POST", payload=payload, prefer="return=minimal")


def print_messages(messages, seen, force=False):
    printed = False
    for message in messages:
        message_id = str(message.get("id") or "")
        if message_id and message_id in seen:
            continue
        if message_id:
            seen.add(message_id)
        print(format_message(message))
        printed = True
    if len(seen) > 1500:
        seen.clear()
        seen.update(str(row.get("id")) for row in messages if row.get("id"))
    if printed:
        sys.stdout.flush()


def load_room(api, room, seen, initial=False):
    messages = fetch_messages(api, room)
    if initial:
        for message in messages:
            if message.get("id"):
                seen.add(str(message["id"]))
        messages = messages[-30:]
        if messages:
            print("\nRecent messages")
            for message in messages:
                print(format_message(message))
        else:
            print("\nNo messages in this room yet.")
        return
    print_messages(messages, seen)


def read_live_line(prompt, on_tick):
    if not sys.stdin.isatty():
        return input(prompt)
    if os.name == "nt":
        import msvcrt

        buffer = ""
        print(prompt, end="", flush=True)
        next_poll = time.monotonic() + POLL_INTERVAL
        while True:
            if msvcrt.kbhit():
                char = msvcrt.getwch()
                if char in ("\r", "\n"):
                    print()
                    return buffer
                if char == "\003":
                    raise KeyboardInterrupt
                if char in ("\b", "\x7f"):
                    buffer = buffer[:-1]
                elif char == "\x1b":
                    continue
                elif char.isprintable():
                    buffer += char
                sys.stdout.write("\r\033[2K" + prompt + buffer)
                sys.stdout.flush()
            if time.monotonic() >= next_poll:
                on_tick()
                sys.stdout.write("\r\033[2K" + prompt + buffer)
                sys.stdout.flush()
                next_poll = time.monotonic() + POLL_INTERVAL
            time.sleep(0.05)

    import termios
    import tty

    descriptor = sys.stdin.fileno()
    original = termios.tcgetattr(descriptor)
    buffer = ""
    escape_remaining = 0
    print(prompt, end="", flush=True)
    next_poll = time.monotonic() + POLL_INTERVAL
    try:
        tty.setcbreak(descriptor)
        while True:
            timeout = max(0, min(0.2, next_poll - time.monotonic()))
            ready, _, _ = select.select([sys.stdin], [], [], timeout)
            if ready:
                char = sys.stdin.read(1)
                if escape_remaining:
                    escape_remaining -= 1
                    continue
                if char == "\x1b":
                    escape_remaining = 2
                    continue
                if char in ("\r", "\n"):
                    print()
                    return buffer
                if char == "\x03":
                    raise KeyboardInterrupt
                if char in ("\x7f", "\b"):
                    buffer = buffer[:-1]
                elif char == "\x04":
                    print()
                    return ":quit"
                elif char.isprintable():
                    buffer += char
                sys.stdout.write("\r\033[2K" + prompt + buffer)
                sys.stdout.flush()
            if time.monotonic() >= next_poll:
                on_tick()
                sys.stdout.write("\r\033[2K" + prompt + buffer)
                sys.stdout.flush()
                next_poll = time.monotonic() + POLL_INTERVAL
    finally:
        termios.tcsetattr(descriptor, termios.TCSADRAIN, original)


def chat(api, session, profile):
    user_id = session["user"]["id"]
    rooms = list_rooms(api, user_id)
    room = choose_room(rooms)
    seen = set()
    running = True

    def switch_to(next_room):
        nonlocal room, seen
        room = next_room
        seen = set()
        print("\n" + "=" * 56)
        print("360 Chat · " + room["label"])
        print("=" * 56)
        load_room(api, room, seen, initial=True)

    def poll():
        try:
            load_room(api, room, seen)
        except ChatError as exc:
            print("\n[Chat connection] " + str(exc))

    switch_to(room)
    print("\nType a message and press Enter. Use :help for chat controls.")
    while running:
        try:
            line = read_live_line("> ", poll).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nLeaving 360 Chat.")
            break
        if not line:
            continue
        if line.startswith(":"):
            parts = line[1:].split(maxsplit=1)
            command = parts[0].lower() if parts else ""
            argument = parts[1].strip() if len(parts) > 1 else ""
            if command in ("quit", "exit", "q"):
                running = False
            elif command in ("help", "?"):
                print("  :rooms           Choose a room")
                print("  :dm USERNAME     Open or start a direct message")
                print("  :discover        Browse and join public servers")
                print("  :general         Return to #general")
                print("  :refresh         Reload the room list and messages")
                print("  :quit            Leave chat")
                print("  /me TEXT         Send an action-style message")
            elif command == "rooms":
                try:
                    rooms = list_rooms(api, user_id)
                    switch_to(choose_room(rooms))
                except ChatError as exc:
                    print("Could not load rooms: " + str(exc))
            elif command == "dm":
                if not argument:
                    print("Usage: :dm USERNAME")
                    continue
                try:
                    switch_to(open_dm(api, user_id, argument))
                except ChatError as exc:
                    print("Could not open DM: " + str(exc))
            elif command == "discover":
                try:
                    discover_server(api)
                    rooms = list_rooms(api, user_id)
                except ChatError as exc:
                    print("Server discovery failed: " + str(exc))
            elif command == "general":
                switch_to(rooms[0])
            elif command == "refresh":
                try:
                    rooms = list_rooms(api, user_id)
                    current = next((item for item in rooms if item["type"] == room["type"] and item["id"] == room["id"]), None)
                    if current:
                        switch_to(current)
                    else:
                        switch_to(rooms[0])
                except ChatError as exc:
                    print("Refresh failed: " + str(exc))
            else:
                print("Unknown local command. Type :help.")
            continue

        message = line
        if line.startswith("/"):
            command, _, argument = line.partition(" ")
            if command == "/help":
                print("Supported: /me TEXT, /shrug, /lenny, /tableflip, /unflip. Use :help for CLI controls.")
                continue
            if command == "/me" and argument.strip():
                message = "_" + (profile.get("username") or "User") + " " + argument.strip() + "_"
            elif command == "/shrug":
                message = "¯\\_(ツ)_/¯"
            elif command == "/lenny":
                message = "( ͡° ͜ʖ ͡°)"
            elif command == "/tableflip":
                message = "(╯°□°）╯︵ ┻━┻"
            elif command == "/unflip":
                message = "┬─┬ノ( º _ ºノ)"
            else:
                print("That slash command is not available in the CLI. Use the website for moderation commands.")
                continue

        if len(message) > 4000:
            print("Messages are limited to 4,000 characters.")
            continue
        try:
            profile = get_profile(api, user_id)
            check_chat_access(profile)
            send_message(api, user_id, profile, room, message)
            poll()
        except ChatError as exc:
            print("Message not sent: " + str(exc))


def main():
    mode = sys.argv[1].lower() if len(sys.argv) > 1 else "chat"
    if mode in ("-h", "--help", "help"):
        print("Usage: 360 login | 360 logout | 360 chat")
        return 0

    api = Supabase()
    if mode == "logout":
        try:
            saved = json.loads(session_path().read_text(encoding="utf-8"))
            if saved.get("refresh_token"):
                session = api.refresh(saved["refresh_token"])
                api.sign_out()
        except (OSError, ValueError, ChatError):
            pass
        clear_session()
        print("360 Chat signed out on this device.")
        return 0

    if mode == "login":
        login(api)
        return 0

    if mode != "chat":
        print("Unknown chat command. Use: 360 login, 360 logout, or 360 chat", file=sys.stderr)
        return 2

    try:
        session = restore_session(api)
        if session is None:
            session = login(api)
        api.token = session["access_token"]
        user_id = session["user"]["id"]
        profile = get_profile(api, user_id)
        verify_age(api, profile, user_id)
        profile = get_profile(api, user_id)
        check_chat_access(profile)
        print("Connected to 360 Chat as @" + (profile.get("username") or session["user"].get("email") or "User") + ".")
        chat(api, session, profile)
    except ChatError as exc:
        print("360 Chat: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
