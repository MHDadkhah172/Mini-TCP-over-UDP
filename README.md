# Mini-TCP over UDP

A custom implementation of a **Mini-TCP** transport protocol built entirely over raw UDP (`SOCK_DGRAM`) in Python. This project implements core TCP mechanisms—including connection management, reliable data transfer, pipelining, flow control, and congestion control—alongside an unreliable network channel simulator and real-time visualization.

---

## Key Features

### Mandatory Features (`M1` – `M7`)
* **Custom 17-Byte Header & Integrity (`M1`):** Big-endian binary header with sequence/acknowledgment numbers, control flags, receive window, payload length, and 16-bit RFC 1071 Internet Checksum.
* **Unreliable Channel Simulator (`M2`):** Non-blocking simulation of packet **Loss**, bit **Corruption** (injected post-checksum), **Delay**, and **Reordering** over loopback UDP.
* **Connection Management (`M3`):** 3-Way Handshake (`SYN` → `SYN-ACK` → `ACK`) with random ISN, graceful teardown (`FIN` / `ACK` / `TIME_WAIT`), duplicate control handling, and retry limits.
* **Stop-and-Wait & Dynamic RTO (`M4`):** Reliable single-packet transfer with Jacobson/Karels dynamic `EstRTT`, `DevRTT`, and `RTO` estimation (Karn's algorithm applied to exclude retransmitted samples).
* **Go-Back-N Pipelining & Fast Retransmit (`M5`):** Sliding window transmission with cumulative ACKs, single base timer, and immediate retransmission on 3 Duplicate ACKs.
* **TCP Reno Congestion Control & Plotting (`M6`):** Full Slow Start, Congestion Avoidance (AIMD), and Fast Recovery state machine with sawtooth chart export (`cwnd_plot.png`).
* **Interactive CLI & Error Handling (`M7`):** Interactive sender console with live event logging, SHA-256 integrity verification, throughput/goodput reporting, and crash-free handling of invalid inputs or unreachable receivers.

### Bonus Features (`B1` – `B4`)
* **Flow Control & Zero Window Probe (`B1`):** Simulated bounded receiver buffer (`--buffer-size`, `--slow-reader`), dynamic `rwnd` advertisement in ACKs, effective window `min(cwnd, rwnd)`, and Zero Window Probing (`FLAG_PROBE`) to prevent deadlock.
* **Selective Repeat (`B2`):** Independent per-packet timers, receiver out-of-order reorder buffer, individual acknowledgments (`FLAG_SACK`), and targeted single-packet retransmission.
* **TCP Tahoe vs. TCP Reno Comparison (`B3`):** Deterministic side-by-side comparison under identical fault seeds via `compare_cc`, generating `tahoe_vs_reno.png`.
* **Real-Time Dashboard (`B4`):** Live `matplotlib` dashboard displaying `cwnd`, `ssthresh`, and `Throughput` during active transfers (`dashboard on`).

---

## Project Architecture

```text
Mini-TCP-over-UDP/
├── packet.py          # 17-byte custom header serialization & 16-bit Internet Checksum
├── channel.py         # Non-blocking unreliable channel simulator (Loss, Corrupt, Delay, Reorder)
├── congestion.py      # TCP Reno & TCP Tahoe state machines + cwnd history tracking
├── visualizer.py      # Static charts (cwnd_plot, tahoe_vs_reno) & live dashboard
├── receiver.py        # UDP receiver (port 9000) supporting raw, stop_and_wait, gbn, sr & rwnd
├── sender.py          # Interactive sender CLI, RDT engines, RTT estimator & metrics
├── utils.py           # Test file generator (sample.bin) & SHA-256 integrity helper
├── test_results.txt   # Captured console logs for acceptance tests (T1–T10)
├── cwnd_plot.png      # TCP Reno congestion window visualization
└── tahoe_vs_reno.png  # TCP Reno vs. TCP Tahoe comparison chart
```

---

## Custom Packet Header Structure

Each Mini-TCP segment is encapsulated inside a UDP datagram payload with a **17-byte** header (`!IIBIHH`, Big-Endian):

| Field | Size | Type | Description |
| :--- | :--- | :--- | :--- |
| `seq_num` | 4 bytes | `uint32` | Packet sequence number (relative to ISN) |
| `ack_num` | 4 bytes | `uint32` | Cumulative ACK (GBN/Stop-and-Wait) or individual ACK (SR) |
| `flags` | 1 byte | `uint8` | Bitmask: `SYN (0x01)`, `ACK (0x02)`, `FIN (0x04)`, `DATA (0x08)`, `META (0x10)`, `PROBE (0x20)`, `SACK (0x40)` |
| `window` | 4 bytes | `uint32` | Receiver advertised window (`rwnd`) in bytes |
| `payload_len` | 2 bytes | `uint16` | Payload length in bytes (`0` for control packets, max `MSS = 1000`) |
| `checksum` | 2 bytes | `uint16` | 16-bit Internet Checksum over entire header + payload |

---

## Prerequisites & Setup

* **Python 3.10+**
* **Matplotlib** (for congestion charts and live dashboard)

```bash
pip install matplotlib
```

Generate the 512 KB binary test file (`sample.bin`):

```bash
python utils.py
```

---

## How to Run

Open **two separate terminals** in the project directory:

### 1. Start the Receiver (Terminal 1)
Standard mode:
```bash
python receiver.py
```
Flow Control (`B1`) demo mode with a small buffer and slow reader:
```bash
python receiver.py --buffer-size 4096 --slow-reader 150
```

### 2. Start the Sender (Terminal 2)
```bash
python sender.py
```

### Available Sender Commands
```text
send <file> <mode> <loss> <corrupt> <delay_ms> <reorder>
plot
compare_cc <file> <loss> <delay_ms>
dashboard <on|off>
exit
```
* **Supported modes:** `raw`, `stop_and_wait`, `gbn`, `sr`
* **Example:**
  ```text
  send sample.bin gbn 0.05 0 15 0
  plot
  compare_cc sample.bin 0.03 20
  ```

---

## Visual Results

### TCP Reno Congestion Control (`cwnd_plot.png`)
Demonstrates Slow Start (`cwnd` doubling up to `ssthresh = 16 MSS`), linear Congestion Avoidance, Fast Recovery on 3 Duplicate ACKs, and reset to `1 MSS` on Timeout:

![TCP Reno Congestion Control](cwnd_plot.png)

### TCP Reno vs. TCP Tahoe Comparison (`tahoe_vs_reno.png`)
Side-by-side comparison under identical loss and delay conditions, highlighting Reno's faster recovery compared to Tahoe's drop to `1 MSS` on 3 Duplicate ACKs:

![TCP Reno vs TCP Tahoe](tahoe_vs_reno.png)

---

## Experimental Notes & Limitations
* **Loopback Timing Granularity:** On localhost (`127.0.0.1`), OS timer resolution limits sub-millisecond precision; a minimum `RTO` floor of `25 ms` is enforced to prevent premature timeouts.
* **Single-Session Receiver:** The receiver handles one active transfer session at a time and resets cleanly for subsequent transfers.
* **Simulated Channel:** All packet faults are injected in user space prior to `sendto()` to deterministically evaluate protocol behavior.