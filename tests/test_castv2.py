"""CASTV2 (providers/castv2.py) against a stand-in device over real TLS on
this computer (tests/fake_chromecast.py): the wire, the channels, what goes
wrong on the way, and the search by mDNS."""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
import uuid

import pytest

from dopeiptv.providers import castv2, mdns
from tests import fake_chromecast as fc

LOOP = "127.0.0.1"


def until(what, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return bool(what())


class Heard:
    def __init__(self):
        self.conn, self.media, self.refused = [], [], []

    def new_connection_status(self, status):
        self.conn.append(status.status)

    def new_media_status(self, status):
        self.media.append((status.player_state, status.idle_reason))

    def load_media_failed(self, item, code):
        self.refused.append(code)


@pytest.fixture
def tv():
    d = fc.Chromecast()
    yield d
    d.close()


@pytest.fixture
def cc(tv, monkeypatch):
    monkeypatch.setattr(castv2, "RETRY_S", 0.1)
    d = castv2.Device("TV", LOOP, tv.port)
    d.heard = Heard()
    d.register_connection_listener(d.heard)
    d.media_controller.register_status_listener(d.heard)
    yield d
    d.disconnect()


def play(cc, url="http://10.0.0.2/a.mp4", **k):
    cc.wait(5)
    cc.media_controller.play_media(url, "video/mp4", **k)
    cc.media_controller.block_until_active(5)
    return cc.media_controller


# -- the wire -------------------------------------------------------------------------

def test_a_message_is_what_the_protocol_says_byte_for_byte():
    got = castv2.encode(castv2.Message("sender-0", "receiver-0", "urn:x", '{"type":"PING"}'))
    assert got == (b"\x00\x00\x00\x32" b"\x08\x00" b"\x12\x08sender-0" b"\x1a\x0areceiver-0"
                   b"\x22\x05urn:x" b"\x28\x00" b'\x32\x0f{"type":"PING"}')
    long = "å" * 300
    msg = castv2.Message("a", "b", "c", long)
    assert castv2.encode(msg) == fc.frame("a", "b", "c", long)      # the length in two bytes
    assert castv2.decode(castv2.encode(msg)[4:]) == msg
    raw = castv2.Message("a", "b", "c", binary=b"\x00\xff")
    assert castv2.decode(castv2.encode(raw)[4:]) == raw


def test_frames_come_out_whole_however_they_were_cut():
    msgs = [castv2.Message("a", "b", "c", str(i) * i) for i in range(1, 9)]
    wire = b"".join(castv2.encode(m) for m in msgs)
    for step in (1, 3, 7, 50, len(wire)):
        frames, got = castv2.Frames(), []
        for i in range(0, len(wire), step):
            got += list(frames.feed(wire[i:i + step]))
        assert got == msgs, step


def test_a_field_not_known_is_passed_over():
    body = castv2.encode(castv2.Message("a", "b", "c", "d"))[4:]
    body += b"\x40\x01" + b"\x51" + bytes(8) + b"\x5d" + bytes(4) + b"\x62\x02hi"
    assert castv2.decode(body) == castv2.Message("a", "b", "c", "d")


@pytest.mark.parametrize("body", [
    b"", b"\x08", b"\x12\x7fshort", b"\x12" + b"\xff" * 11, b"\x0b\x0c", b"\x51\x00",
    b"\x12\x01a\x1a\x01b",                          # no namespace
    b"\x12\x01\xff\x1a\x01b\x22\x01c",              # not UTF-8
])
def test_what_is_no_message_is_a_valueerror(body):
    with pytest.raises(ValueError):
        castv2.decode(body)


def test_a_length_made_up_is_refused_before_anything_is_kept():
    with pytest.raises(ValueError):
        list(castv2.Frames().feed(struct.pack("!I", castv2.MAX_FRAME + 1)))


# -- the ordinary way -------------------------------------------------------------------

def test_play_pause_seek_volume_and_stop(tv, cc):
    mc = play(cc, title="Film", current_time=12.5, stream_type="BUFFERED",
              media_info={"duration": 60.0})
    load = tv.last("LOAD")
    assert load["media"] == {"contentId": "http://10.0.0.2/a.mp4", "contentType": "video/mp4",
                             "streamType": "BUFFERED", "duration": 60.0,
                             "metadata": {"metadataType": 0, "title": "Film"}}
    assert load["currentTime"] == 12.5 and load["autoplay"] is True
    st = mc.status
    assert (st.player_state, st.current_time, st.media_session_id, st.duration, st.stream_type) == (
        "PLAYING", 12.5, 1, 60.0, "BUFFERED")
    mc.pause()
    assert mc.status.player_state == "PAUSED" and tv.last("PAUSE")["mediaSessionId"] == 1
    mc.play()
    mc.seek(30.0)
    assert mc.status.player_state == "PLAYING" and mc.status.current_time == 30.0
    assert abs(cc.status.volume_level - 0.4) < 1e-6 and cc.status.volume_muted is False
    cc.set_volume(0.7)
    cc.set_volume_muted(True)
    assert (tv.level, tv.muted) == (0.7, True)
    assert (cc.status.volume_level, cc.status.volume_muted) == (0.7, True)
    mc.enable_subtitle(3)
    assert mc.status.current_subtitle_tracks == [3]
    mc.show_tracks([])
    assert tv.last("EDIT_TRACKS_INFO")["activeTrackIds"] == []
    play(cc, active=[1])
    assert tv.last("LOAD")["activeTrackIds"] == [1]
    mc.stop()
    assert mc.status.player_state == "IDLE" and mc.status.idle_reason == "CANCELLED"
    assert tv.connections == 1 and tv.launches == 1


def test_a_live_stream_names_no_title_and_no_start(tv, cc):
    play(cc)
    load = tv.last("LOAD")
    assert load["media"]["streamType"] == "LIVE" and load["media"]["metadata"] == {}
    assert "currentTime" not in load


def test_the_player_that_runs_already_is_used_again(tv, cc):
    mc = play(cc)
    play(cc, "http://10.0.0.2/b.mp4")
    assert tv.launches == 1 and mc.status.media_session_id == 2
    assert ("IDLE", "INTERRUPTED") in cc.heard.media


def test_making_a_device_connects_to_nothing(tv):
    castv2.Device("TV", LOOP, tv.port).disconnect()
    time.sleep(0.1)
    assert tv.connections == 0


def test_letting_go_leaves_the_tv_playing(tv, cc):
    play(cc)
    cc.disconnect()
    assert until(lambda: "CLOSE" in tv.kinds(fc.CONNECTION))
    assert tv.media["playerState"] == "PLAYING" and "STOP" not in tv.kinds()
    assert cc.heard.conn[-1] == "DISCONNECTED"
    # And it can be talked to again.
    cc.wait(5)
    assert until(lambda: cc.media_controller._listeners and cc._transport)
    cc.media_controller.stop()
    # The TV says it has stopped a moment before it forgets what it played.
    assert until(lambda: tv.media is None)


# -- as a real one behaves on a bad day ----------------------------------------------------

def test_slow_answers_cut_in_pieces(tv, cc):
    tv.delay, tv.chop = 0.15, 5
    mc = play(cc)
    mc.pause()
    assert mc.status.player_state == "PAUSED"


def test_several_messages_in_one_write(tv, cc):
    mc = play(cc)
    src = tv.app[2]
    tv.raw(b"".join(fc.frame(src, "*", fc.MEDIA, json.dumps({"type": "MEDIA_STATUS", "status": [
        dict(tv.media, currentTime=t)]})) for t in range(1, 40)))
    assert until(lambda: mc.status.current_time == 39)


def test_a_ping_is_answered(tv, cc):
    cc.wait(5)
    tv.say("receiver-0", fc.HEARTBEAT, {"type": "PING"}, to="sender-0")
    assert until(lambda: tv.pongs == 1)


def test_a_device_gone_silent_is_noticed_and_connected_to_again(tv, cc, monkeypatch):
    monkeypatch.setattr(castv2, "PING_S", 0.1)
    monkeypatch.setattr(castv2, "DEAD_S", 0.5)
    mc = play(cc)
    time.sleep(1.2)
    assert tv.connections == 1 and tv.pings >= 1, "answered pings keep it"
    tv.answers_pings = False
    assert until(lambda: "LOST" in cc.heard.conn)
    tv.answers_pings = True
    assert until(lambda: tv.connections >= 2 and cc._transport)
    mc.pause()
    assert tv.media["playerState"] == "PAUSED" and tv.launches == 1


def test_a_lost_connection_comes_back_to_the_same_cast(tv, cc):
    mc = play(cc)
    tv.off()
    assert until(lambda: "LOST" in cc.heard.conn and "FAILED" in cc.heard.conn)
    assert mc.status.player_state == "PLAYING"          # as far as anyone knows
    with pytest.raises(castv2.CastError):
        mc.pause()
    tv.media.update(currentTime=99, playerState="BUFFERING")
    tv.on()
    assert until(lambda: mc.status.current_time == 99)
    assert mc.status.player_state == "BUFFERING" and mc.status.duration == 60.0
    assert cc.heard.conn[-1] == "CONNECTED"


def test_what_ended_while_the_connection_was_gone_is_told(tv, cc):
    mc = play(cc)
    tv.off()
    assert until(lambda: "LOST" in cc.heard.conn)
    tv.media = None
    tv.on()
    assert until(lambda: mc.status.player_state == "IDLE")
    # Another app came while nobody was there.
    play(cc)
    n = len(cc.heard.conn)
    tv.off()
    assert until(lambda: "LOST" in cc.heard.conn[n:])
    tv.start_app("233637DE", ("urn:x-cast:other",))
    tv.on()
    assert until(lambda: mc.status.player_state == "UNKNOWN")


def test_a_question_on_its_way_when_the_connection_goes_fails_at_once(tv, cc):
    mc = play(cc)
    tv.mute_kinds.add("PAUSE")
    threading.Timer(0.2, tv.drop).start()
    began = time.monotonic()
    with pytest.raises(castv2.CastError, match="lost"):
        mc.pause()
    assert time.monotonic() - began < 3


def test_an_answer_that_never_comes(tv, cc, monkeypatch):
    cc.wait(5)
    tv.mute_kinds.add("SET_VOLUME")
    with pytest.raises(castv2.CastError, match="no answer"):
        cc.ask(castv2.NS_RECEIVER, {"type": "SET_VOLUME", "volume": {}}, timeout=0.2)
    assert not cc._asked


def test_load_failed_is_a_refusal_with_its_code(tv, cc):
    tv.load = "LOAD_FAILED"
    mc = play(cc)
    assert (mc.status.player_state, mc.status.idle_reason) == ("IDLE", "ERROR")
    assert cc.heard.refused == ["905"]
    tv.load = "INVALID_REQUEST"
    play(cc)
    assert len(cc.heard.refused) == 2


def test_a_stream_that_began_and_then_failed_is_a_refusal_too(tv, cc):
    mc = play(cc)
    number = tv.last("LOAD")["requestId"]
    tv.say(tv.app[2], fc.MEDIA, {"type": "LOAD_FAILED", "requestId": number + 50}, "sender-0")
    tv.say(tv.app[2], fc.MEDIA, {"type": "LOAD_FAILED", "requestId": number}, "sender-0")
    assert until(lambda: mc.status.idle_reason == "ERROR")
    assert cc.heard.refused == ["LOAD_FAILED"], "another sender's says nothing of ours"


def test_load_cancelled_is_no_refusal(tv, cc):
    tv.load = "LOAD_CANCELLED"
    mc = play(cc)
    assert mc.status.idle_reason != "ERROR" and cc.heard.refused == []


def test_a_player_that_will_not_start(tv, cc):
    tv.launch_error = "NOT_ALLOWED"
    with pytest.raises(castv2.CastError, match="NOT_ALLOWED"):
        play(cc)
    assert "LOAD" not in tv.kinds()


def test_stop_before_it_has_begun_ends_the_player(tv, cc):
    tv.load = "SILENT"
    cc.wait(5)
    cc.media_controller.play_media("http://10.0.0.2/a.mp4", "video/mp4")
    cc.media_controller.stop()
    assert tv.last("STOP")["sessionId"] == "session-1" and tv.app[0] != fc.PLAYER


def test_another_sender_takes_over(tv, cc):
    mc = play(cc)
    # In the same player: a new session, whose tracks are not the old one's.
    tv.tracks = [{"trackId": 9, "type": "TEXT"}]
    with tv._lock:
        tv.new_media("http://10.0.0.9/theirs.mp4")
        tv.told()
    assert until(lambda: mc.status.media_session_id == 2)
    assert mc.status.subtitle_tracks == [{"trackId": 9, "type": "TEXT"}]
    # With an app of its own that has no player: ours is gone, and said so.
    tv.start_app("233637DE", ("urn:x-cast:other",))
    assert until(lambda: mc.status.player_state == "UNKNOWN")
    with pytest.raises(castv2.CastError):
        mc.pause()
    # Cast again: our player is started in its place.
    play(cc)
    assert tv.app[0] == fc.PLAYER and mc.status.player_state == "PLAYING"


def test_a_status_without_the_title_keeps_what_was_known_of_it(tv, cc):
    tv.tracks = [{"trackId": 2, "type": "TEXT"}, "junk"]
    mc = play(cc)
    tv.say(tv.app[2], fc.MEDIA, {"type": "MEDIA_STATUS", "status": [
        {"mediaSessionId": 1, "playerState": "PAUSED", "currentTime": 7}]})
    assert until(lambda: mc.status.player_state == "PAUSED")
    assert mc.status.subtitle_tracks == [{"trackId": 2, "type": "TEXT"}] and mc.status.duration == 60.0


def test_strange_values_are_never_taken(tv, cc):
    mc = play(cc)
    src = tv.app[2]
    tv.raw(fc.frame(src, "*", fc.MEDIA, '{"type":"MEDIA_STATUS","status":[{"mediaSessionId":1,'
                    '"playerState":["x"],"currentTime":1e999,"activeTrackIds":"no","media":[]}]}'))
    tv.raw(fc.frame("receiver-0", "*", fc.RECEIVER, '{"type":"RECEIVER_STATUS","status":'
                    '{"volume":{"level":NaN,"muted":"yes"},"applications":7}}'))
    assert until(lambda: mc.status.player_state == "UNKNOWN")       # no app left in it
    assert (cc.status.volume_level, cc.status.volume_muted) == (0.4, False)
    for text in ("", "not json", "[" * 100_000, "[1]", "null", '{"type":7}', '{"requestId":"x"}'):
        for ns in (fc.CONNECTION, fc.HEARTBEAT, fc.RECEIVER, fc.MEDIA, "urn:x"):
            tv.raw(fc.frame("receiver-0", "*", ns, text))
    cc.set_volume(0.2)
    assert tv.connections == 1


@pytest.mark.parametrize("junk", [
    b"\xff\xff\xff\xff" + b"x" * 100, struct.pack(">I", 5) + b"\xff" * 5, b"HTTP/1.1 400 Bad\r\n\r\n"])
def test_junk_ends_the_connection_and_a_new_one_is_made(tv, cc, junk):
    cc.wait(5)
    tv.raw(junk)
    assert until(lambda: "LOST" in cc.heard.conn)
    assert until(lambda: tv.connections == 2 and cc._ready())
    cc.set_volume(0.1)
    assert tv.level == 0.1


def test_the_reading_thread_never_waits_for_itself(tv, cc):
    said = []

    class Asks:
        def new_media_status(self, _status):
            try:
                cc.media_controller.pause()
            except castv2.CastError as e:
                said.append(str(e))
            raise RuntimeError("and a listener that fails ends nothing")

    cc.media_controller.register_status_listener(Asks())
    began = time.monotonic()
    play(cc).pause()
    assert said and time.monotonic() - began < 3 and tv.connections == 1


def test_many_threads_at_once(tv, cc):
    cc.wait(5)
    failed = []

    def ask(i):
        try:
            for n in range(20):
                cc.set_volume((i * 20 + n) / 200)
        except castv2.CastError as e:
            failed.append(e)
    threads = [threading.Thread(target=ask, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not failed and tv.kinds().count("SET_VOLUME") == 160 and tv.connections == 1


def test_nobody_there(monkeypatch):
    monkeypatch.setattr(castv2, "RETRY_S", 0.05)
    s = socket.create_server((LOOP, 0))
    port = s.getsockname()[1]
    s.close()
    d = castv2.Device("TV", LOOP, port, tries=2)
    began = time.monotonic()
    with pytest.raises(castv2.CastError):
        d.wait(5)
    assert time.monotonic() - began < 3 and until(lambda: d._thread is None)
    # One that takes the connection and says nothing.
    s = socket.create_server((LOOP, 0))
    d = castv2.Device("TV", LOOP, s.getsockname()[1], tries=1, timeout=0.3)
    with pytest.raises(castv2.CastError):
        d.wait(5)
    s.close()


def test_a_device_that_was_there_is_not_given_up_after_a_break(tv, monkeypatch):
    monkeypatch.setattr(castv2, "RETRY_S", 0.05)
    d = castv2.Device("TV", LOOP, tv.port, tries=2)     # known by its address
    d.heard = Heard()
    d.register_connection_listener(d.heard)
    d.wait(5)
    tv.off()
    assert until(lambda: d.heard.conn.count("FAILED") >= 4), "more than its first tries"
    tv.on()
    assert until(lambda: d.heard.conn[-1] == "CONNECTED") and "DISCONNECTED" not in d.heard.conn
    d.disconnect()


def test_a_device_with_another_address_is_found_again(monkeypatch):
    monkeypatch.setattr(castv2, "RETRY_S", 0.05)
    s = socket.create_server((LOOP, 0))
    port = s.getsockname()[1]
    s.close()
    tv, mine, other = fc.Chromecast(), uuid.uuid4(), uuid.uuid4()
    try:
        monkeypatch.setattr(castv2, "discover", lambda *_a: [
            castv2.Device("Other", LOOP, 1, other), castv2.Device("TV", LOOP, tv.port, mine)])
        d = castv2.Device("TV", LOOP, port, mine)
        d.wait(5)
        assert d.cast_info.port == tv.port and tv.connections == 1
        d.disconnect()
        # Not found, or without an id: left where it was.
        for own_id in (uuid.uuid4(), None):
            d = castv2.Device("TV", LOOP, port, own_id)
            d._look_again()
            assert d.cast_info.port == port
    finally:
        tv.off()


# -- the search ----------------------------------------------------------------------------

def _name(*parts):
    return b"".join(bytes([len(p.encode())]) + p.encode() for p in parts) + b"\0"


def _rr(name, rtype, rdata):
    return name + struct.pack("!HHIH", rtype, 0x8001, 120, len(rdata)) + rdata


SVC = ("_googlecast", "_tcp", "local")


def records(instance, port, txt, ip=LOOP, host="abc", with_txt=True, only_txt=False):
    inst = (instance, *SVC)
    raw = b"".join(bytes([len(t.encode())]) + t.encode() for t in txt)
    out = [_rr(_name(*SVC), mdns.T_PTR, _name(*inst)),
           _rr(_name(*inst), mdns.T_SRV, struct.pack("!HHH", 0, 0, port) + _name(host, "local")),
           _rr(_name(host, "local"), mdns.T_A, socket.inet_aton(ip))]
    if with_txt or only_txt:
        out.append(_rr(_name(*inst), mdns.T_TXT, raw))
    return struct.pack("!HHHHHH", 0, 0x8400, 0, len(out), 0, 0) + b"".join(out)


ID = "0123456789abcdef0123456789abcdef"
TV = ("Chromecast-Ultra-" + ID, 8009, [f"id={ID}", "md=Chromecast Ultra", "fn=Vardagsrum åäö", "ca=4101"])
GROUP = ("Google-Cast-Group-1", 32187, ["id=" + "ab" * 16, "md=Google Cast Group", "fn=Hela huset"])


class Answers:
    """An mDNS responder on this computer: straight back to whoever asks,
    or - *group* - only to the group's own port."""

    def __init__(self, devices, group=False, lazy=False):
        self.devices, self.lazy, self.asked = devices, lazy, []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if group:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(LOOP))
        self.sock.bind(("" if group else LOOP, 0))
        self.addr = (LOOP, self.sock.getsockname()[1])
        self.back = None
        if group:
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                 socket.inet_aton("224.0.0.251") + socket.inet_aton(LOOP))
            self.addr = self.back = ("224.0.0.251", self.addr[1])
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                data, who = self.sock.recvfrom(9000)
                if data[2] & 0x80:
                    continue
                _n, at = mdns._read_name(data, 12)
                kind = struct.unpack("!H", data[at:at + 2])[0]
                self.asked.append(kind)
                for d in self.devices:
                    self.sock.sendto(records(*d, with_txt=not self.lazy, only_txt=kind == mdns.T_TXT),
                                     self.back or who)
            except OSError:
                return

    def close(self):
        self.sock.close()


def _found(a, **k):
    try:
        return {d.name: d for d in castv2.discover(k.pop("timeout", 0.5), a.addr, lambda: [LOOP])}
    finally:
        a.close()


def test_the_search_reads_name_model_id_and_a_group_s_own_port():
    got = _found(Answers([TV, GROUP]))
    assert set(got) == {"Vardagsrum åäö", "Hela huset"}
    tv, group = got["Vardagsrum åäö"], got["Hela huset"]
    assert tv.uuid == uuid.UUID(ID) and tv.cast_info == castv2.CastInfo(LOOP, 8009, "Chromecast Ultra")
    assert group.cast_info.port == 32187 and group.uuid != tv.uuid


def test_a_txt_left_out_is_asked_for():
    a = Answers([TV], lazy=True)
    assert set(_found(a)) == {"Vardagsrum åäö"} and mdns.T_TXT in a.asked


def test_an_answer_sent_to_the_group_alone_is_heard():
    """What a firewall that knows mDNS lets through: the group's own port."""
    try:
        a = Answers([TV], group=True)
    except OSError as e:
        pytest.skip(f"no multicast on the loopback here ({e})")
    assert set(_found(a, timeout=1.0)) == {"Vardagsrum åäö"}


def test_every_network_is_asked_and_a_device_on_two_is_listed_once(monkeypatch):
    a, asked = Answers([TV]), []
    real = mdns._asking
    monkeypatch.setattr(mdns, "_asking", lambda one, group=None: asked.append(one) or real(None))
    try:
        got = castv2.discover(0.4, a.addr, lambda: ["192.168.1.5", "192.168.20.5"])
    finally:
        a.close()
    assert len(got) == 1 and set(asked) == {"192.168.1.5", "192.168.20.5"}


def test_what_an_answer_may_be():
    def inst(**k):
        return mdns.Instance(**{"name": "x", "host": "192.168.1.9", "port": 8009, "txt": {}, **k})
    assert castv2.from_instance(inst(host="203.0.113.7")) is None       # not at home
    assert castv2.from_instance(inst(port=0)) is None
    d = castv2.from_instance(inst(txt={"fn": "a\nb\x1b" + "c" * 200, "id": "nonsense"}))
    assert d.name == ("ab" + "c" * 200)[:80] and d.uuid is None
    assert castv2.from_instance(inst()).name == "x"
    # What it can do, in bits: a speaker has no picture.
    said = {ca: castv2.from_instance(inst(txt={"ca": ca})).cast_info.sound_only
            for ca in ("4101", "2052", "", "x", "-4", "9" * 5000)}
    assert said == {"4101": False, "2052": True, "": False, "x": False, "-4": False, "9" * 5000: False}


def test_no_damaged_message_does_worse_than_a_valueerror():
    import random
    rng = random.Random(8009)
    good = castv2.encode(castv2.Message("receiver-0", "*", castv2.NS_MEDIA, '{"type":"MEDIA_STATUS"}'))
    for _ in range(5000):
        bad = bytearray(good)
        for _ in range(rng.randrange(1, 6)):
            bad[rng.randrange(len(bad))] = rng.randrange(256)
        for wire in (bytes(bad), bytes(bad[4:rng.randrange(5, len(bad))])):
            try:
                castv2.decode(wire)
                list(castv2.Frames().feed(wire))
            except ValueError:
                pass
    # And no status does worse than be left out, whatever its values are.
    values = [None, True, -1, 10**400, 1e308, "x", [], {}, [None], [{}], {"a": 1}]
    names = ["mediaSessionId", "playerState", "idleReason", "currentTime", "supportedMediaCommands",
             "activeTrackIds", "media"]
    old = castv2.MediaStatus()
    for _ in range(3000):
        got = {n: rng.choice(values) for n in names if rng.random() < 0.7}
        if rng.random() < 0.5:
            got["media"] = {n: rng.choice(values) for n in ("duration", "streamType", "metadata", "tracks")}
        old = castv2._media_status(old, got)
        assert isinstance(old.subtitle_tracks, list) and isinstance(old.media_metadata, dict)
