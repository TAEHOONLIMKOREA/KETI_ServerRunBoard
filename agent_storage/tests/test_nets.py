import pytest

from runboard_storage_agent.collector.nets import NetCounters, net_rates, read_nets


def _iface(tree, name, *, physical=True, speed="1000", operstate="up", rx=0, tx=0, **files):
    base = f"sys/class/net/{name}"
    if physical:
        tree.link(f"{base}/device", f"sys/devices/pci0000:00/{name}")
    if speed is not None:
        tree.write(f"{base}/speed", f"{speed}\n")
    tree.write(f"{base}/operstate", f"{operstate}\n")
    tree.write(f"{base}/statistics/rx_bytes", f"{rx}\n")
    tree.write(f"{base}/statistics/tx_bytes", f"{tx}\n")
    for key, value in files.items():
        tree.write(f"{base}/{key}", f"{value}\n")


def test_only_physical_interfaces(tree):
    _iface(tree, "eno1")
    _iface(tree, "eno2", speed="10000")  # bond 구성원
    _iface(tree, "eno3", speed="-1", operstate="down")
    _iface(tree, "bond0", physical=False, speed="11000")
    tree.mkdir("sys/class/net/bond0/bonding")
    _iface(tree, "br0", physical=False)
    _iface(tree, "eno1.100", physical=False)
    _iface(tree, "lo", physical=False, speed=None, operstate="unknown")
    _iface(tree, "veth1a2b3c", physical=False, speed="10000")
    _iface(tree, "docker0", physical=False, operstate="down")
    nets = {item["name"]: item for item, _ in read_nets(tree.sys)}
    assert list(nets) == ["eno1", "eno2", "eno3"], "bond 묶음·브리지·VLAN·lo·veth·docker 는 뺀다"
    assert nets["eno1"] == {"name": "eno1", "speed_mbps": 1000, "up": True}
    assert nets["eno3"] == {"name": "eno3", "speed_mbps": None, "up": False}, "speed -1 은 None"


def test_unreadable_speed_and_unknown_operstate(tree):
    _iface(tree, "ib0", speed=None, operstate="unknown", carrier="1")
    _iface(tree, "eth9", speed="0", operstate="unknown")
    nets = {item["name"]: item for item, _ in read_nets(tree.sys)}
    assert nets["ib0"]["speed_mbps"] is None and nets["ib0"]["up"] is True, "unknown 이면 carrier"
    assert nets["eth9"] == {"name": "eth9", "speed_mbps": None, "up": None}


def test_rates():
    a, b = NetCounters(1000, 5000), NetCounters(11000, 4000)
    rates = net_rates(a, b, 10.0)
    assert rates["rx_bps"] == pytest.approx(1000.0)
    assert rates["tx_bps"] is None, "카운터가 줄면 None"
    assert net_rates(None, b, 10.0) == {"rx_bps": None, "tx_bps": None}
    assert net_rates(NetCounters(None, 1), NetCounters(5, 2), 1.0) == {
        "rx_bps": None,
        "tx_bps": 1.0,
    }
