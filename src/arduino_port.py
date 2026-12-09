"""Identify the cabinet's gameplay Mega and servo Uno independently."""

from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile

from serial.tools import list_ports


ARDUINO_CLI_PATH = os.environ.get("CNC_ARDUINO_CLI", os.path.expanduser("~/bin/arduino-cli"))
CONFIG_PATH = Path(__file__).with_name("serial_port.json")
BOARD_FQBN = {"mega": "arduino:avr:mega", "uno": "arduino:avr:uno"}
BOARD_LABEL = {"mega": "Mega", "uno": "Uno"}


@dataclass(frozen=True)
class BoardPort:
    address: str
    identity: str
    roles: frozenset
    label: str


def read_settings(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_settings(path, data):
    path = Path(path)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(data, handle, indent=2)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def usb_identities():
    """Prefer unique serial numbers, falling back to the physical USB path."""
    devices = [port for port in list_ports.comports()
               if port.vid is not None and port.pid is not None]
    usb = {port.device: f"{port.vid:04x}:{port.pid:04x}" for port in devices}
    serial_ids = Counter((usb[port.device], port.serial_number) for port in devices
                         if port.serial_number)
    location_ids = Counter((usb[port.device], port.location) for port in devices
                           if port.location)
    identities = {}
    for port in devices:
        base = usb[port.device]
        if port.serial_number and serial_ids[base, port.serial_number] == 1:
            identities[port.device] = f"usb:{base}:serial:{port.serial_number}"
        elif port.location and location_ids[base, port.location] == 1:
            identities[port.device] = f"usb:{base}:location:{port.location}"
    return identities


def list_boards(timeout=8):
    """Enumerate candidates without opening their runtime serial ports."""
    result = subprocess.run([ARDUINO_CLI_PATH, "board", "list", "--json"],
                            capture_output=True, text=True, timeout=timeout, check=True)
    usb = {os.path.realpath(port): identity for port, identity in usb_identities().items()}
    boards = []
    for entry in json.loads(result.stdout).get("detected_ports", []):
        port = entry.get("port", {})
        address = port.get("address")
        if port.get("protocol") != "serial" or not address:
            continue
        matching = entry.get("matching_boards") or []
        types = {":".join(match.get("fqbn", "").split(":")[:3]) for match in matching}
        roles = frozenset(role for role, fqbn in BOARD_FQBN.items() if fqbn in types)
        # A recognized incompatible type cannot be manually assigned either.
        if matching and not roles:
            continue
        identity = usb.get(os.path.realpath(address), "")
        label = " / ".join(BOARD_LABEL[role] for role in BOARD_FQBN if role in roles)
        boards.append(BoardPort(address, identity, roles, label or "USB-soros panel"))
    return boards


def saved_bindings():
    data = read_settings(CONFIG_PATH)
    return {role: data[role] for role in BOARD_FQBN if isinstance(data.get(role), str)}


def bind_board(role, board):
    if not board.identity or (board.roles and role not in board.roles):
        raise ValueError("A panel típusa vagy stabil USB-azonosítója hiányzik.")
    bindings = saved_bindings()
    if any(other != role and identity == board.identity for other, identity in bindings.items()):
        raise ValueError("Ez a port már a másik panelhez van rendelve.")
    bindings[role] = board.identity
    write_settings(CONFIG_PATH, bindings)


def resolve_boards(boards, bindings=None):
    if bindings is None:
        bindings = saved_bindings()
    identity_counts = Counter(board.identity for board in boards)
    resolved = {}
    for role in BOARD_FQBN:
        identity = bindings.get(role)
        candidates = [
            board for board in boards
            if board.identity and identity_counts[board.identity] == 1
            and ((identity == board.identity and (not board.roles or role in board.roles))
                 if identity else (board.roles == {role} and board.identity not in bindings.values()))
        ]
        if len(candidates) == 1 and candidates[0] not in resolved.values():
            resolved[role] = candidates[0]
    return resolved
