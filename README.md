# RCon IRC Relay

[![Build Script](https://github.com/d03n3rfr1tz3/rcon-ircRelay/actions/workflows/build.yml/badge.svg)](https://github.com/d03n3rfr1tz3/rcon-ircRelay/actions/workflows/build.yml)
![Minimum Python Version](https://img.shields.io/badge/Python-3.9+-blue.svg)
[![License](https://img.shields.io/github/license/d03n3rfr1tz3/rcon-ircRelay.svg)](LICENSE)

This is a clone of the IRC Relay plugin for BZFlag I (partially) made, for game servers that have a remote console (RCon)
and a log. It sends chat, joins and leaves from the game into an IRC channel and messages from the IRC channel into the game.

It is a single Python file without dependencies. It runs on its own for **Quake 3 (ioquake3)** and **GoldSrc** servers
(Counter-Strike 1.6, Team Fortress Classic). Any other game derives a class from `IrcRelay` and overrides what differs.

## Requirements

Python 3.9 or newer on the machine of the game server. The relay reads the log and talks to the RCon on the same machine.

## Usage

### On its own

Fill out the configuration at the start of the `IrcRelay` class in `ircRelay.py` and start it next to your game server:

```
python3 ircRelay.py
```

For **Quake 3** set at least the IRC values, `logFile` (e.g. `~/.q3a/baseq3/qconsole.log`, needs `logfile 2` on the server)
and `rconPass`.

For **GoldSrc** servers also change these values and add `logaddress_add 127.0.0.1 27016` and `log on` to your server config:

```python
logPort = 27016
rconPort = 27015
rconChallenge = True
sayFormat = "{user}: {text}"
sayLength = 63
umlauts = False
colorTranslation = {}
teamColors = {"CT": "\x0302", "TERRORIST": "\x0305"}
```

### As a base for your own game

Put `ircRelay.py` on the `PYTHONPATH` and derive a class. Set your configuration and override the methods that differ.
Everything else, like the IRC connection, reconnecting, the tag filter and the ignore list, comes from the base class.

```python
#!/usr/bin/env python3
import re
from ircRelay import IrcRelay

class WopRelay(IrcRelay):
    gameName = "WoP"
    ircHost = "irc.example.net"
    ircChannel = "mychannel"
    ircNick = "MyGame-WoP"
    ircPrefix = "[WoP]-"
    logFile = "/home/wop/.padman/wop/qconsole.log"
    logCatchup = True
    rconPort = 27980
    rconPass = "secret"
    sayCommand = "ssay "
    bots = ["server"]
    regexLogSay = re.compile('^(?P<player>[^\x19]+)\\^7\x19: (?P<text>.*)')

if __name__ == "__main__":
    WopRelay().run()
```

The methods you will most likely override:

| Method | Default |
| ------ | ------- |
| `game_say(username, text)` | Sends an IRC message into the game: `sayCommand` + `sayFormat`, split after `sayLength` bytes. |
| `irc_message(username, text)` | Called for every IRC message that passed ignore list and tag filter. Translates umlauts and calls `game_say`. |
| `irc_event(kind, player, text, team)` | Sends a game event into the IRC channel, e.g. `connected` or `say`. |
| `log_parse(line, catchup)` | Parses one log line with the `regexLog` values and calls `irc_event`. `catchup` lines are old and only used to learn bots. |
| `log_event(event)` | Translates the event of a join or leave with `eventTranslation`. |
| `log_task()` | Follows `logFile` (also after a rotation) or receives the log on UDP `logPort`. |
| `rcon_open()`, `rcon_login()`, `rcon_read()`, `rcon_received(text)`, `rcon_write(data)`, `rcon_close()` | Quake 3 style RCon via UDP. Override them for TCP or other protocols. |
| `rcon_format(cmd, challenge)` | Builds the RCon packet. |
| `tasks()` | The tasks that run: IRC, RCon and the log. Append your own. |

### Configuration

The value for `debugMode` can be between 0 and 4, depending on how much information you want.

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `gameName` | string | `Game` | Name of the game, shown as real name in IRC. |
| `ircHost` | string |  | Required. The address of your IRC server. |
| `ircPort` | int | `6667` | The port of your IRC server. |
| `ircChannel` | string |  | Required. The channel your IRC Relay should join, without `#`. |
| `ircNick` | string |  | Required. The nickname your IRC Relay should use. |
| `ircPass` | string |  | Optional. The password for the IRC server. |
| `ircAuthType` | string |  | Optional. The authentication type of the IRC server. Choose one: `AuthServ`, `NickServ` or `Q`. |
| `ircAuthPass` | string |  | Optional. The authentication password for the IRC server. |
| `ircIgnore` | list |  | Optional. IRC users whose messages are not passed into the game. |
| `ircPrefix` | string |  | Optional. Prefix for all messages sent into the IRC channel, e.g. `[Quake3]-`. |
| `logFile` | string |  | The log file to follow. |
| `logEncoding` | string | `utf-8` | Encoding of the log. |
| `logCatchup` | bool | `False` | Read the existing log at the start to learn bots, without sending anything. |
| `logPort` | int |  | Receive the log via UDP on this port instead of reading a file (GoldSrc). |
| `rconHost` | string | `127.0.0.1` | The address of the RCon. |
| `rconPort` | int | `27960` | The port of the RCon. |
| `rconPass` | string |  | Required. The RCon password. |
| `rconChallenge` | bool | `False` | Ask for a challenge before every command (GoldSrc). |
| `rconEncoding` | string | `utf-8` | Encoding of the RCon. |
| `sayCommand` | string | `say ` | Command for a message into the game. |
| `sayFormat` | string | `^7{user}: ^2{text}` | Format of a message into the game. |
| `sayLength` | int |  | Optional. Split messages into the game after this many bytes. |
| `umlauts` | bool | `True` | Replace umlauts, because many games cannot show them. |
| `bots` | list |  | Players that are known bots from the start. Their chat, joins and leaves are not sent. |
| `colorTranslation` | dict | Quake `^0` to `^7` | Game color codes and their IRC color. |
| `teamColors` | dict |  | Optional. Team names from the log and their IRC color. |
| `eventTranslation` | dict |  | Optional. Events of joins and leaves from the log (in upper case) and the text sent instead. If set, other events are not sent. |
| `regexLogPrefix` | regex |  | Optional. Removed from the start of every log line first, e.g. a timestamp. |
| `regexLogSay` | regex | Quake 3 `say:` | Chat in the log, with the groups `player` and `text` (and optional `team`). |
| `regexLogJoinLeave` | regex | Quake 3 `broadcast:` | Joins and leaves in the log, with the groups `player` and `event` (and optional `team`). |
| `regexLogBot` | regex | Quake 3 `skill` | Log line that marks a player as bot, with the group `player`. |

### Messages for a specific game

If you run several game servers with an IRC Relay in the same channel, an IRC message can be sent to only one of them
by starting it with the tag of that game in brackets, followed by a space, e.g. `[Quake3] Hello`.
The tag is taken from the brackets at the start of `ircPrefix`. A message with the own tag is passed into the game
without the tag, a message with any other tag is not passed at all. Messages without a tag are passed as usual.

## Tests

`python tests/test_relay.py` tests the base class with a fake IRC server, a fake RCon and a fake log.
`python tests/test_relay.py path/to/implementation.py` tests your own implementation, if `tests/test_relay.py`
has test cases for its `gameName`. The test of an implementation with ZeroMQ (Quake Live) needs `pyzmq`.

## License

[LICENSE](LICENSE)
