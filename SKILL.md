---
name: f1-25-telemetry
description: Reference for capturing and decoding UDP telemetry from the EA SPORTS F1 25 video game to build custom dashboards, data loggers, or analysis tools. Use this skill whenever the user mentions F1 25, F1 24, F1 game telemetry, UDP packets from a racing game, building a sim racing dashboard, intercepting game data over the network, or decoding binary game telemetry. Covers network setup (PC game → Mac/Linux receiver), in-game UDP configuration, the packet header format, key packet structures (CarTelemetry, Motion, LapData), Python decoder patterns using the struct module, and common gotchas.
---

# F1 25 UDP Telemetry

The F1 25 game broadcasts live telemetry as UDP packets. You point the game at any IP+port on your local network and it streams binary structs containing speed, RPM, position, lap times, tyre data, etc. This is how SimHub, F1Laps, RaceLab, and similar tools work.

This skill covers everything needed to capture and decode those packets yourself.

## Architecture overview

```
[PC running F1 25] --UDP--> [Receiver: parses packets] --WebSocket--> [Browser dashboard]
```

The receiver and the game don't have to be on the same machine. A common setup is to run the game on a Windows PC and receive on a Mac so the parsing/dashboard load doesn't tax the game machine.

## Network setup

### Requirements

- Both devices on the same LAN/subnet (first three octets of the IP must match, e.g. both `192.168.1.x`).
- No AP isolation / guest network — those block client-to-client UDP.
- Receiver's port 20777 (or whatever you choose) not blocked by its firewall.

### Find the receiver's local IP

On macOS:

```bash
ipconfig getifaddr en0    # Wi-Fi on most Macs
ipconfig getifaddr en1    # Ethernet or Wi-Fi on older Macs
ifconfig | grep "inet " | grep -v 127.0.0.1   # show all
```

On Linux:

```bash
ip -4 addr show | grep inet
hostname -I
```

On Windows (if the receiver is also Windows):

```powershell
ipconfig
```

You want the local IP — `192.168.x.x` or `10.0.x.x`, never the public IP.

### Optional: stable IP for the receiver

DHCP may hand the receiver a different IP after a reconnect, which means re-typing it in the game. Either:

- Set a **DHCP reservation** in the router admin page (bind MAC → IP), or
- Configure a **manual IP** on the receiver outside the router's DHCP pool.

Skip this for the first test — just use whatever DHCP gave you.

### Firewall

- **macOS**: System Settings → Network → Firewall. Either disable temporarily, or add the Python binary and allow incoming.
- **Windows receiver**: allow inbound UDP on the chosen port.
- **PC running the game**: outbound UDP is allowed by default. No action needed unless a strict policy blocks it.

### Sanity check connectivity

From the receiver, ping the PC: `ping <PC_IP>`. A successful ping confirms the devices can talk. A failed ping isn't conclusive (Windows blocks ICMP by default in some configs), but a successful one rules out network-layer problems.

## In-game UDP settings (F1 25)

Path: **Options → Settings → UDP Telemetry Settings**

| Setting            | Value                                                          |
| ------------------ | -------------------------------------------------------------- |
| UDP Telemetry      | **On**                                                         |
| UDP Broadcast Mode | **Off** (set IP manually instead)                              |
| UDP IP Address     | Receiver's local IP (e.g. `192.168.1.42`)                      |
| UDP Port           | **20777** (default; match both ends)                           |
| UDP Send Rate      | **20–60 Hz** (start at 20, bump if needed)                     |
| UDP Format         | **2025** (or **2024** for backwards compat with older parsers) |
| Your Telemetry     | **Public** (always full data for own car regardless)           |
| Show Player Names  | (irrelevant for telemetry)                                     |
| UDP Restrict Data  | **Off** unless streaming a league race (see below)             |

### Restricted vs unrestricted

The "Restricted Data" toggle limits what's sent for **other cars** in online sessions — used in league broadcasts to prevent opponents from snooping setups and detailed inputs. Your own car's data is always sent in full. For a personal dashboard: **leave it Off**.

### Console (PS5 / Xbox) note

UDP telemetry also works from console. Same settings menu. Point UDP IP at your receiver PC/Mac on the same Wi-Fi. PCs and consoles use the identical packet format.

## Packet structure overview

Every packet starts with a 28-byte header. Total packet size depends on the type. Largest is Motion (~1349B); CarTelemetry is 1351B; LapData is ~1131B. A 2048-byte receive buffer is safely larger than any single packet.

### Header (28 bytes)

```
Offset  Type     Field                       Notes
------  ----     -----                       -----
0       uint16   packetFormat                e.g. 2025
2       uint8    gameYear                    e.g. 25
3       uint8    gameMajorVersion
4       uint8    gameMinorVersion
5       uint8    packetVersion
6       uint8    packetId                    <-- identifies packet type
7       uint64   sessionUID
15      float32  sessionTime
19      uint32   frameIdentifier
23      uint32   overallFrameIdentifier
27      uint8    playerCarIndex              <-- index into the 22-car arrays
28      uint8    secondaryPlayerCarIndex     0xFF if no split-screen player
```

Python struct format: `<HBBBBBQfIIBB` → 28 bytes.

### packetId map

|  ID | Name                | Purpose                                            |
| --: | ------------------- | -------------------------------------------------- |
|   0 | Motion              | World position, velocity, g-forces, yaw/pitch/roll |
|   1 | Session             | Track, weather, marshal zones, session type        |
|   2 | LapData             | Lap times, sectors, position, lap distance         |
|   3 | Event               | Discrete events (fastest lap, retirement, penalty) |
|   4 | Participants        | Driver names, teams, nationalities                 |
|   5 | CarSetups           | Wing angles, brake bias, tyre pressures (setup)    |
|   6 | CarTelemetry        | Speed, RPM, throttle, brake, steer, tyre temps     |
|   7 | CarStatus           | Fuel, ERS, tyre compound, damage flags             |
|   8 | FinalClassification | End-of-race results                                |
|   9 | LobbyInfo           | Pre-race lobby state                               |
|  10 | CarDamage           | Per-component damage percentages                   |
|  11 | SessionHistory      | All lap times for one car                          |
|  12 | TyreSets            | Tyre stints/inventory                              |
|  13 | MotionEx            | Suspension, wheel speeds (player car only)         |
|  14 | TimeTrial           | Personal best / rival sector breakdown             |
|  15 | LapPositions        | Position-on-track history per lap                  |

A typical dashboard only consumes a handful: 6 (CarTelemetry), 2 (LapData), 7 (CarStatus), 0 (Motion), 1 (Session). Add others as needed.

## Key packet structures

### CarTelemetry (packet ID 6) — 60 bytes per car × 22 cars

The most-used packet. Sent at the configured rate (up to 60Hz).

```
uint16   speed                  km/h
float32  throttle               0.0 - 1.0
float32  steer                  -1.0 (left) to 1.0 (right)
float32  brake                  0.0 - 1.0
uint8    clutch                 0 - 100
int8     gear                   -1 (R), 0 (N), 1-8
uint16   engineRPM
uint8    drs                    0 off, 1 on
uint8    revLightsPercent       0 - 100
uint16   revLightsBitValue      bitfield for individual LEDs
uint16   brakeTemps[4]          RL, RR, FL, FR (°C)
uint8    tyreSurfaceTemps[4]    °C
uint8    tyreInnerTemps[4]      °C
uint16   engineTemp             °C
float32  tyrePressures[4]       PSI
uint8    surfaceTypes[4]        material code (asphalt/grass/kerb/etc.)
```

Python struct format: `<HfffBbHBBH4H4B4BH4f4B` → 60 bytes.

**Wheel array order: RL, RR, FL, FR** (rear left, rear right, front left, front right). Easy gotcha when building a dashboard.

### Motion (packet ID 0) — 60 bytes per car × 22 cars

Position and movement. Use for minimaps and replays.

```
float32  worldPositionX         meters
float32  worldPositionY         meters (vertical)
float32  worldPositionZ         meters
float32  worldVelocityX
float32  worldVelocityY
float32  worldVelocityZ
int16    worldForwardDirX       normalized * 32767
int16    worldForwardDirY
int16    worldForwardDirZ
int16    worldRightDirX
int16    worldRightDirY
int16    worldRightDirZ
float32  gForceLateral
float32  gForceLongitudinal
float32  gForceVertical
float32  yaw                    radians
float32  pitch                  radians
float32  roll                   radians
```

Python struct format: `<ffffff6hffffff` → 60 bytes.

**Minimap recipe:** record `(x, z)` for one clean lap = track outline. Plot live `(x, z)` as a moving dot. Use `yaw` to rotate a car-shaped marker. Compute min/max X/Z from the recorded outline to scale to your canvas — bounding box varies per track.

### LapData (packet ID 2)

For lap times, deltas, sectors, and "how far around the lap am I". Sent at the configured rate.

Key fields per car (full struct is in the spec — these are the commonly-used ones):

```
uint32   lastLapTimeMS
uint32   currentLapTimeMS
uint16   sector1TimeMS
uint8    sector1TimeMinutes
uint16   sector2TimeMS
uint8    sector2TimeMinutes
uint16   deltaToCarInFrontMS
uint16   deltaToRaceLeaderMS
float32  lapDistance             meters since last s/f crossing
float32  totalDistance           meters since session start
float32  safetyCarDelta
uint8    carPosition             1-22
uint8    currentLapNum
uint8    pitStatus               0 none, 1 pitting, 2 in pit area
uint8    sector                  0 = S1, 1 = S2, 2 = S3
uint8    currentLapInvalid       0 valid, 1 invalid
uint8    penalties               total in seconds
... (additional fields follow; check spec for exact tail)
```

`lapDistance` resets to 0 at each start/finish line crossing. Use for sector progress bars, "you're at turn 7" indicators, and reference-lap deltas.

## Receiver code

### Minimal sanity-check listener

Confirms packets are arriving. Doesn't decode contents.

```python
import socket

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", 20777))
print("listening on UDP 20777...")

while True:
    data, addr = s.recvfrom(2048)
    print(f"{len(data)} bytes from {addr}")
```

If nothing prints: it's network/firewall/IP, not the code. Re-check the Mac IP in the game, ping between machines, disable firewall temporarily.

### Header decoder with packet type identification

Verifies the stream is healthy and the format string is correct.

```python
import socket, struct

HEADER_FMT = "<HBBBBBQfIIBB"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 28

PACKET_TYPES = {
    0: "Motion", 1: "Session", 2: "LapData", 3: "Event",
    4: "Participants", 5: "CarSetups", 6: "CarTelemetry",
    7: "CarStatus", 8: "FinalClassification", 9: "LobbyInfo",
    10: "CarDamage", 11: "SessionHistory", 12: "TyreSets",
    13: "MotionEx", 14: "TimeTrial", 15: "LapPositions",
}

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", 20777))

while True:
    data, _ = s.recvfrom(2048)
    fmt, _, maj, min_, _, pid = struct.unpack("<HBBBBB", data[:7])
    print(f"{len(data):4d}B  fmt={fmt} v{maj}.{min_}  {PACKET_TYPES.get(pid, '?')}")
```

Expect a healthy mix. CarTelemetry should dominate (~20–60Hz). Session is slow (~2Hz). If you only see one type or unknown IDs, the format setting is wrong — flip the game between 2024 and 2025 formats.

### Full CarTelemetry decoder

```python
import socket, struct
from dataclasses import dataclass

HEADER_FMT = "<HBBBBBQfIIBB"
HEADER_SIZE = struct.calcsize(HEADER_FMT)

CAR_TELEMETRY_FMT = "<HfffBbHBBH4H4B4BH4f4B"
CAR_TELEMETRY_SIZE = struct.calcsize(CAR_TELEMETRY_FMT)  # 60
NUM_CARS = 22
PACKET_CAR_TELEMETRY_ID = 6


@dataclass
class CarTelemetry:
    speed: int
    throttle: float
    steer: float
    brake: float
    clutch: int
    gear: int
    engine_rpm: int
    drs: int
    rev_lights_percent: int
    rev_lights_bits: int
    brake_temps: tuple
    tyre_surface_temps: tuple
    tyre_inner_temps: tuple
    engine_temp: int
    tyre_pressures: tuple
    surface_types: tuple


def parse_car_telemetry(data: bytes, car_index: int) -> CarTelemetry:
    offset = HEADER_SIZE + car_index * CAR_TELEMETRY_SIZE
    f = struct.unpack_from(CAR_TELEMETRY_FMT, data, offset)
    return CarTelemetry(
        speed=f[0], throttle=f[1], steer=f[2], brake=f[3],
        clutch=f[4], gear=f[5], engine_rpm=f[6], drs=f[7],
        rev_lights_percent=f[8], rev_lights_bits=f[9],
        brake_temps=f[10:14],
        tyre_surface_temps=f[14:18],
        tyre_inner_temps=f[18:22],
        engine_temp=f[22],
        tyre_pressures=f[23:27],
        surface_types=f[27:31],
    )


def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 20777))
    while True:
        data, _ = s.recvfrom(2048)
        header = struct.unpack_from(HEADER_FMT, data, 0)
        packet_id = header[5]
        player_idx = header[10]
        if packet_id != PACKET_CAR_TELEMETRY_ID:
            continue
        me = parse_car_telemetry(data, player_idx)
        gear_str = {-1: "R", 0: "N"}.get(me.gear, str(me.gear))
        print(f"gear={gear_str:>2}  rpm={me.engine_rpm:>5}  "
              f"speed={me.speed:>3}  thr={me.throttle:.2f}  brk={me.brake:.2f}")


if __name__ == "__main__":
    main()
```

## Struct format string reference

Quick reference for Python's `struct` module conventions used here:

|    Code    | Type                      | Size |
| :--------: | ------------------------- | :--: |
|    `<`     | little-endian, no padding |  —   |
|    `B`     | uint8                     |  1   |
|    `b`     | int8                      |  1   |
|    `H`     | uint16                    |  2   |
|    `h`     | int16                     |  2   |
|    `I`     | uint32                    |  4   |
|    `Q`     | uint64                    |  8   |
|    `f`     | float32                   |  4   |
|    `d`     | float64                   |  8   |
|    `4H`    | four uint16s in a row     |  8   |
| `s` / `Ns` | char array of length N    |  N   |

**Always use `<` as the first character** — F1 wires little-endian with packed (no-alignment) structs. Without it, Python will insert alignment padding and your offsets will be wrong.

Use `struct.calcsize(fmt)` instead of hardcoding sizes. If `calcsize` doesn't match the documented size (e.g. 60 for CarTelemetry), the format string is wrong.

## Dashboard architecture suggestion

For a web-based dashboard (matches the user's web-dev background):

```
F1 25 (PC) --UDP-> Python listener --WebSocket-> Browser frontend
                       |
                       v
                  (optional: SQLite/Postgres for replay)
```

- **Listener**: Python with `asyncio` + `websockets`. Receive UDP, decode, push deltas to connected browser clients. Run on the Mac.
- **Frontend**: React/Vue/whatever. Open a WebSocket to the listener, render gauges/charts.
- **Don't push raw bytes to the browser** — parse server-side and send structured JSON (or MessagePack for bandwidth).
- **Throttle the WebSocket** if needed: even at 60Hz of CarTelemetry, that's 60 messages/sec — fine for a single client, may want batching for many.
- **For lap replays**: log decoded packets with timestamps to disk (JSONL is dead-simple; Parquet if you want to analyze later).

## Common gotchas

- **Receiver's IP changed.** DHCP reassigned a new IP. The game is still sending to the old one. Re-check `ipconfig getifaddr en0` and update in-game. Set a DHCP reservation to avoid this.
- **No packets at all.** Most likely (in order): wrong IP in game, AP isolation on Wi-Fi, OS firewall blocking inbound UDP, game UDP toggle is off, not actually on track (telemetry only flows during a session).
- **Wheel array order.** RL, RR, FL, FR — not FL, FR, RL, RR. Don't assume.
- **Format mismatch.** If `len(data)` for CarTelemetry isn't 1351, or `packet_id` shows nonsense values like 200+, the in-game UDP Format is set to something the parser doesn't expect. Flip between 2024 and 2025.
- **Negative gear.** `gear` is `int8`, not `uint8` — must use `b`, not `B`, in the format string. Reverse is `-1`.
- **Direction vectors are normalized int16s, not floats.** In Motion, `worldForwardDir*` and `worldRightDir*` are stored as int16 with values in range `[-32767, 32767]`. Divide by 32767.0 to get the unit vector.
- **Spec drift between game years.** F1 25 added new packets (TimeTrial, LapPositions) vs F1 24. F1 25 can be configured to emit the 2024 format for backwards compatibility with parsers written against F1 24.
- **Don't trust memory for the spec.** EA publishes an authoritative UDP spec PDF on their forums for each year. Always diff against the current spec when fields look off — fields get added/reordered between versions.
- **Telemetry only flows when on track.** Sitting in menus = no packets. Get into Time Trial / Practice / a session and drive out of the pits before debugging "why no data".

## Where to find the official spec

EA publishes the UDP specification PDF in the EA Forums F1 Game Info Hub. Search:

```
"F1 25 UDP specification" EA forums
```

The PDF lists every packet's full C struct definition in the same field order used in the wire format — translate directly to Python struct format strings.

## Existing libraries (if you don't want to write a parser)

- **Python**: `f1-24-telemetry` / `f1-2024-telemetry` on PyPI (works with F1 25 in 2024-compat mode). Search PyPI for newer F1 25-specific packages.
- **Node**: search npm for `f1-2024-udp` / similar packages.
- **SimHub / F1Laps / RaceLab**: full off-the-shelf telemetry apps if the goal is to _use_ telemetry rather than _learn how it works_.

Rolling your own is recommended for learning and for full control over the data model.
