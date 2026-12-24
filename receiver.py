import argparse
import json
import os
import socket
import threading
import time
from typing import Optional

from channel import UnreliableChannel
from packet import (
    FLAG_ACK,
    FLAG_DATA,
    FLAG_FIN,
    FLAG_META,
    FLAG_PROBE,
    FLAG_SACK,
    FLAG_SYN,
    MSS,
    Packet,
)
from utils import compute_sha256


class MiniTCPReceiver:
    """
    Mini-TCP Receiver over UDP.
    Supports raw, stop_and_wait, gbn, sr (B2), and dynamic rwnd flow control (B1).
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9000,
        buffer_size: int = 65536,
        slow_reader_ms: float = 0.0,
    ):
        self.host = host
        self.port = port
        self.max_buffer_size = buffer_size
        self.slow_reader_ms = slow_reader_ms

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((self.host, self.port))
        self.sock.settimeout(0.5)

        # Return channel (applies return-path delay only)
        self.return_channel = UnreliableChannel(delay_ms=0.0)

        # Session state
        self._reset_session()

    def _reset_session(self):
        self.client_addr: Optional[tuple[str, int]] = None
        self.isn: int = 0
        self.mode: str = "gbn"
        self.filename: str = "output.bin"
        self.expected_file_size: int = 0
        self.total_packets: int = 0
        self.expected_rel_seq: int = 1

        # Storage for received chunks (rel_seq -> bytes)
        self.received_chunks: dict[int, bytes] = {}
        # Out-of-order buffer for Selective Repeat (B2)
        self.sr_buffer: dict[int, bytes] = {}

        # Flow control buffer simulation (B1)
        self.app_buffer_used: int = 0
        self._buf_lock = threading.Lock()
        self._draining = False

        self.saved_path: Optional[str] = None
        self.final_report: Optional[dict] = None

    def _get_rwnd(self) -> int:
        """Return currently available receive window in bytes."""
        with self._buf_lock:
            return max(0, self.max_buffer_size - self.app_buffer_used)

    def _add_to_app_buffer(self, size: int):
        """Simulate data entering the receiver's limited application buffer."""
        if self.slow_reader_ms <= 0:
            return
        with self._buf_lock:
            self.app_buffer_used = min(self.max_buffer_size, self.app_buffer_used + size)
            if not self._draining:
                self._draining = True
                t = threading.Thread(target=self._drain_buffer_loop, daemon=True)
                t.start()

    def _drain_buffer_loop(self):
        """Slowly drain the simulated application buffer to test rwnd=0 and ZWP (B1)."""
        while True:
            time.sleep(self.slow_reader_ms / 1000.0)
            with self._buf_lock:
                if self.app_buffer_used <= 0:
                    self._draining = False
                    return
                # Drain up to 4 MSS per tick
                drain_amount = min(self.app_buffer_used, 4 * MSS)
                self.app_buffer_used -= drain_amount

    def _send_packet(self, pkt: Packet, addr: tuple[str, int]):
        """Send a control/ACK packet back through the return channel."""
        self.return_channel.send(
            self.sock,
            pkt.pack(),
            addr,
            is_data=False,
        )

    def _finalize_file(self) -> dict:
        """Write received chunks to disk and compute integrity report."""
        if self.final_report is not None:
            return self.final_report

        base_name = os.path.basename(self.filename)
        out_name = f"recv_{base_name}"
        self.saved_path = out_name

        # Write chunks in sequence order without padding missing packets
        ordered_seqs = sorted(self.received_chunks.keys())
        bytes_written = 0
        with open(out_name, "wb") as f:
            for seq in ordered_seqs:
                chunk = self.received_chunks[seq]
                f.write(chunk)
                bytes_written += len(chunk)

        file_hash = compute_sha256(out_name)
        missing = max(0, self.total_packets - len(self.received_chunks))

        if missing > 0:
            print(f"Saved {out_name} ({bytes_written} bytes, missing {missing} packets).")
        else:
            print(f"Saved {out_name} ({bytes_written} bytes).")

        self.final_report = {
            "type": "report",
            "filename": out_name,
            "bytes_received": bytes_written,
            "sha256": file_hash,
            "missing_packets": missing,
        }
        return self.final_report

    def _handle_meta(self, pkt: Packet, addr: tuple[str, int]):
        """Handle session start metadata and end-of-transfer report request."""
        try:
            meta = json.loads(pkt.payload.decode("utf-8"))
        except Exception:
            return

        msg_type = meta.get("type")
        if msg_type == "start":
            # Keep ISN if already established via SYN; otherwise reset for raw mode
            if meta.get("mode") == "raw":
                self._reset_session()
                self.client_addr = addr

            self.mode = meta.get("mode", "gbn")
            self.filename = meta.get("filename", "output.bin")
            self.expected_file_size = int(meta.get("file_size", 0))
            self.total_packets = int(meta.get("total_packets", 0))
            delay_ms = float(meta.get("delay_ms", 0.0))
            self.return_channel = UnreliableChannel(delay_ms=delay_ms)

            # Acknowledge metadata
            ack_pkt = Packet(
                seq_num=0,
                ack_num=pkt.seq_num,
                flags=FLAG_META | FLAG_ACK,
                window=self._get_rwnd(),
            )
            self._send_packet(ack_pkt, addr)

        elif msg_type == "end":
            report = self._finalize_file()
            report_bytes = json.dumps(report).encode("utf-8")
            ack_pkt = Packet(
                seq_num=0,
                ack_num=pkt.seq_num,
                flags=FLAG_META | FLAG_ACK,
                window=self._get_rwnd(),
                payload=report_bytes,
            )
            self._send_packet(ack_pkt, addr)

    def _handle_data(self, pkt: Packet, addr: tuple[str, int]):
        """Process incoming DATA packets according to the active transfer mode."""
        rel_seq = pkt.seq_num - self.isn if self.mode != "raw" else pkt.seq_num

        if self.mode == "raw":
            if rel_seq >= 1 and rel_seq not in self.received_chunks:
                self.received_chunks[rel_seq] = pkt.payload
            return

        # Selective Repeat mode (Bonus B2)
        if self.mode == "sr":
            if rel_seq >= self.expected_rel_seq:
                if rel_seq not in self.received_chunks and rel_seq not in self.sr_buffer:
                    self.sr_buffer[rel_seq] = pkt.payload
                    self._add_to_app_buffer(len(pkt.payload))
                # Deliver contiguous packets in order
                while self.expected_rel_seq in self.sr_buffer:
                    self.received_chunks[self.expected_rel_seq] = self.sr_buffer.pop(
                        self.expected_rel_seq
                    )
                    self.expected_rel_seq += 1

            # Send individual ACK for this specific packet
            sack_pkt = Packet(
                seq_num=0,
                ack_num=pkt.seq_num,
                flags=FLAG_ACK | FLAG_SACK,
                window=self._get_rwnd(),
            )
            self._send_packet(sack_pkt, addr)
            return

        # Stop-and-Wait and Go-Back-N modes (Cumulative ACK)
        if rel_seq == self.expected_rel_seq:
            self.received_chunks[rel_seq] = pkt.payload
            self._add_to_app_buffer(len(pkt.payload))
            self.expected_rel_seq += 1
            ack_pkt = Packet(
                seq_num=0,
                ack_num=self.isn + self.expected_rel_seq,
                flags=FLAG_ACK,
                window=self._get_rwnd(),
            )
            self._send_packet(ack_pkt, addr)
        elif rel_seq < self.expected_rel_seq:
            # Duplicate valid packet: re-ACK without writing twice
            ack_pkt = Packet(
                seq_num=0,
                ack_num=self.isn + self.expected_rel_seq,
                flags=FLAG_ACK,
                window=self._get_rwnd(),
            )
            self._send_packet(ack_pkt, addr)
        else:
            # Out-of-order packet: discard and resend last valid cumulative ACK
            print(
                f"[OUT_OF_ORDER] Expected Seq #{self.expected_rel_seq}, "
                f"got #{rel_seq} -> discarded, resent ACK #{self.expected_rel_seq}."
            )
            ack_pkt = Packet(
                seq_num=0,
                ack_num=self.isn + self.expected_rel_seq,
                flags=FLAG_ACK,
                window=self._get_rwnd(),
            )
            self._send_packet(ack_pkt, addr)

    def run(self):
        """Main receiver loop."""
        print(f"Mini-TCP Receiver ready on port {self.port}.")
        if self.slow_reader_ms > 0:
            print(
                f"[FLOW] Flow control demo enabled "
                f"(buffer={self.max_buffer_size} bytes, drain_delay={self.slow_reader_ms} ms)."
            )

        try:
            while True:
                try:
                    raw, addr = self.sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError:
                    continue

                try:
                    pkt, is_valid = Packet.unpack(raw)
                except ValueError:
                    continue

                if not is_valid:
                    rel_seq = pkt.seq_num - self.isn if self.mode != "raw" else pkt.seq_num
                    print(f"[CKSUM_ERR] Seq #{rel_seq} corrupted -> packet discarded.")
                    continue

                # 1. Connection setup: SYN
                if pkt.has_flag(FLAG_SYN) and not pkt.has_flag(FLAG_ACK):
                    if self.client_addr != addr or pkt.seq_num != self.isn:
                        self._reset_session()
                        self.client_addr = addr
                        self.isn = pkt.seq_num
                    syn_ack = Packet(
                        seq_num=0,
                        ack_num=self.isn + 1,
                        flags=FLAG_SYN | FLAG_ACK,
                        window=self._get_rwnd(),
                    )
                    self._send_packet(syn_ack, addr)
                    continue

                # 2. Metadata / Final report
                if pkt.has_flag(FLAG_META):
                    self._handle_meta(pkt, addr)
                    continue

                # 3. Zero Window Probe (Bonus B1): reply with current rwnd, do not write to file
                if pkt.has_flag(FLAG_PROBE):
                    probe_ack = Packet(
                        seq_num=0,
                        ack_num=self.isn + self.expected_rel_seq,
                        flags=FLAG_ACK,
                        window=self._get_rwnd(),
                    )
                    self._send_packet(probe_ack, addr)
                    continue

                # 4. Connection teardown: FIN
                if pkt.has_flag(FLAG_FIN):
                    # Send ACK and FIN (handles duplicate FINs cleanly too)
                    ack_pkt = Packet(
                        seq_num=0,
                        ack_num=pkt.seq_num + 1,
                        flags=FLAG_ACK,
                        window=self._get_rwnd(),
                    )
                    fin_pkt = Packet(
                        seq_num=0,
                        ack_num=pkt.seq_num + 1,
                        flags=FLAG_FIN,
                        window=self._get_rwnd(),
                    )
                    self._send_packet(ack_pkt, addr)
                    self._send_packet(fin_pkt, addr)
                    continue

                # 5. Data packet
                if pkt.has_flag(FLAG_DATA):
                    self._handle_data(pkt, addr)
                    continue

                # Pure ACK (e.g., final ACK of handshake or teardown) -> no response needed
        except KeyboardInterrupt:
            print("\nReceiver stopped.")
        finally:
            self.sock.close()


def main():
    parser = argparse.ArgumentParser(description="Mini-TCP Receiver over UDP")
    parser.add_argument("--host", default="127.0.0.1", help="Bind IP address")
    parser.add_argument("--port", type=int, default=9000, help="Bind UDP port")
    parser.add_argument(
        "--buffer-size",
        type=int,
        default=65536,
        help="Receive buffer size in bytes (use e.g. 4096 for B1 Flow Control demo)",
    )
    parser.add_argument(
        "--slow-reader",
        type=float,
        default=0.0,
        help="Simulated reader delay in ms (use e.g. 150 for B1 Flow Control demo)",
    )
    args = parser.parse_args()

    receiver = MiniTCPReceiver(
        host=args.host,
        port=args.port,
        buffer_size=args.buffer_size,
        slow_reader_ms=args.slow_reader,
    )
    receiver.run()


if __name__ == "__main__":
    main()