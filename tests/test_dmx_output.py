from moi_lights.dmx_output import pro_packet


def test_pro_packet_framing():
    data = bytes(range(256)) * 2
    pkt = pro_packet(data)
    assert pkt[0] == 0x7E and pkt[1] == 6 and pkt[-1] == 0xE7
    n = pkt[2] | (pkt[3] << 8)
    assert n == 513 and len(pkt) == 4 + 513 + 1
    assert pkt[4] == 0 and pkt[5:-1] == data
