#!/usr/bin/env python3
# IRC Relay for game servers with a remote console (RCon) and a readable log.
# Works on its own for Quake 3 (ioquake3) and GoldSrc (Counter-Strike, TFC) servers,
# every other game derives a class from IrcRelay and overrides what differs.
import asyncio, datetime, io, os, re, select, socket, time


class IrcRelay:
    # Debug Configuration: 0 = nothing, 1 = errors, 2 = status, 3 = traffic, 4 = everything
    debugMode = 2
    startDelay = 5

    # IRC Configuration
    gameName = "Game"
    ircHost = None
    ircPort = 6667
    ircChannel = None
    ircNick = None
    ircPass = None
    ircAuthType = None
    ircAuthPass = None
    ircIgnore = []
    ircPrefix = ""

    # Log Configuration: a file to follow, or a UDP port the server sends its log to
    logFile = None
    logEncoding = "utf-8"
    logCatchup = False
    logHost = "127.0.0.1"
    logPort = None

    # RCon Configuration
    rconHost = "127.0.0.1"
    rconPort = 27960
    rconPass = None
    rconMagic = b"\xFF\xFF\xFF\xFF"
    rconChallenge = False
    rconEncoding = "utf-8"

    # Game Configuration
    sayCommand = "say "
    sayFormat = "^7{user}: ^2{text}"
    sayLength = None
    umlauts = True
    bots = []
    teamColors = {}
    eventTranslation = {}
    colorTranslation = {
        "^0": "\x03" + "14",
        "^1": "\x03" + "04",
        "^2": "\x03" + "03",
        "^3": "\x03" + "08",
        "^4": "\x03" + "02",
        "^5": "\x03" + "11",
        "^6": "\x03" + "13",
        "^7": "\x03" + "15"
    }
    umlautTranslation = {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
        "ß": "ss"
    }

    # Log parsing: the default is Quake 3, the GoldSrc variants are below
    # named groups: player, text, event, team, id (id "BOT" marks a bot)
    # regexLogPrefix is removed from every line first, e.g. a timestamp
    regexLogPrefix = None
    regexLogSay = re.compile('^say: (?P<player>[^:]+): (?P<text>.*)', re.IGNORECASE)
    regexLogJoinLeave = re.compile('^broadcast: print "(?P<player>[^ ]+\\^7) (?P<event>.*)\\\\n"', re.IGNORECASE)
    regexLogBot = re.compile('^ClientUserinfoChanged: [0-9]+ n\\\\(?P<player>[^\\\\]+)\\\\.+\\\\skill\\\\.+', re.IGNORECASE)
    regexGoldSrcSay = re.compile(': "(?P<player>[^<]+)<[0-9]+><(?P<id>[a-z0-9_:]+)><(?P<team>[a-z]*)>" say "(?P<text>.*)"', re.IGNORECASE)
    regexGoldSrcJoinLeave = re.compile(': "(?P<player>[^<]+)<[0-9]+><(?P<id>[a-z0-9_:]+)><(?P<team>[a-z]*)>" (?P<event>connected|disconnected|was kicked)', re.IGNORECASE)

    regexPrefixTag = re.compile('^\\[([^\\]]+)\\]')
    regexMessageTag = re.compile('^\\[([^\\]]+)\\] ')
    regexNumber = re.compile('[^0-9]+')

    def __init__(self):
        self.running = True
        self.ircPing = 0
        self.ircRetry = 0
        self.ircRunning = True
        self.ircSocket = None
        self.logSocket = None
        self.rconSocket = None
        self.rconWaiting = False
        self.bots = list(self.bots)

    # Main Functions
    def run(self):
        try:
            time.sleep(self.startDelay)
            asyncio.run(self.main())
        except KeyboardInterrupt:
            print("Aborting...")
        finally:
            self.running = False

    async def main(self):
        await asyncio.gather(*self.tasks())

    def tasks(self):
        tasks = [self.irc_task(), self.rcon_task()]
        if self.logFile or self.logPort:
            tasks.append(self.log_task())
        return tasks

    # Task for handling IRC
    async def irc_task(self):
        if self.ircHost == None: return
        if self.ircChannel == None: return
        if self.ircNick == None: return

        self.debug("Initialising IRC", 2)
        await asyncio.sleep(1)
        while self.running:
            try:
                self.debug("Starting IRC", 2)
                self.ircSocket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.ircSocket.connect((self.ircHost, self.ircPort))
                self.ircSocket.setblocking(False)
                self.ircRunning = True
                await asyncio.sleep(0.1)

                # send pass
                if self.ircPass != None:
                    await self.irc_send("PASS " + self.ircPass)

                # send nick and user
                await self.irc_send("NICK " + self.ircNick)
                await self.irc_send("USER ircrelay 0 * :" + self.gameName + " ircRelay")

                # receive until PING and give the server an additional second
                await self.irc_recv("PING")
                await asyncio.sleep(1)

                # send auth
                if self.ircAuthType == "AuthServ":
                    await self.irc_send("PRIVMSG AuthServ :AUTH " + self.ircNick + " " + self.ircAuthPass)
                    await self.irc_recv("")
                if self.ircAuthType == "NickServ":
                    await self.irc_send("PRIVMSG NickServ :IDENTIFY " + self.ircAuthPass)
                    await self.irc_recv("")
                if self.ircAuthType == "Q":
                    await self.irc_send("PRIVMSG Q@CServe.quakenet.org :AUTH " + self.ircNick + " " + self.ircAuthPass)
                    await self.irc_recv("")

                # send join
                await self.irc_send("JOIN #" + self.ircChannel)

                while self.running and self.ircRunning:
                    await self.irc_recv(None)

            except Exception as ex:
                self.debug(ex, 1)
            finally:
                self.debug("Stopping IRC", 2)
                if self.ircSocket != None:
                    self.ircSocket.close()
                    self.ircSocket = None

            waitSeconds = 5
            if self.ircPing > 5:
                self.ircPing = 0
                self.ircRetry = 0
            else:
                self.ircRetry += 1
            for x in range(self.ircRetry):
                waitSeconds = waitSeconds * 2
            await asyncio.sleep(waitSeconds)

    # Receiving IRC data
    async def irc_recv(self, until):
        found = False
        trigger = datetime.datetime.now()

        while found == False:
            ready = select.select([self.ircSocket], [], [], 0.2)
            if ready[0]:
                trigger = datetime.datetime.now()
                data = self.ircSocket.recv(1024)
                # an empty read means the server closed the connection, without this the loop never reconnects
                if not data:
                    self.ircRunning = False
                    raise Exception("IRC connection closed by server")
                content = data.decode("utf-8", "ignore")
                for line in content.split('\n'):
                    line = line.rstrip()
                    if not line:
                        await asyncio.sleep(0.1)
                        continue
                    self.debug("<- " + line, 3)

                    # received chat message
                    if line.find(" PRIVMSG ") > 0:
                        startpos = line.find(":")
                        endpos = line.find("!")
                        username = line[startpos + 1:endpos]

                        startpos = line.find(":", endpos)
                        message = line[startpos + 1:]

                        if username not in self.ircIgnore:
                            text = await self.irc_filter(message)
                            if text != None:
                                await self.irc_message(username, text)
                            else:
                                self.debug("Message from " + username + " got filtered.", 3)
                        else:
                            self.debug("Message from " + username + " got ignored.", 3)

                    # received ping
                    if line.startswith("PING "):
                        self.ircPing += 1
                        await self.irc_send(line.replace("PING", "PONG"))

                    if until == "" or (until != None and line.startswith(until)):
                        found = True
            elif until == None:
                if datetime.datetime.now() - trigger >= datetime.timedelta(seconds=300):
                    self.ircRunning = False
                    raise Exception("Timeout while reading IRC")
                await asyncio.sleep(0.1)
            else:
                await asyncio.sleep(0.1)

    # Sending IRC data
    async def irc_send(self, cmd):
        ircRetries = 5
        if self.ircSocket != None:
            for x in range(ircRetries + 1):
                ready = select.select([], [self.ircSocket], [], 0.2)
                if ready[1]:
                    self.ircSocket.send((cmd + "\n").encode("utf-8"))
                    self.debug("-> " + cmd, 3)
                    break
                elif x >= ircRetries:
                    self.ircRunning = False
                    raise Exception("Timeout while writing IRC")
                else:
                    await asyncio.sleep(0.1)

    # IRC message that passed ignore list and filter, goes into the game
    async def irc_message(self, username, text):
        if self.umlauts:
            text = self.irc_umlauts(text)
        await self.game_say(username, text)

    # IRC event handler, e.g. a player connected or said something in the game
    async def irc_event(self, kind, player, text=None, team=None):
        try:
            player = self.irc_player(player, team)
            if kind == "say":
                await self.irc_send("PRIVMSG #" + self.ircChannel + " :" + self.ircPrefix + player + "\x0f: " + self.irc_colors(text))
            else:
                await self.irc_send("PRIVMSG #" + self.ircChannel + " :" + self.ircPrefix + player + "\x0f " + kind)
        except Exception as ex:
            # a lost IRC connection must not stop the log reader
            self.debug(ex, 1)

    # IRC formatting of a player name, with team color if configured
    def irc_player(self, player, team=None):
        if self.teamColors:
            return self.teamColors.get(team, "\x0f") + self.irc_colors(player)
        return self.irc_colors(player)

    # IRC color translator
    def irc_colors(self, value):
        result = value
        for key, color in self.colorTranslation.items():
            result = result.replace(key, color)
        return result

    # IRC umlaut translator, because many games cannot show them
    def irc_umlauts(self, value):
        result = value
        for key, umlaut in self.umlautTranslation.items():
            result = result.replace(key, umlaut)
        return result

    # IRC filter for messages tagged with a game, e.g. "[Quake3] text" only goes into this game
    async def irc_filter(self, value):
        matchTag = self.regexMessageTag.match(value)
        if not matchTag: return value

        matchPrefix = self.regexPrefixTag.match(self.ircPrefix or "")
        if matchPrefix and matchPrefix.group(1) == matchTag.group(1):
            return value[matchTag.end():]
        return None

    # IRC message splitter, because some games cut a say command after a number of bytes
    def irc_split(self, value, length):
        parts = []
        part = ""
        for word in value.split():
            joined = (part + " " + word) if part else word
            if len(joined.encode("utf-8")) <= length:
                part = joined
                continue
            if len(word.encode("utf-8")) <= length:
                parts.append(part)
                part = word
                continue

            # words longer than one line are cut hard, starting on the current line
            word = joined
            while len(word.encode("utf-8")) > length:
                cut = length
                while len(word[:cut].encode("utf-8")) > length: cut -= 1
                parts.append(word[:cut])
                word = word[cut:]
            part = word
        if part: parts.append(part)
        return parts

    # Sending an IRC message into the game
    async def game_say(self, username, text):
        message = self.sayFormat.format(user=username, text=text)
        parts = self.irc_split(message, self.sayLength) if self.sayLength else [message]
        for part in parts:
            await self.rcon_send(self.sayCommand + part)

    # Task for handling the Log
    async def log_task(self):
        self.debug("Initialising LOG", 2)
        await asyncio.sleep(1)
        while self.running:
            try:
                self.debug("Starting LOG", 2)
                if self.logPort:
                    await self.log_udp()
                else:
                    await self.log_file()
            except Exception as ex:
                self.debug(ex, 1)
            finally:
                self.debug("Stopping LOG", 2)
                if self.logSocket != None:
                    self.logSocket.close()
                    self.logSocket = None
            await asyncio.sleep(5)

    # Following a log file, starts over when the file got rotated
    async def log_file(self):
        self.logSocket = open(self.logFile, "rt", buffering=1024, encoding=self.logEncoding, errors="replace")
        if self.logCatchup:
            # read what is already there to learn bots and players, without sending anything
            for line in self.logSocket:
                await self.log_parse(line.rstrip(), True)
        else:
            self.logSocket.seek(0, io.SEEK_END)

        logSize = 0
        while self.running:
            line = self.logSocket.readline()
            if line:
                await self.log_parse(line.rstrip(), False)
            else:
                logSizeNow = os.path.getsize(self.logFile)
                if logSizeNow >= logSize:
                    logSize = logSizeNow
                else:
                    break
                await asyncio.sleep(0.1)

    # Receiving the log via UDP, e.g. "logaddress_add" on GoldSrc servers
    async def log_udp(self):
        self.logSocket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.logSocket.bind((self.logHost, self.logPort))
        self.logSocket.setblocking(False)
        await asyncio.sleep(0.1)

        while self.running:
            ready = select.select([self.logSocket], [], [], 0.2)
            if ready[0]:
                data, addr = self.logSocket.recvfrom(1024)
                line = data.decode(self.logEncoding, "ignore")
                if line:
                    await self.log_parse(line.rstrip(), False)
                    continue
            await asyncio.sleep(0.1)

    # Parser for a Log line, catchup means the line is old and only used to learn
    async def log_parse(self, line, catchup=False):
        if self.regexLogPrefix:
            line = self.regexLogPrefix.sub("", line, count=1)
        if self.logPort:
            matchSay = self.regexGoldSrcSay.search(line)
            matchJoinLeave = self.regexGoldSrcJoinLeave.search(line)
        else:
            matchSay = self.regexLogSay.search(line)
            matchJoinLeave = self.regexLogJoinLeave.search(line)
        matchBot = self.regexLogBot.search(line)

        if matchBot and matchBot.group("player") not in self.bots:
            self.bots.append(matchBot.group("player"))
        if catchup: return

        if matchSay and not self.is_bot(matchSay):
            await self.irc_event("say", matchSay.group("player"), matchSay.group("text"), self.group(matchSay, "team"))

        if matchJoinLeave and not self.is_bot(matchJoinLeave):
            event = self.log_event(matchJoinLeave.group("event"))
            if event:
                await self.irc_event(event, matchJoinLeave.group("player"), None, self.group(matchJoinLeave, "team"))

    # Translating a join or leave event with eventTranslation (keys in upper case), unknown events are dropped
    def log_event(self, event):
        if not self.eventTranslation: return event
        return self.eventTranslation.get(event.upper())

    def is_bot(self, match):
        if self.group(match, "id") == "BOT": return True
        player = match.group("player")
        return player in self.bots or player.removesuffix("^7") in self.bots

    def group(self, match, name):
        return match.groupdict().get(name)

    # Task for handling RCon
    async def rcon_task(self):
        self.debug("Initialising RCON", 2)
        await asyncio.sleep(1)
        while self.running:
            try:
                self.debug("Starting RCON", 2)
                await self.rcon_open()
                await self.rcon_login()

                while self.running:
                    text = await self.rcon_read()
                    if text:
                        await self.rcon_received(text)
                    else:
                        await asyncio.sleep(0.1)

            except Exception as ex:
                self.debug(ex, 1)
            finally:
                self.debug("Stopping RCON", 2)
                await self.rcon_close()
            await asyncio.sleep(5)

    # Opening the RCon connection, UDP by default
    async def rcon_open(self):
        self.rconSocket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rconSocket.connect((self.rconHost, self.rconPort))
        self.rconSocket.setblocking(False)

    # First command after opening the RCon connection
    async def rcon_login(self):
        await self.rcon_send("serverinfo")
        await asyncio.sleep(0.1)

    # Reading from the RCon connection, None if nothing arrived
    async def rcon_read(self):
        if self.rconWaiting: return None
        ready = select.select([self.rconSocket], [], [], 0.2)
        if ready[0]:
            return self.rconSocket.recv(1024).decode(self.rconEncoding, "ignore")
        return None

    # Handling a response from the RCon connection
    async def rcon_received(self, text):
        self.debug(text.rstrip(), 3)

    async def rcon_close(self):
        if self.rconSocket != None:
            self.rconSocket.close()
            self.rconSocket = None

    # Sending an RCon command, with a challenge first on GoldSrc servers
    async def rcon_send(self, cmd):
        if self.rconSocket == None: return
        for x in range(5):
            challenge = None
            if self.rconChallenge:
                challenge = await self.rcon_challenge()
                if challenge == None: continue

            ready = select.select([], [self.rconSocket], [], 0.2)
            if ready[1]:
                self.debug("RCON Command: " + cmd, 4)
                await self.rcon_write(self.rcon_format(cmd, challenge))
                break
            else:
                await asyncio.sleep(0.1)

    # Asking a GoldSrc server for an RCon challenge
    async def rcon_challenge(self):
        challenge = None
        # rcon_read must not take the answer away meanwhile
        self.rconWaiting = True
        try:
            ready = select.select([], [self.rconSocket], [], 0.2)
            if ready[1]:
                self.rconSocket.send(self.rconMagic + "challenge rcon".encode("utf-8"))
            await asyncio.sleep(0.1)

            ready = select.select([self.rconSocket], [], [], 0.2)
            if ready[0]:
                line = self.rconSocket.recv(256).decode("utf-8", "ignore")
                challenge = self.regexNumber.sub("", line.strip().split(" ")[-1].strip()) or None
        finally:
            self.rconWaiting = False
        return challenge

    # Building an RCon packet
    def rcon_format(self, cmd, challenge=None):
        if challenge != None:
            text = "rcon " + str(challenge) + " \"" + self.rconPass + "\" " + cmd
        else:
            text = "rcon " + self.rconPass + " " + cmd
        return self.rconMagic + text.encode(self.rconEncoding, "replace")

    async def rcon_write(self, data):
        self.rconSocket.send(data)

    def debug(self, text, mode):
        if mode > self.debugMode: return
        print(text, flush=True)


if __name__ == "__main__":
    IrcRelay().run()
