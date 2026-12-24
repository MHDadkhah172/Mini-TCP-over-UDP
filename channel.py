import random
import socket
import threading
import time
from typing import Callable, Optional


class UnreliableChannel:
    """
    Simulates an unreliable network channel over UDP.
    Supports packet loss, bit corruption, delay, and reordering
    without blocking the sender window.
    """

    def __init__(
        self,
        loss: float = 0.0,
        corrupt: float = 0.0,
        delay_ms: float = 0.0,
        reorder: float = 0.0,
        log_fn: Optional[Callable[[str], None]] = None,
        seed: Optional[int] = None,
    ):
        self.loss = loss
        self.corrupt = corrupt
        self.delay_s = max(0.0, delay_ms) / 1000.0
        self.reorder = reorder
        self.log_fn = log_fn
        self.rng = random.Random(seed)

        self._lock = threading.Lock()
        self._pending_timers: list[threading.Timer] = []
        self._held_packet: Optional[tuple[socket.socket, bytes, tuple[str, int], Optional[int]]] = None
        self._reorder_timer: Optional[threading.Timer] = None

    def _log(self, msg: str):
        if self.log_fn:
            self.log_fn(msg)

    def _corrupt_bytes(self, raw: bytes) -> bytes:
        """Flip one random bit in the packet bytes (after checksum calculation)."""
        buf = bytearray(raw)
        if len(buf) == 0:
            return raw
        byte_idx = self.rng.randrange(len(buf))
        bit_idx = self.rng.randrange(8)
        buf[byte_idx] ^= 1 << bit_idx
        return bytes(buf)

    def _schedule_send(
        self,
        sock: socket.socket,
        raw: bytes,
        addr: tuple[str, int],
        extra_delay_s: float = 0.0,
    ):
        """Send immediately or schedule non-blocking delayed delivery."""
        total_delay = self.delay_s + extra_delay_s

        def _do_send():
            try:
                sock.sendto(raw, addr)
            except OSError:
                # Socket may already be closed during shutdown
                pass

        if total_delay <= 0.0:
            _do_send()
            return

        timer = threading.Timer(total_delay, _do_send)
        timer.daemon = True
        with self._lock:
            self._pending_timers = [t for t in self._pending_timers if t.is_alive()]
            self._pending_timers.append(timer)
        timer.start()

    def _release_held(self, extra_delay_s: float = 0.0):
        """Release a packet held for reordering."""
        with self._lock:
            item = self._held_packet
            self._held_packet = None
            if self._reorder_timer:
                self._reorder_timer.cancel()
                self._reorder_timer = None

        if item is not None:
            sock, raw, addr, _ = item
            self._schedule_send(sock, raw, addr, extra_delay_s=extra_delay_s)

    def send(
        self,
        sock: socket.socket,
        raw: bytes,
        addr: tuple[str, int],
        seq_label: Optional[int] = None,
        is_data: bool = True,
        raw_mode: bool = False,
    ):
        """
        Send a packet through the simulated channel.
        Faults (loss, corruption, reorder) apply to DATA packets only.
        Delay applies to all packets passing through the channel.
        """
        if not is_data:
            self._schedule_send(sock, raw, addr)
            return

        seq_text = f"Seq #{seq_label}" if seq_label is not None else "packet"

        # 1. Simulate packet loss
        if self.loss > 0.0 and self.rng.random() < self.loss:
            if raw_mode:
                self._log(f"[LOSS] {seq_text} dropped by channel (raw UDP: no retransmission)")
            else:
                self._log(f"[LOSS] {seq_text} dropped by channel")
            return

        # 2. Simulate bit corruption
        if self.corrupt > 0.0 and self.rng.random() < self.corrupt:
            raw = self._corrupt_bytes(raw)
            self._log(f"[CORRUPT] {seq_text} bit flipped by channel")

        # 3. Simulate reordering (hold this packet until the next one arrives or timeout)
        if self.reorder > 0.0 and self.rng.random() < self.reorder:
            with self._lock:
                already_holding = self._held_packet is not None
            if not already_holding:
                max_hold_s = max(0.03, self.delay_s + 0.02)
                with self._lock:
                    self._held_packet = (sock, raw, addr, seq_label)
                    self._reorder_timer = threading.Timer(max_hold_s, self._release_held)
                    self._reorder_timer.daemon = True
                    self._reorder_timer.start()
                return

        # Send current packet now
        self._schedule_send(sock, raw, addr)

        # If a previous packet was held for reordering, release it right behind this one
        with self._lock:
            held_item = self._held_packet
        if held_item is not None:
            held_seq = held_item[3]
            held_text = f"Seq #{held_seq}" if held_seq is not None else "packet"
            self._log(f"[REORDER] {held_text} delayed behind {seq_text}")
            self._release_held(extra_delay_s=0.005)

    def flush(self, timeout_s: float = 1.0):
        """Wait for any held or delayed packets to be sent before closing."""
        self._release_held()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                alive = [t for t in self._pending_timers if t.is_alive()]
                self._pending_timers = alive
            if not alive:
                break
            time.sleep(0.01)