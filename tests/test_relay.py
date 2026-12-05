#!/usr/bin/env python3
# Tests the relay against a fake IRC server, a fake RCon server and a fake log.
# Without arguments the base class is tested in its Quake 3 and GoldSrc setup.
# With arguments every given file is loaded as an implementation and tested with the cases of its gameName.
#   python tests/test_relay.py [path/to/implementation.py ...]
import asyncio, importlib.util, os, socket, struct, sys, tempfile, threading, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from ircRelay import IrcRelay

CHANNEL = "test"

# Cases per gameName: log lines, IRC messages sent into the game and what the IRC channel or the RCon should get.
# "log" entries are (line, expected PRIVMSG text after the channel prefix or None if nothing may be sent).
# "say" entries are (IRC message, expected RCon command or None).
# "catchup" lines are in the log file before the relay starts, nothing of them may be sent.
# "rcon" is the kind of fake RCon: "udp" (default), "zmq" (Quake Live), "lines" (Soldat, also sends the log lines)
# or "bf1942". "logDir" means the log is a new XML file for every round in a directory (BF1942).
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
    "CStrike": {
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
    "TFC": {
        "log": [
            ('L 12/04/2026 - 20:00:00: "Dirk<2><STEAM_0:1:23><Red>" say "hello"', "\x0304Dirk\x0f: hello"),
            ('L 12/04/2026 - 20:00:01: "Dirk<2><STEAM_0:1:23><Blue>" was kicked by "Console"', "\x0302Dirk\x0f was kicked"),
            ('L 12/04/2026 - 20:00:02: "Bot<3><BOT><>" connected, address "loopback"', None),
        ],
        "say": [
            ("[TFC] hello", "say bob: hello"),
        ],
    },
    "JKA": {
        "log": [
            ("2026-12-05 20:00:00 say: ^1Dirk^7: hällo", "\x0304Dirk\x0315\x0f: hällo"),
            ('2026-12-05 20:00:01 broadcast: print "^1Dirk^7 @@@PLCONNECT\\n"', "\x0304Dirk\x0f connected"),
            ('2026-12-05 20:00:02 ClientConnect: 3 [Bot] (Kyle) "Kyle^7"', None),
            ('2026-12-05 20:00:03 broadcast: print "Kyle^7 @@@PLCONNECT\\n"', None),
            ("2026-12-05 20:00:04 say: Kyle^7: I am a bot", None),
            ('2026-12-05 20:00:05 broadcast: print "^1Dirk^7 @@@PLENTER\\n"', None),
            ('2026-12-05 20:00:06 broadcast: print "^1Dirk^7 timed out\\n"', "\x0304Dirk\x0f disconnected"),
        ],
        "say": [
            ("Hällo", "say ^7bob: ^2Hällo"),
        ],
    },
    "WoP": {
        "catchup": [
            "ClientUserinfoChanged: 2 n\\Padbot\\t\\0\\model\\padman\\skill\\    3.00\\tt\\0",
            "^1Old^7\x19: said before the start",
        ],
        "log": [
            ("^1Dirk^7\x19: hello ^3you", "\x0304Dirk\x0f: hello \x0308you"),
            ("\x19(^1Dirk^7\x19): team chat", None),
            ("server^7\x19: from the console", None),
            ('broadcast: print "Padbot^7 entered the game\\n"', None),
            ('broadcast: print "^1Dirk^7 connected\\n"', "\x0304Dirk\x0315\x0f connected"),
            ('broadcast: print "Red hit the pointlimit.\\n"', None),
        ],
        "say": [
            ("Hällo", "ssay ^7bob: ^2Haello"),
        ],
    },
    "CoD4": {
        "log": [
            ("  0:05 J;123456789;3;Dirk", "Dirk\x0f connected"),
            ("  0:06 J;123456789;3;Dirk", None),
            ("  0:07 J;0;4;Bot1", None),
            ("  0:08 say;123456789;3;^1Dirk;\x15hello ^3you", "\x0304Dirk\x0f: hello \x0308you"),
            ("  0:09 sayteam;123456789;3;Dirk;a^:b ^8c", "Dirk\x0f: ab \x0307c"),
            ("  0:10 say;0;4;Bot1;I am a bot", None),
            ("  0:11 Q;123456789;3;Dirk", "Dirk\x0f disconnected"),
        ],
        "say": [
            ("Hällo", "say ^7bob: ^2Hällo"),
        ],
    },
    "Warfork": {
        "catchup": [
            "^1Old^7 connected from 1.2.3.4:27950",
            "^1Old^2: said before the start",
        ],
        "log": [
            ("^1Dirk^7 connected from 1.2.3.4:27950", "\x0304Dirk\x0f connected"),
            ("^1Dirk^2: hello ^3you", "\x0304Dirk\x0f: hello \x0308you"),
            ("^1Old^2: still here", "\x0304Old\x0f: still here"),
            ("Bot^2: I am a bot", None),
            ("^2console: bob: from IRC", None),
            ("^1Dirk^2: (v) voice", None),
            ("Rcon from 127.0.0.1:1234:", None),
            ("^1Dirk^2: the password line", None),
            ("^1Dirk^7 is now known as ^2Neo^7", None),
            ("^2Neo^7 disconnected", "\x0303Neo\x0f disconnected"),
        ],
        "say": [
            ('Hällo "you";x', 'set wfrelay "say ^7bob: ^2Hällo \'you\',x;"'),
        ],
    },
    "QuakeLive": {
        "rcon": "zmq",
        "log": [
            ('broadcast: print "^1Dirk^7 connected\\n"', None),
            ("^1Dirk connected with Steam ID 76561198000000000", "\x0304Dirk\x0315\x0f connected"),
            ("^1Dirk^7\x19: hello ^3you", "\x0304Dirk\x0f: hello \x0308you"),
            ('broadcast: print "Anarki^7 connected\\n"', None),
            ("Anarki^7\x19: I am a bot", None),
            ('broadcast: print "^1Dirk^7 disconnected\\n"', "\x0304Dirk\x0315\x0f disconnected"),
        ],
        "say": [
            ("Hällo", "say ^7bob: ^2Hällo"),
        ],
    },
    "Soldat": {
        "rcon": "lines",
        "log": [
            ("[Dirk] hello", "Dirk\x0f: hello"),
            ("[*] from the server", None),
            ("Dirk joining game (1.2.3.4:23073)", "Dirk\x0f joining game from 1.2.3.4"),
            ("Dirk has joined the game", "Dirk\x0f has joined the game"),
            ("Dirk has been kicked", "Dirk\x0f has been kicked"),
        ],
        "say": [
            ("Hällo", "/say bob: Hällo"),
        ],
    },
    "BF1942": {
        "rcon": "bf1942",
        "logDir": True,
        "catchup": [
            '<bf:event name="createPlayer" timestamp="1.0"><bf:param type="int" name="player_id">5</bf:param><bf:param type="string" name="name">Old</bf:param><bf:param type="bool" name="is_ai">0</bf:param></bf:event>',
            '<bf:event name="chat" timestamp="1.0"><bf:param type="int" name="player_id">5</bf:param><bf:param type="string" name="text">said before the start</bf:param></bf:event>',
        ],
        "log": [
            ('<bf:event name="createPlayer" timestamp="1.0"><bf:param type="int" name="player_id">1</bf:param><bf:param type="string" name="name">Dirk</bf:param><bf:param type="bool" name="is_ai">0</bf:param></bf:event>', "Dirk\x0f connected"),
            ('<bf:event name="createPlayer" timestamp="1.0"><bf:param type="int" name="player_id">2</bf:param><bf:param type="string" name="name">Bot</bf:param><bf:param type="bool" name="is_ai">1</bf:param></bf:event>', None),
            ('<bf:event name="chat" timestamp="1.0"><bf:param type="int" name="player_id">1</bf:param><bf:param type="string" name="text">tr<bf:nonprint>246</bf:nonprint>t &amp; you</bf:param></bf:event>', "Dirk\x0f: tröt & you"),
            ('<bf:event name="chat" timestamp="1.0"><bf:param type="int" name="player_id">2</bf:param><bf:param type="string" name="text">I am a bot</bf:param></bf:event>', None),
            ('<bf:event name="chat" timestamp="1.0"><bf:param type="int" name="player_id">5</bf:param><bf:param type="string" name="text">still here</bf:param></bf:event>', "Old\x0f: still here"),
            ('<bf:event name="disconnectPlayer" timestamp="1.0"><bf:param type="int" name="player_id">1</bf:param></bf:event>', "Dirk\x0f disconnected"),
        ],
        "say": [
            ('Hällo "you"', 'game.sayAll "bob: Hällo \'you\'"'),
            ("[BF1942] " + "word " * 20, 'game.sayAll "bob: word word word word word word word word"'),
        ],
    },
}


class GoldSrcRelay(IrcRelay):
    gameName = "CStrike"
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
    def __init__(self, encoding="utf-8"):
        self.encoding = encoding
        self.host = "127.0.0.1"
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.commands = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            data, addr = self.socket.recvfrom(4096)
            text = data[4:].decode(self.encoding, "replace")
            if text.startswith("challenge rcon"):
                self.socket.sendto(b"\xFF\xFF\xFF\xFFchallenge rcon 12345\n", addr)
            elif text.startswith("rcon 12345 \"secret\" "):
                self.commands.append(text[len("rcon 12345 \"secret\" "):])
            elif text.startswith("rcon secret "):
                self.commands.append(text[len("rcon secret "):])


class FakeZmqRcon:
    def __init__(self, encoding="utf-8"):
        import zmq
        from zmq.auth.thread import ThreadAuthenticator
        # without an authenticator the PLAIN handshake fails, with it a wrong password fails too
        self.auth = ThreadAuthenticator(zmq.Context.instance())
        self.auth.start()
        self.auth.configure_plain(domain="*", passwords={"rcon": "secret"})
        self.socket = zmq.Context.instance().socket(zmq.ROUTER)
        self.socket.plain_server = True
        self.port = self.socket.bind_to_random_port("tcp://127.0.0.1")
        self.host = "tcp://127.0.0.1:" + str(self.port)
        self.encoding = encoding
        self.commands = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            identity, data = self.socket.recv_multipart()
            self.commands.append(data.decode(self.encoding, "replace"))


class FakeTcpRcon:
    def __init__(self, encoding="utf-8"):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.host = "127.0.0.1"
        self.port = self.server.getsockname()[1]
        self.encoding = encoding
        self.commands = []
        self.loginFailed = False
        self.conn = None
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            conn, addr = self.server.accept()
            try:
                self.session(conn)
            except (OSError, EOFError):
                pass

    def receive(self, conn, size):
        data = b""
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk: raise EOFError()
            data += chunk
        return data


class FakeLineRcon(FakeTcpRcon):
    # Soldat: the first line is the password, the server sends its console lines
    def session(self, conn):
        buffer = b""
        first = True
        while True:
            data = conn.recv(4096)
            if not data: return
            buffer += data
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line = line.decode(self.encoding).rstrip()
                if first:
                    first = False
                    if line != "secret": self.loginFailed = True
                    self.conn = conn
                    continue
                self.commands.append(line)

    def push(self, line):
        self.conn.send((line + "\r\n").encode(self.encoding))


class FakeBfRcon(FakeTcpRcon):
    # BF1942: random key, user and password xor-ed with it, then packets of length prefixed strings
    def session(self, conn):
        key = os.urandom(10)
        conn.send(key)
        values = []
        for x in range(2):
            size = struct.unpack("<I", self.receive(conn, 4))[0]
            data = self.receive(conn, size)[:-1]
            values.append(bytes(b ^ key[i % len(key)] for i, b in enumerate(data)).decode("latin-1"))
        if values[1] != "secret":
            self.loginFailed = True
            conn.send(b"\x00")
            return
        conn.send(b"\x01" + struct.pack("<I", 1) + struct.pack("<I", 8) + b"welcome\0")
        while True:
            count = struct.unpack("<I", self.receive(conn, 4))[0]
            strings = []
            for x in range(count):
                size = struct.unpack("<I", self.receive(conn, 4))[0]
                strings.append(self.receive(conn, size)[:-1].decode(self.encoding))
            if strings[0] == "ConsoleMessage 0":
                self.commands.append(strings[1])


FAKES = {"udp": FakeRcon, "zmq": FakeZmqRcon, "lines": FakeLineRcon, "bf1942": FakeBfRcon}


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
    rcon = FAKES[cases.get("rcon", "udp")](relayClass.rconEncoding)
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
        rconHost = rcon.host
        rconPort = rcon.port
        rconPass = "secret"

    logPath = None
    if relayClass.logPort:
        TestRelay.logPort = free_udp_port()
        TestRelay.logHost = "127.0.0.1"
    elif cases.get("logDir"):
        TestRelay.logDir = logDir
        logPath = os.path.join(logDir, "ev_1.xml")
        with open(logPath, "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n<bf:log version="1.1">\n<bf:round timestamp="0">\n')
            for line in cases.get("catchup", []):
                f.write(line + "\n")
    elif relayClass.logFile:
        TestRelay.logFile = os.path.join(logDir, "game.log")
        with open(TestRelay.logFile, "w", encoding=relayClass.logEncoding) as f:
            for line in cases.get("catchup", []):
                f.write(line + "\n")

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
    if getattr(rcon, "loginFailed", False): fail("RCon login without the password")
    wait_for(lambda: relay.rconSocket != None and (relay.logSocket != None or not (relay.logFile or relay.logPort)))
    time.sleep(0.5)

    # IRC into the game
    sayCases = cases["say"] + [("[Other] not here", None)]
    for message, expected in sayCases:
        before = len(rcon.commands)
        irc.send(":bob!u@host PRIVMSG #" + CHANNEL + " :" + message)
        if expected == None:
            time.sleep(1)
            sent = [c for c in rcon.commands[before:] if "bob" in c]
            if sent: fail("message " + repr(message) + " should be filtered, got " + repr(sent))
        elif not wait_for(lambda: expected in rcon.commands[before:]):
            fail("message " + repr(message) + " expected " + repr(expected) + ", got " + repr(rcon.commands[before:]))
        time.sleep(1)  # let split messages arrive completely before the next case
    before = len(rcon.commands)
    irc.send(":ignored!u@host PRIVMSG #" + CHANNEL + " :hello")
    time.sleep(1)
    if [c for c in rcon.commands[before:] if "ignored" in c]: fail("ignored user got through")

    # game log into IRC, nothing may have been sent before
    sent = [l for l in irc.lines if l.startswith("PRIVMSG #")]
    if sent: fail("sent before any log line: " + repr(sent))
    prefix = "PRIVMSG #" + CHANNEL + " :" + relayClass.ircPrefix
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for line, expected in cases["log"]:
        before = len(irc.lines)
        if relay.logPort:
            sender.sendto(b"\xFF\xFF\xFF\xFFlog " + line.encode(relay.logEncoding) + b"\n", ("127.0.0.1", relay.logPort))
        elif logPath:
            with open(logPath, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        elif not relay.logFile:
            rcon.push(line)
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
