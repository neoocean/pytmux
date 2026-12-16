"""Version 1 control frames alongside the legacy IME source-ID stream."""

MAX_FRAME = 1024
MAX_QUEUE = 8192
HELLO = b"ime-control 1"
RESULTS = ("ok", "busy", "unavailable")


class Frames:
    def __init__(self):
        self.incoming = b""
        self.outgoing = b""

    def recv(self, sock):
        try:
            data = sock.recv(4096)
        except BlockingIOError:
            return []
        if not data:
            raise EOFError
        *lines, self.incoming = (self.incoming + data).split(b"\n")
        if len(self.incoming) > MAX_FRAME or any(len(line) > MAX_FRAME for line in lines):
            raise ValueError("oversized IME frame")
        return [line.rstrip(b"\r") for line in lines]

    def queue(self, frame):
        if len(frame) > MAX_FRAME or len(self.outgoing) + len(frame) + 1 > MAX_QUEUE:
            raise ValueError("oversized IME queue")
        self.outgoing += frame + b"\n"

    def flush(self, sock):
        if self.outgoing:
            try:
                sent = sock.send(self.outgoing)
            except BlockingIOError:
                return
            if not sent:
                raise ConnectionError("IME socket stopped accepting writes")
            self.outgoing = self.outgoing[sent:]


class AgentPeer(Frames):
    def __init__(self):
        super().__init__()
        self.negotiated = False
        self.last_id = 0

    def receive(self, line, select_mode):
        if line == HELLO:
            self.negotiated = True
            self.queue(HELLO)
            return
        parts = line.split()
        if not self.negotiated or len(parts) != 3 or parts[0] != b"select":
            return
        _, request_id, mode = parts
        if mode not in (b"ko", b"en") or not request_id.isdigit() or len(request_id) > 20:
            return
        number = int(request_id)
        if not self.last_id < number < 2**64:
            return
        self.last_id = number
        try:
            result = select_mode(mode.decode("ascii"))
        except Exception:
            result = "unavailable"
        if result not in RESULTS:
            result = "unavailable"
        self.queue(b"result %d %s" % (number, result.encode("ascii")))


class ClientPeer(Frames):
    def __init__(self):
        super().__init__()
        self.hello_until = None
        self.negotiated = False
        self.next_id = 0
        self.waiting = None
        self.result = None

    def negotiate(self, now):
        if self.hello_until is None:
            self.hello_until = now + 0.5
            self.queue(HELLO)

    def read(self, sock, now):
        sid = None
        for line in self.recv(sock):
            if line == HELLO:
                if self.hello_until is not None and now < self.hello_until:
                    self.negotiated = True
            elif line.startswith(b"result "):
                parts = line.split()
                if (self.waiting is not None and len(parts) == 3
                        and parts[1] == str(self.waiting).encode("ascii")
                        and parts[2] in (b"ok", b"busy", b"unavailable")):
                    self.result = parts[2].decode("ascii")
                    self.waiting = None
            elif line and not line.startswith(b"ime-control "):
                sid = line.decode("utf-8", "replace")
        return sid

    def request(self, mode):
        self.next_id += 1
        self.waiting = self.next_id
        self.result = None
        self.queue(b"select %d %s" % (self.next_id, mode.encode("ascii")))
