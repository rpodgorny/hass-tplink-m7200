"""Offline tests for the M7200 client, status decoding and the HA-bound modules.

The crypto is the part worth pinning: a wrong pad, a mis-chunked RSA block or a
digest built from the wrong string all fail the same way from outside — the
modem simply refuses to log in — so a wire capture tells you nothing about
which one it was.

Needs `cryptography` and `aiohttp`, nothing else. No Home Assistant, no modem::

    python3 tests/test_protocol.py
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import base64
import copy
import hashlib
import importlib.util
import json
import sys
import types
import urllib.parse
from pathlib import Path

# Load the modules without importing the package (its __init__ pulls in HA).
_PKG = Path(__file__).resolve().parents[1] / "custom_components" / "tplink_m7200"
_pkg = types.ModuleType("m7")
_pkg.__path__ = [str(_PKG)]  # type: ignore[attr-defined]
sys.modules["m7"] = _pkg


def _load(name):
    spec = importlib.util.spec_from_file_location(f"m7.{name}", _PKG / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"m7.{name}"] = module
    spec.loader.exec_module(module)
    return module


api = _load("api")
status = _load("status")

from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402


# --- crypto ---------------------------------------------------------------


def test_padding_round_trips_including_the_exact_block():
    """PKCS#7 must add a whole block when the input already fits exactly.

    Padding nothing onto a 16-byte input is the classic version of this bug:
    it round-trips locally, because _unpad then eats the last real byte, and
    only the modem notices.
    """
    for size in (0, 1, 15, 16, 17, 31, 32):
        padded = api._pad(b"x" * size)
        assert len(padded) % 16 == 0, size
        assert len(padded) > size, f"{size}: no padding added"
        assert api._unpad(padded) == b"x" * size, size
    assert len(api._pad(b"x" * 16)) == 32


def test_session_key_survives_urlencoding():
    """The key and IV are sent as urlencoded form values, not as base64.

    Hence digits only: 16 random *bytes* would need escaping, and the modem
    reads the field back raw.
    """
    for _ in range(50):
        k = api._rand16()
        assert len(k) == 16
        assert k.isdigit(), k
        assert urllib.parse.quote(k) == k.decode()


def test_aes_round_trip():
    """Encrypt/decrypt with a fixed session key, as login does."""
    client = api.M7200Client("pw", host="127.0.0.1")
    client._key, client._iv = b"0123456789012345", b"5432109876543210"
    payload = json.dumps({"module": "status", "action": 0})
    assert client._aes_dec(client._aes_enc(payload)) == payload
    # Non-ASCII must survive too — operator names are not always Latin-1.
    assert client._aes_dec(client._aes_enc("Ω 中 é")) == "Ω 中 é"


def _rsa_round_trip(key, params):
    """Sign ``params`` with ``key``'s public half, then decrypt block by block.

    Mirrors what the modem does: it splits the hex blob into keylen-sized
    blocks, decrypts each, and concatenates.
    """
    numbers = key.public_key().public_numbers()
    client = api.M7200Client("pw", host="127.0.0.1")
    client._rsa = (numbers.n, numbers.e)
    signed = bytes.fromhex(client._rsa_sign(params))

    keylen = (numbers.n.bit_length() + 7) // 8
    assert len(signed) % keylen == 0, "not a whole number of RSA blocks"
    plain = b"".join(
        key.decrypt(signed[i : i + keylen], padding.PKCS1v15())
        for i in range(0, len(signed), keylen)
    )
    return plain, len(signed) // keylen


def test_rsa_sign_round_trips_a_real_login_payload():
    """The params a login actually sends must survive signing unchanged."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    params = {"key": "1" * 16, "iv": "2" * 16, "h": "a" * 32, "s": 12345}
    plain, _ = _rsa_round_trip(key, params)
    assert plain == urllib.parse.urlencode(params).encode()


def test_rsa_sign_chunks_payloads_longer_than_one_block():
    """Over keylen-11 bytes the blob must be split and concatenated, not truncated.

    PKCS#1 v1.5 caps a block at keylen-11, so a long payload has to span
    several. The modem joins them back, and getting the chunk size wrong loses
    everything past the first block — silently, because the device just refuses
    the login.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    block = (key.key_size // 8) - 11
    # Deliberately oversized so it cannot fit in one block whatever the key.
    params = {"key": "1" * 16, "iv": "2" * 16, "h": "a" * (block * 2), "s": 1}
    plain, blocks = _rsa_round_trip(key, params)
    assert blocks > 1, "payload did not span multiple blocks"
    assert plain == urllib.parse.urlencode(params).encode()


def test_login_sends_the_right_digest_and_gets_a_token():
    """Drive a whole login against a fake modem and inspect what it sent.

    Two different hashes go out in the same request and swapping them is easy:
    the *digest* is md5("<password>:<nonce>") and proves knowledge of the
    password for this session, while the signed `h` field is md5("admin<pw>").
    Getting either wrong looks identical from outside — the modem just refuses.
    """
    pw, nonce = "secret", "abcd1234"
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    numbers = key.public_key().public_numbers()
    sent = {}

    client = api.M7200Client(pw, host="127.0.0.1")

    async def fake_post(path, fields):
        if "sign" not in fields:  # step 1: handshake
            return base64.b64encode(
                json.dumps(
                    {
                        "seqNum": "100",
                        "rsaMod": f"{numbers.n:x}",
                        "rsaPubKey": f"{numbers.e:x}",
                        "nonce": nonce,
                    }
                ).encode()
            ).decode()
        sent.update(fields)  # step 2: what the client actually transmits
        return client._aes_enc(json.dumps({"token": "tok123"}))

    client._post = fake_post
    assert asyncio.run(client.login()) == "tok123"

    body = json.loads(client._aes_dec(sent["data"]))
    assert body["digest"] == hashlib.md5(f"{pw}:{nonce}".encode()).hexdigest()
    assert body["digest"] != hashlib.md5(f"{nonce}:{pw}".encode()).hexdigest()

    keylen = (numbers.n.bit_length() + 7) // 8
    blob = bytes.fromhex(sent["sign"])
    signed = b"".join(
        key.decrypt(blob[i : i + keylen], padding.PKCS1v15())
        for i in range(0, len(blob), keylen)
    )
    params = dict(urllib.parse.parse_qsl(signed.decode()))
    assert params["h"] == hashlib.md5(f"admin{pw}".encode()).hexdigest()
    assert params["key"] == client._key.decode()
    assert params["iv"] == client._iv.decode()
    # seq is the handshake's seqNum plus the encrypted body's length.
    assert int(params["s"]) == 100 + len(sent["data"])


def test_auth_handshake_rejects_a_malformed_reply():
    """A garbled step-1 reply must raise M7200Error, not ValueError/KeyError."""
    client = api.M7200Client("pw", host="127.0.0.1")

    async def fake_post(path, fields):
        return base64.b64encode(b'{"nonce": "x"}').decode()

    client._post = fake_post
    try:
        asyncio.run(client.login())
    except api.M7200Error as err:
        assert "bad auth handshake" in str(err), err
    else:
        raise AssertionError("missing seqNum was accepted")


# --- status decoding ------------------------------------------------------
#
# Everything goes through status.decode(), the same call the coordinator makes.

_FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "status.json").read_text())


def _payload(**overrides):
    """The fixture, with ``section__field=value`` overrides applied."""
    raw = copy.deepcopy(_FIXTURE)
    for name, value in overrides.items():
        section, field = name.split("__")
        raw[section][field] = value
    return raw


def test_a_status_payload_decodes_to_readings():
    """The fixture is a real M7200 (EU) v4.0 / FW 4.0.5 Build 251209 payload,
    captured with tools/dump.py and redacted."""
    assert status.decode(_payload()).readings == {
        "signal": 2,
        "network_type": "4G (LTE)",
        "connect_status": "Connected",
        "roaming": "No",
        "operator": "O2.CZ",
        "wan_ip": "10.20.30.40",
        "wan_ipv6": "2001:db8::1",
        "total_data": 99016871199,
        "today_data": 721715367,
        "rx_speed": 376,
        "tx_speed": 282,
        "connected_devices": 0,
        "unread_sms": 1,
        "battery": 100,
        "rssi": -57,
        "rsrp": -88,
        "rsrq": -14,
        "snr": 3.4,
        "band": 3,
    }


def test_readings_come_in_key_order():
    """Entities are created in KEYS order, so readings must cover exactly KEYS."""
    assert tuple(status.decode(_payload()).readings) == status.KEYS


def test_device_identity_comes_from_device_info():
    assert status.decode(_payload()).identity == status.Identity(
        model="M7200",
        firmware="4.0.5 Build 251209 Rel.1012n",
        hardware="M7200(EU) v4.0",
        imei="350000000000001",
        mac="00:00:5E:00:53:01",
    )


def test_the_snapshot_keeps_the_raw_payload_for_diagnostics():
    raw = _payload()
    assert status.decode(raw).raw is raw


def test_rssi_zero_is_not_a_reading():
    """0 dBm is 1 mW at the antenna — no modem reports it; it means "unknown".

    Seen interleaved between valid readings, so without this the history shows
    a spike to 0 every few polls.
    """
    assert status.decode(_payload(wan__rssi=0)).readings["rssi"] is None
    assert status.decode(_payload(wan__rssi="0")).readings["rssi"] is None
    assert status.decode(_payload(wan__rssi="-95.0")).readings["rssi"] == -95


def test_snr_is_decidecibels():
    """Raw values are always even across the observed samples: 0.2 dB steps."""
    assert status.decode(_payload(wan__snr=256)).readings["snr"] == 25.6
    assert status.decode(_payload(wan__snr="-58")).readings["snr"] == -5.8
    assert status.decode(_payload(wan__snr=0)).readings["snr"] == 0


def test_ipv6_sentinels_become_none():
    """The firmware signals "no IPv6" with an IPv4 zero address, among others."""
    for empty in ("", "0.0.0.0", "::", "0:0:0:0:0:0:0:0", "  ::  "):
        assert status.decode(_payload(wan__ipv6=empty)).readings["wan_ipv6"] is None, empty


def test_unknown_enum_codes_are_shown_not_swallowed():
    """A firmware that grows a new code should surface it, not read as blank."""
    assert status.decode(_payload(wan__networkType="3")).readings["network_type"] == "4G (LTE)"
    assert status.decode(_payload(wan__networkType=99)).readings["network_type"] == "unknown (99)"


def test_a_malformed_field_blanks_only_its_own_reading():
    readings = status.decode(_payload(wan__signalStrength="n/a")).readings
    assert readings["signal"] is None
    assert readings["network_type"] == "4G (LTE)"


def test_an_empty_payload_decodes_to_nothing_rather_than_raising():
    snapshot = status.decode({"wan": "not a dict"})
    assert set(snapshot.readings.values()) == {None}
    assert snapshot.identity == status.Identity()


# --- Home Assistant-bound modules ------------------------------------------
#
# Everything except api.py and status.py imports Home Assistant, so the suite
# cannot execute those modules. They are checked as source, through `ast`.

_HA_BOUND = sorted(
    p for p in _PKG.glob("*.py") if p.name not in {"api.py", "status.py"}
)


def _undefined_names(src):
    """Names a module loads but never imports, defines or binds — a miniature
    pyflakes. Module-level, so a name bound anywhere counts as bound."""
    tree = ast.parse(src)
    bound = set(dir(builtins)) | {"__name__", "__file__", "annotations"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            bound |= {a.asname or a.name for a in node.names}
        elif isinstance(node, ast.Import):
            bound |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    used = {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    return sorted(used - bound)


def test_ha_bound_modules_have_no_undefined_names():
    """Every name a Home Assistant-bound module uses must be imported or defined.

    0.3.0 shipped a sensor.py that dropped `_YESNO` from its import list. The
    suite never executed the module, so the NameError surfaced on a live
    instance as `ImportError: Exception importing
    custom_components.tplink_m7200.sensor`, with the whole integration failing
    to set up. Importing is not an option here; this static check closes the gap.
    """
    assert _HA_BOUND, "no Home Assistant-bound modules found"
    for path in _HA_BOUND:
        missing = _undefined_names(path.read_text())
        assert not missing, f"{path.name} uses undefined names: {missing}"


def test_the_undefined_name_check_catches_a_dropped_import():
    assert _undefined_names("from x import a\nprint(a, b)\n") == ["b"]


def _meta_keys():
    """The string keys of sensor.py's `_META` dict literal."""
    tree = ast.parse((_PKG / "sensor.py").read_text())
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign | ast.Assign)
            and "_META" in {t.id for t in (node.targets if isinstance(node, ast.Assign) else [node.target])}
        ):
            assert isinstance(node.value, ast.Dict), "_META is not a dict literal"
            return [ast.literal_eval(k) for k in node.value.keys]
    raise AssertionError("sensor.py defines no _META")


def test_every_reading_has_presentation_and_nothing_else_does():
    """sensor.py looks _META up strictly by status.KEYS at setup.

    A key status.py gains but sensor.py does not describe is a KeyError that
    kills the whole sensor platform; a key only in _META is dead presentation.
    """
    meta = _meta_keys()
    assert len(meta) == len(set(meta)), "duplicate keys in _META"
    assert set(meta) == set(status.KEYS), set(meta) ^ set(status.KEYS)


def test_every_reading_has_a_translation():
    """A key with no name in strings.json is an unnamed entity and a log error.

    It only shows up on hardware that reports that field, which is exactly the
    kind of gap that ships.
    """
    strings = json.loads((_PKG / "strings.json").read_text())["entity"]["sensor"]
    icons = json.loads((_PKG / "icons.json").read_text())["entity"]["sensor"]
    for key in status.KEYS:
        assert key in strings, f"{key}: no name in strings.json"
    assert set(icons) <= set(strings), set(icons) - set(strings)

    # strings.json and its en.json copy must not drift apart.
    assert (_PKG / "strings.json").read_text() == (
        _PKG / "translations" / "en.json"
    ).read_text()


def _redacted_names():
    """The string literals in diagnostics.py's TO_REDACT set."""
    tree = ast.parse((_PKG / "diagnostics.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "TO_REDACT" for t in node.targets
        ):
            return {
                e.value for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            }
    raise AssertionError("diagnostics.py defines no TO_REDACT")


def test_diagnostics_redact_every_identifying_field_a_real_modem_sends():
    """These are the fields of the real payload in the fixture that identify
    the subscriber, the SIM, the hardware or the network: what a bug report
    must not carry. 0.3.1 listed `dns1`/`dns2`, which the modem does not
    send, and missed `dns1v4` and friends."""
    identifying = {
        ("deviceInfo", "mac"), ("deviceInfo", "imei"), ("deviceInfo", "imsi"),
        ("deviceInfo", "simNumber"),
        ("wan", "ipv4"), ("wan", "ipv6"),
        ("wan", "dns1v4"), ("wan", "dns2v4"), ("wan", "dns1v6"), ("wan", "dns2v6"),
        ("wlan", "ssid"),
    }
    for section, field in identifying:
        assert field in _FIXTURE[section], f"{section}.{field} is not in the payload"
    missing = {field for _, field in identifying} - _redacted_names()
    assert not missing, f"diagnostics would leak: {sorted(missing)}"


def _main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for test in tests:
        test()
        print(f"ok  {test.__name__}")
    print(f"\n{len(tests)} passed")


if __name__ == "__main__":
    _main()
