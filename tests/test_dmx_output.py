from moi_lights.dmx_output import find_dmx_port, list_ports, pro_packet


def test_pro_packet_framing():
    data = bytes(range(256)) * 2
    pkt = pro_packet(data)
    assert pkt[0] == 0x7E and pkt[1] == 6 and pkt[-1] == 0xE7
    n = pkt[2] | (pkt[3] << 8)
    assert n == 513 and len(pkt) == 4 + 513 + 1
    assert pkt[4] == 0 and pkt[5:-1] == data


def _fake_ports(monkeypatch, *ports):
    from types import SimpleNamespace

    from serial.tools import list_ports as lp
    monkeypatch.setattr(lp, "comports", lambda: [
        SimpleNamespace(device=d, vid=v, pid=p, description=d) for d, v, p in ports])


def test_dmx_cable_found_among_pi_ports(monkeypatch):
    _fake_ports(monkeypatch, ("/dev/ttyAMA0", None, None), ("/dev/ttyUSB1", 0x1A86, 0x7523),
                ("/dev/ttyUSB0", 0x0403, 0x6001))
    assert find_dmx_port() == "/dev/ttyUSB0"
    # The built-in port is listed last, so it is never picked by default.
    assert [p for p, _ in list_ports()][-1] == "/dev/ttyAMA0"


def test_no_dmx_cable(monkeypatch):
    _fake_ports(monkeypatch, ("/dev/ttyAMA0", None, None))
    assert find_dmx_port() is None
