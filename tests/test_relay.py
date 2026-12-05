#!/usr/bin/env python3
# Tests the relay against a fake IRC server, a fake RCon server and a fake log.
# Without arguments the base class is tested in its Quake 3 and GoldSrc setup.
# With arguments every given file is loaded as an implementation and tested with the cases of its gameName.
#   python tests/test_relay.py [path/to/implementation.py ...]
import asyncio, importlib.util, os, socket, sys, tempfile, threading, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from ircRelay import IrcRelay

CHANNEL = "test"

# Cases per gameName: log lines, IRC messages sent into the game and what the IRC channel or the RCon should get.
# "log" entries are (line, expected PRIVMSG text after the channel prefix or None if nothing may be sent).
# "say" entries are (IRC message, expected RCon command or None).
CASES = {
    "Quake3": {
        "log": [
            ("say: ^1Dirk^7: hello ^3you", "\x0304Dirk\x0315\x0f: hello \x0308you"),
            ('broadcast: print "^1Dirk^7 connected\\n"', "\x0304Dirk\x0315\x0f connected"),
            ("ClientUserinfoChanged: 3 n\\Sarge\\t\\0\\model\\sarge\\skill\\    2.00\\tt\\0", None),
            ('broadcast: print "Sarge^7 entered the game\\n"', None),
            ("say: Sarge^7: I am a bot", None),
            ('broadcast: print "^1Dirk^7 disconnected\\n"', "\x0304Dirk\x0315\x0f disconnected"),
        ],
        "say": [
            ("Hällo Welt", "say ^7bob: ^2Haello Welt"),
            ("[Quake3] only here", "say ^7bob: ^2only here"),
        ],
    },
    "CounterStrike": {
        "log": [
            ('L 12/04/2026 - 20:00:00: "Dirk<2><STEAM_0:1:23><CT>" say "hello ^3you"', "\x0302Dirk\x0f: hello ^3you"),
            ('L 12/04/2026 - 20:00:01: "Dirk<2><STEAM_0:1:23><>" connected, address "1.2.3.4:27005"', "\x0fDirk\x0f connected"),
            ('L 12/04/2026 - 20:00:02: "Bot<3><BOT><TERRORIST>" say "I am a bot"', None),
            ('L 12/04/2026 - 20:00:03: "Dirk<2><STEAM_0:1:23><TERRORIST>" disconnected', "\x0305Dirk\x0f disconnected"),
        ],
        "say": [
            ("Hällo Welt", "say bob: Hällo Welt"),
            ("[CounterStrike] " + "x" * 70, "say bob: " + "x" * 58),
            ("[CounterStrike] " + "y" * 70, "say " + "y" * 12),
        ],
    },
}


class GoldSrcRelay(IrcRelay):
    gameName = "CounterStrike"
    ircPrefix = "[CounterStrike]-"
    logPort = 27016
    rconPort = 27015
    rconChallenge = True
    sayFormat = "{user}: {text}"
    sayLength = 63
    umlauts = False
    colorTranslation = {}
    teamColors = {"CT": "\x03" + "02", "TERRORIST": "\x03" + "05"}


class Quake3Relay(IrcRelay):
    gameName = "Quake3"
    ircPrefix = "[Quake3]-"
    logFile = "qconsole.log"


class FakeIrc:
    def __init__(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.lines = []
        self.conn = None
        self.connections = 0
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            conn, addr = self.server.accept()
            self.conn = conn
            self.connections += 1
            buffer = b""
            try:
                while True:
                    data = conn.recv(4096)
                    if not data: break
                    buffer += data
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        line = line.decode("utf-8").rstrip()
                        self.lines.append(line)
                        if line.startswith("USER "):
                            self.send("PING :fake")
            except OSError:
                pass

    def send(self, line):
        self.conn.send((line + "\r\n").encode("utf-8"))

    def drop(self):
        # shutdown sends the FIN right away, a plain close does not on Linux while recv still waits in the other thread
        self.conn.shutdown(socket.SHUT_RDWR)
        self.conn.close()


class FakeRcon:
    def __init__(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.commands = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            data, addr = self.socket.recvfrom(4096)
            text = data[4:].decode("utf-8", "replace")
            if text.startswith("challenge rcon"):
                self.socket.sendto(b"\xFF\xFF\xFF\xFFchallenge rcon 12345\n", addr)
            elif text.startswith("rcon 12345 \"secret\" "):
                self.commands.append(text[len("rcon 12345 \"secret\" "):])
            elif text.startswith("rcon secret "):
                self.commands.append(text[len("rcon secret "):])


def wait_for(condition, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if condition(): return True
        time.sleep(0.05)
    return condition()


def free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def check(relayClass, failures):
    name = relayClass.__name__ + " (" + relayClass.gameName + ")"
    cases = CASES.get(relayClass.gameName)
    if cases == None:
        failures.append(name + ": no test cases for gameName " + relayClass.gameName)
        return

    irc = FakeIrc()
    rcon = FakeRcon()
    logDir = tempfile.mkdtemp()

    class TestRelay(relayClass):
        debugMode = int(os.environ.get("RELAY_DEBUG", "0"))
        ircHost = "127.0.0.1"
        ircPort = irc.port
        ircChannel = CHANNEL
        ircNick = "relay"
        ircPass = None
        ircAuthType = None
        ircAuthPass = None
        ircIgnore = ["ignored"]
        rconHost = "127.0.0.1"
        rconPort = rcon.port
        rconPass = "secret"

    if relayClass.logPort:
        TestRelay.logPort = free_udp_port()
        TestRelay.logHost = "127.0.0.1"
    elif relayClass.logFile:
        TestRelay.logFile = os.path.join(logDir, "game.log")
        open(TestRelay.logFile, "w").close()

    relay = TestRelay()
    threading.Thread(target=lambda: asyncio.run(relay.main()), daemon=True).start()

    def fail(text):
        failures.append(name + ": " + text)

    # connecting
    if not wait_for(lambda: "JOIN #" + CHANNEL in irc.lines):
        fail("no JOIN, got " + repr(irc.lines))
        relay.running = False
        return
    if "NICK relay" not in irc.lines: fail("no NICK")
    if not any(l.startswith("USER ircrelay 0 * :" + relayClass.gameName) for l in irc.lines): fail("no USER")
    if "PONG :fake" not in irc.lines: fail("no PONG")
    wait_for(lambda: relay.rconSocket != None and (relay.logSocket != None or not (relay.logFile or relay.logPort)))
    time.sleep(0.5)

    # IRC into the game
    sayCases = cases["say"] + [("[Other] not here", None)]
    for message, expected in sayCases:
        before = len(rcon.commands)
        irc.send(":bob!u@host PRIVMSG #" + CHANNEL + " :" + message)
        if expected == None:
            time.sleep(1)
            if len(rcon.commands) != before: fail("message " + repr(message) + " should be filtered, got " + repr(rcon.commands[before:]))
        elif not wait_for(lambda: expected in rcon.commands[before:]):
            fail("message " + repr(message) + " expected " + repr(expected) + ", got " + repr(rcon.commands[before:]))
        time.sleep(1)  # let split messages arrive completely before the next case
    before = len(rcon.commands)
    irc.send(":ignored!u@host PRIVMSG #" + CHANNEL + " :hello")
    time.sleep(1)
    if len(rcon.commands) != before: fail("ignored user got through")

    # game log into IRC
    prefix = "PRIVMSG #" + CHANNEL + " :" + relayClass.ircPrefix
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for line, expected in cases["log"]:
        before = len(irc.lines)
        if relay.logPort:
            sender.sendto(b"\xFF\xFF\xFF\xFFlog " + line.encode(relay.logEncoding) + b"\n", ("127.0.0.1", relay.logPort))
        else:
            with open(relay.logFile, "a", encoding=relay.logEncoding) as f:
                f.write(line + "\n")
        if expected == None:
            time.sleep(1)
            sent = [l for l in irc.lines[before:] if l.startswith("PRIVMSG")]
            if sent: fail("log line " + repr(line) + " should send nothing, got " + repr(sent))
        elif not wait_for(lambda: prefix + expected in irc.lines[before:]):
            fail("log line " + repr(line) + " expected " + repr(prefix + expected) + ", got " + repr(irc.lines[before:]))

    # reconnect after the server closed the connection (e.g. znc restart), ircPing > 5 keeps the wait at 5 seconds
    relay.ircPing = 6
    irc.lines.clear()
    irc.drop()
    if not wait_for(lambda: "JOIN #" + CHANNEL in irc.lines, 15):
        fail("no reconnect after the connection was closed")

    relay.running = False


def load(path):
    spec = importlib.util.spec_from_file_location(os.path.splitext(os.path.basename(path))[0], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    classes = [c for c in vars(module).values() if isinstance(c, type) and issubclass(c, IrcRelay) and c is not IrcRelay]
    return classes


def main():
    failures = []
    if len(sys.argv) > 1:
        relays = []
        for path in sys.argv[1:]:
            classes = load(path)
            if not classes: failures.append(path + ": no IrcRelay class found")
            relays += classes
    else:
        relays = [Quake3Relay, GoldSrcRelay]

    for relayClass in relays:
        print("Testing " + relayClass.__name__ + " (" + relayClass.gameName + ")", flush=True)
        count = len(failures)
        check(relayClass, failures)
        print("  " + ("OK" if len(failures) == count else "FAILED"), flush=True)

    for failure in failures:
        print(failure)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
