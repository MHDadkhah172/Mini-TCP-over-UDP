import json
import os
import random
import socket
import time
from typing import Optional

from channel import UnreliableChannel
from congestion import CongestionController, CwndRecord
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
from visualizer import LiveDashboard, plot_cwnd, plot_tahoe_vs_reno


class RTTEstimator:
    """Dynamic RTT and RTO estimator (Jacobson/Karels algorithm)."""

    def __init__(self, initial_rto_s: float = 0.5, min_rto_s: float = 0.025):
        self.est_rtt: Optional[float] = None
        self.dev_rtt: Optional[float] = None
        self.rto: float = initial_rto_s
        self.min_rto: float = min_rto_s

    def update(self, sample_rtt: float):
        """Update EstRTT, DevRTT, and RTO from a non-retransmitted packet sample."""
        if sample_rtt <= 0:
            return
        if self.est_rtt is None:
            self.est_rtt = sample_rtt
            self.dev_rtt = sample_rtt / 2.0
        else:
            old_est = self.est_rtt
            self.est_rtt = 0.875 * self.est_rtt + 0.125 * sample_rtt
            self.dev_rtt = 0.75 * self.dev_rtt + 0.25 * abs(sample_rtt - old_est)
        self.rto = max(self.min_rto, self.est_rtt + 4.0 * self.dev_rtt)


class MiniTCPSender:
    """Interactive Mini-TCP Sender over UDP."""

    def __init__(self, server_host: str = "127.0.0.1", server_port: int = 9000):
        self.server_addr = (server_host, server_port)
        self.last_history: list[CwndRecord] = []
        self.last_algo: str = "reno"
        self.dashboard = LiveDashboard()

    def _print_result_block(
        self,
        mode: str,
        status: str,
        filename: str,
        file_bytes: Optional[int],
        packets_sent: Optional[int],
        retransmissions: int = 0,
        fast_rtx: int = 0,
        timeouts: int = 0,
        completion_time: Optional[float] = None,
        throughput: Optional[float] = None,
        goodput: Optional[float] = None,
        final_est_rtt_ms: Optional[float] = None,
        final_rto_ms: Optional[float] = None,
        integrity: str = "-",
    ):
        file_str = f"{filename} ({file_bytes} bytes)" if file_bytes is not None else filename
        if packets_sent is not None:
            pkts_str = (
                f"{packets_sent} (Retransmissions: {retransmissions}, "
                f"FastRtx: {fast_rtx}, Timeouts: {timeouts})"
            )
        else:
            pkts_str = "-"

        time_str = f"{completion_time:.2f} s" if completion_time is not None else "-"
        tput_str = f"{throughput:.2f} KiB/s" if throughput is not None else "-"
        gput_str = f"{goodput:.2f} KiB/s" if goodput is not None else "-"
        est_str = f"{final_est_rtt_ms:.1f} ms" if final_est_rtt_ms is not None else "-"
        rto_str = f"{final_rto_ms:.1f} ms" if final_rto_ms is not None else "-"

        print(f"Mode            : {mode}")
        print(f"Status          : {status}")
        print(f"File            : {file_str}")
        print(f"Packets Sent    : {pkts_str}")
        print(f"Completion Time : {time_str}")
        print(f"Throughput      : {tput_str} | Goodput: {gput_str}")
        print(f"Final EstRTT    : {est_str} | Final RTO: {rto_str}")
        print(f"Integrity       : {integrity}")

    def _handshake(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        isn: int,
        max_attempts: int = 5,
        timeout_s: float = 0.5,
    ) -> tuple[bool, int, int]:
        """Perform 3-way handshake (SYN -> SYN-ACK -> ACK). Returns (ok, rwnd, timeouts)."""
        syn_pkt = Packet(seq_num=isn, ack_num=0, flags=FLAG_SYN)
        timeouts = 0

        for attempt in range(1, max_attempts + 1):
            channel.send(sock, syn_pkt.pack(), self.server_addr, is_data=False)
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                try:
                    raw, _ = sock.recvfrom(65535)
                except socket.timeout:
                    break
                except OSError:
                    break
                try:
                    pkt, valid = Packet.unpack(raw)
                except ValueError:
                    continue
                if valid and pkt.has_flag(FLAG_SYN) and pkt.has_flag(FLAG_ACK) and pkt.ack_num == isn + 1:
                    ack_pkt = Packet(seq_num=isn + 1, ack_num=pkt.seq_num + 1, flags=FLAG_ACK)
                    channel.send(sock, ack_pkt.pack(), self.server_addr, is_data=False)
                    print("[CONN] SYN -> SYN-ACK -> ACK (ESTABLISHED)")
                    return True, pkt.window, timeouts

            timeouts += 1
            if attempt == 1 or attempt == max_attempts:
                suffix = " -> Aborted." if attempt == max_attempts else ""
                print(f"[CONN] Sending SYN (attempt {attempt}/{max_attempts})... TIMEOUT{suffix}")

        return False, 0, timeouts

    def _send_meta(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        meta_dict: dict,
        seq_num: int,
        max_attempts: int = 5,
        timeout_s: float = 0.5,
    ) -> Optional[Packet]:
        """Reliably exchange a metadata control packet (start or end report)."""
        payload = json.dumps(meta_dict).encode("utf-8")
        pkt = Packet(seq_num=seq_num, ack_num=0, flags=FLAG_META, payload=payload)

        for _ in range(max_attempts):
            channel.send(sock, pkt.pack(), self.server_addr, is_data=False)
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                try:
                    raw, _ = sock.recvfrom(65535)
                except socket.timeout:
                    break
                except OSError:
                    break
                try:
                    resp, valid = Packet.unpack(raw)
                except ValueError:
                    continue
                if valid and resp.has_flag(FLAG_META) and resp.has_flag(FLAG_ACK) and resp.ack_num == seq_num:
                    return resp
        return None

    def _teardown(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        fin_seq: int,
        rto_s: float,
        max_attempts: int = 5,
    ):
        """Perform FIN -> ACK -> FIN -> ACK teardown with TIME_WAIT."""
        fin_pkt = Packet(seq_num=fin_seq, ack_num=0, flags=FLAG_FIN)
        got_fin = False

        for _ in range(max_attempts):
            channel.send(sock, fin_pkt.pack(), self.server_addr, is_data=False)
            deadline = time.monotonic() + max(0.3, rto_s)
            while time.monotonic() < deadline:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                try:
                    raw, _ = sock.recvfrom(65535)
                except socket.timeout:
                    break
                except OSError:
                    break
                try:
                    pkt, valid = Packet.unpack(raw)
                except ValueError:
                    continue
                if valid and pkt.has_flag(FLAG_FIN):
                    final_ack = Packet(seq_num=fin_seq + 1, ack_num=pkt.seq_num + 1, flags=FLAG_ACK)
                    channel.send(sock, final_ack.pack(), self.server_addr, is_data=False)
                    got_fin = True
                    break
            if got_fin:
                break

        # Brief TIME_WAIT to respond to any duplicate FIN
        time_wait_s = min(0.3, max(0.05, 2.0 * rto_s))
        tw_deadline = time.monotonic() + time_wait_s
        while time.monotonic() < tw_deadline:
            sock.settimeout(max(0.01, tw_deadline - time.monotonic()))
            try:
                raw, _ = sock.recvfrom(65535)
            except socket.timeout:
                break
            except OSError:
                break
            try:
                pkt, valid = Packet.unpack(raw)
            except ValueError:
                continue
            if valid and pkt.has_flag(FLAG_FIN):
                final_ack = Packet(seq_num=fin_seq + 1, ack_num=pkt.seq_num + 1, flags=FLAG_ACK)
                channel.send(sock, final_ack.pack(), self.server_addr, is_data=False)

        print("[CONN] FIN -> ACK -> FIN -> ACK (TIME_WAIT -> CLOSED)")

    def _split_file(self, filepath: str) -> tuple[list[bytes], int, str]:
        """Read file into MSS-sized chunks and compute its size and SHA-256."""
        with open(filepath, "rb") as f:
            data = f.read()
        chunks = [data[i : i + MSS] for i in range(0, len(data), MSS)]
        return chunks, len(data), compute_sha256(filepath)

    def _transfer_raw(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        chunks: list[bytes],
    ) -> tuple[int, int]:
        """Send every chunk once over raw UDP without retransmissions."""
        packets_sent = 0
        total_data_bytes_sent = 0
        for idx, chunk in enumerate(chunks, start=1):
            pkt = Packet(seq_num=idx, ack_num=0, flags=FLAG_DATA, payload=chunk)
            channel.send(sock, pkt.pack(), self.server_addr, seq_label=idx, is_data=True, raw_mode=True)
            packets_sent += 1
            total_data_bytes_sent += len(chunk)
        channel.flush(timeout_s=2.0)
        return packets_sent, total_data_bytes_sent

    def _transfer_stop_and_wait(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        chunks: list[bytes],
        isn: int,
        rtt_est: RTTEstimator,
    ) -> tuple[bool, int, int, int, int]:
        """Stop-and-Wait reliable transfer with dynamic RTO."""
        packets_sent = 0
        retransmissions = 0
        timeouts = 0
        total_bytes_sent = 0
        max_retries = 15

        for idx, chunk in enumerate(chunks, start=1):
            seq_num = isn + idx
            pkt = Packet(seq_num=seq_num, ack_num=0, flags=FLAG_DATA, payload=chunk)
            raw_pkt = pkt.pack()
            retransmitted = False
            acked = False

            for attempt in range(max_retries):
                send_time = time.monotonic()
                channel.send(sock, raw_pkt, self.server_addr, seq_label=idx, is_data=True)
                packets_sent += 1
                total_bytes_sent += len(chunk)
                if attempt > 0:
                    retransmissions += 1

                deadline = send_time + rtt_est.rto
                while time.monotonic() < deadline:
                    sock.settimeout(max(0.005, deadline - time.monotonic()))
                    try:
                        raw, _ = sock.recvfrom(65535)
                    except socket.timeout:
                        break
                    except OSError:
                        break
                    try:
                        resp, valid = Packet.unpack(raw)
                    except ValueError:
                        continue
                    if valid and resp.has_flag(FLAG_ACK) and resp.ack_num >= seq_num + 1:
                        if not retransmitted:
                            rtt_est.update(time.monotonic() - send_time)
                        if retransmitted:
                            print(f"[ACK] Seq #{idx} confirmed")
                        acked = True
                        break

                if acked:
                    break

                timeouts += 1
                retransmitted = True
                print(f"[TIMEOUT] Seq #{idx} (RTO = {rtt_est.rto * 1000:.1f} ms) -> [RETRANSMIT] Seq #{idx}")

            if not acked:
                return False, packets_sent, retransmissions, timeouts, total_bytes_sent

        return True, packets_sent, retransmissions, timeouts, total_bytes_sent

    def _transfer_gbn(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        chunks: list[bytes],
        isn: int,
        rtt_est: RTTEstimator,
        cc: CongestionController,
        initial_rwnd: int,
        start_time: float,
    ) -> tuple[bool, int, int, int, int, int]:
        """Go-Back-N pipelined transfer with Fast Retransmit, TCP Reno/Tahoe, and Flow Control (B1)."""
        total = len(chunks)
        send_base = 1
        next_seq = 1

        packets_sent = 0
        retransmissions = 0
        fast_rtx = 0
        timeouts = 0
        total_bytes_sent = 0

        send_times: dict[int, float] = {}
        retransmitted_set: set[int] = set()
        timer_start: Optional[float] = None
        dup_ack_count = 0
        last_ack_rel = 1
        rwnd = initial_rwnd
        flow_paused = False
        last_probe_time = 0.0
        consecutive_timeouts = 0
        max_consecutive_timeouts = 15

        cc.reset_timer()
        self.dashboard.start()

        while send_base <= total:
            # Handle Flow Control pause & Zero Window Probe (B1)
            eff_win = cc.effective_window_packets(rwnd)
            if eff_win == 0:
                if not flow_paused:
                    print("[FLOW] Receiver advertised rwnd = 0 -> pausing data transmission")
                    flow_paused = True
                now = time.monotonic()
                if now - last_probe_time >= max(0.15, rtt_est.rto):
                    print("[FLOW] Sending Zero Window Probe...")
                    probe_pkt = Packet(seq_num=isn + send_base, ack_num=0, flags=FLAG_PROBE)
                    channel.send(sock, probe_pkt.pack(), self.server_addr, is_data=False)
                    last_probe_time = now
            else:
                if flow_paused:
                    print(f"[FLOW] Receiver advertised rwnd = {rwnd} -> resuming transmission")
                    flow_paused = False

                # Send new packets within min(cwnd, rwnd)
                while next_seq <= total and (next_seq - send_base) < eff_win:
                    chunk = chunks[next_seq - 1]
                    pkt = Packet(seq_num=isn + next_seq, ack_num=0, flags=FLAG_DATA, payload=chunk)
                    channel.send(sock, pkt.pack(), self.server_addr, seq_label=next_seq, is_data=True)
                    send_times[next_seq] = time.monotonic()
                    packets_sent += 1
                    total_bytes_sent += len(chunk)
                    if send_base == next_seq:
                        timer_start = time.monotonic()
                    next_seq += 1

            # Wait for ACK or timeout
            if timer_start is not None and not flow_paused:
                remaining = rtt_est.rto - (time.monotonic() - timer_start)
            else:
                remaining = 0.05

            if remaining <= 0 and not flow_paused:
                # Timeout on send_base: retransmit entire unacked window
                timeouts += 1
                consecutive_timeouts += 1
                if consecutive_timeouts > max_consecutive_timeouts:
                    self.dashboard.close()
                    return False, packets_sent, retransmissions, fast_rtx, timeouts, total_bytes_sent

                cc.on_timeout()
                dup_ack_count = 0
                win_end = next_seq - 1
                print(
                    f"[TIMEOUT] Seq #{send_base} -> [RETRANSMIT] "
                    f"Window Seq #{send_base}..#{win_end} (cwnd reset to 1 MSS)"
                )
                for seq in range(send_base, next_seq):
                    chunk = chunks[seq - 1]
                    pkt = Packet(seq_num=isn + seq, ack_num=0, flags=FLAG_DATA, payload=chunk)
                    channel.send(sock, pkt.pack(), self.server_addr, seq_label=seq, is_data=True)
                    retransmitted_set.add(seq)
                    packets_sent += 1
                    retransmissions += 1
                    total_bytes_sent += len(chunk)
                timer_start = time.monotonic()
                continue

            sock.settimeout(max(0.005, min(0.05, remaining)))
            try:
                raw, _ = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                continue

            try:
                resp, valid = Packet.unpack(raw)
            except ValueError:
                continue
            if not valid or not resp.has_flag(FLAG_ACK):
                continue

            rwnd = resp.window
            ack_rel = resp.ack_num - isn

            if ack_rel > send_base:
                # New cumulative ACK received
                consecutive_timeouts = 0
                now = time.monotonic()
                # Sample RTT from the newly acknowledged packet if not retransmitted
                acked_seq = ack_rel - 1
                if acked_seq in send_times and acked_seq not in retransmitted_set:
                    rtt_est.update(now - send_times[acked_seq])

                send_base = ack_rel
                last_ack_rel = ack_rel
                dup_ack_count = 0
                cc.on_new_ack()

                if send_base == next_seq:
                    timer_start = None
                else:
                    timer_start = now

                elapsed = max(0.001, now - start_time)
                tput_kibs = (total_bytes_sent / 1024.0) / elapsed
                self.dashboard.update(elapsed, cc.cwnd / MSS, cc.ssthresh / MSS, tput_kibs)

            elif ack_rel == last_ack_rel and send_base <= total and not flow_paused:
                # Duplicate ACK
                dup_ack_count += 1
                trigger_fr = cc.on_dup_ack(dup_ack_count)
                if trigger_fr:
                    fast_rtx += 1
                    chunk = chunks[send_base - 1]
                    pkt = Packet(seq_num=isn + send_base, ack_num=0, flags=FLAG_DATA, payload=chunk)
                    print(
                        f"[FAST_RTX] 3 dup ACKs for Seq #{send_base} -> "
                        f"[RETRANSMIT] Seq #{send_base} (ssthresh=cwnd/2, cwnd=ssthresh+3)"
                    )
                    channel.send(sock, pkt.pack(), self.server_addr, seq_label=send_base, is_data=True)
                    retransmitted_set.add(send_base)
                    packets_sent += 1
                    retransmissions += 1
                    total_bytes_sent += len(chunk)

        self.dashboard.close()
        return True, packets_sent, retransmissions, fast_rtx, timeouts, total_bytes_sent

    def _transfer_sr(
        self,
        sock: socket.socket,
        channel: UnreliableChannel,
        chunks: list[bytes],
        isn: int,
        rtt_est: RTTEstimator,
        cc: CongestionController,
        initial_rwnd: int,
        start_time: float,
    ) -> tuple[bool, int, int, int, int, int]:
        """Selective Repeat transfer (Bonus B2): per-packet timers & individual retransmissions."""
        total = len(chunks)
        send_base = 1
        next_seq = 1

        packets_sent = 0
        retransmissions = 0
        fast_rtx = 0
        timeouts = 0
        total_bytes_sent = 0

        acked_set: set[int] = set()
        packet_timers: dict[int, float] = {}
        retransmitted_set: set[int] = set()
        rwnd = initial_rwnd
        flow_paused = False
        last_probe_time = 0.0
        retry_counts: dict[int, int] = {}
        max_retries_per_pkt = 15

        cc.reset_timer()
        self.dashboard.start()

        while send_base <= total:
            eff_win = cc.effective_window_packets(rwnd)
            if eff_win == 0:
                if not flow_paused:
                    print("[FLOW] Receiver advertised rwnd = 0 -> pausing data transmission")
                    flow_paused = True
                now = time.monotonic()
                if now - last_probe_time >= max(0.15, rtt_est.rto):
                    print("[FLOW] Sending Zero Window Probe...")
                    probe_pkt = Packet(seq_num=isn + send_base, ack_num=0, flags=FLAG_PROBE)
                    channel.send(sock, probe_pkt.pack(), self.server_addr, is_data=False)
                    last_probe_time = now
            else:
                if flow_paused:
                    print(f"[FLOW] Receiver advertised rwnd = {rwnd} -> resuming transmission")
                    flow_paused = False

                while next_seq <= total and (next_seq - send_base) < eff_win:
                    chunk = chunks[next_seq - 1]
                    pkt = Packet(seq_num=isn + next_seq, ack_num=0, flags=FLAG_DATA, payload=chunk)
                    channel.send(sock, pkt.pack(), self.server_addr, seq_label=next_seq, is_data=True)
                    packet_timers[next_seq] = time.monotonic()
                    packets_sent += 1
                    total_bytes_sent += len(chunk)
                    next_seq += 1

            # Check per-packet timeouts (retransmit ONLY the timed-out packet)
            now = time.monotonic()
            if not flow_paused:
                for seq in list(packet_timers.keys()):
                    if seq in acked_set:
                        packet_timers.pop(seq, None)
                        continue
                    if now - packet_timers[seq] >= rtt_est.rto:
                        retry_counts[seq] = retry_counts.get(seq, 0) + 1
                        if retry_counts[seq] > max_retries_per_pkt:
                            self.dashboard.close()
                            return False, packets_sent, retransmissions, fast_rtx, timeouts, total_bytes_sent
                        timeouts += 1
                        cc.on_timeout()
                        print(f"[TIMEOUT] Seq #{seq} -> [RETRANSMIT] Only Seq #{seq}")
                        chunk = chunks[seq - 1]
                        pkt = Packet(seq_num=isn + seq, ack_num=0, flags=FLAG_DATA, payload=chunk)
                        channel.send(sock, pkt.pack(), self.server_addr, seq_label=seq, is_data=True)
                        packet_timers[seq] = time.monotonic()
                        retransmitted_set.add(seq)
                        packets_sent += 1
                        retransmissions += 1
                        total_bytes_sent += len(chunk)

            sock.settimeout(0.01)
            try:
                raw, _ = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                continue

            try:
                resp, valid = Packet.unpack(raw)
            except ValueError:
                continue
            if not valid or not resp.has_flag(FLAG_ACK):
                continue

            rwnd = resp.window
            if resp.has_flag(FLAG_SACK):
                acked_seq = resp.ack_num - isn
                if 1 <= acked_seq <= total and acked_seq not in acked_set:
                    acked_set.add(acked_seq)
                    sent_t = packet_timers.pop(acked_seq, None)
                    if sent_t is not None and acked_seq not in retransmitted_set:
                        rtt_est.update(time.monotonic() - sent_t)
                    cc.on_new_ack()

                    # Advance send_base over all contiguous ACKed packets
                    while send_base in acked_set:
                        send_base += 1

                    elapsed = max(0.001, time.monotonic() - start_time)
                    tput_kibs = (total_bytes_sent / 1024.0) / elapsed
                    self.dashboard.update(elapsed, cc.cwnd / MSS, cc.ssthresh / MSS, tput_kibs)

        self.dashboard.close()
        return True, packets_sent, retransmissions, fast_rtx, timeouts, total_bytes_sent

    def execute_send(
        self,
        filepath: str,
        mode: str,
        loss: float,
        corrupt: float,
        delay_ms: float,
        reorder: float,
        cc_algo: str = "reno",
        seed: Optional[int] = None,
        quiet_result: bool = False,
    ) -> dict:
        """Execute a complete file transfer and return metrics."""
        # Validate inputs before touching the network
        valid_modes = ("raw", "stop_and_wait", "gbn", "sr")
        if (
            mode not in valid_modes
            or not (0.0 <= loss <= 1.0)
            or not (0.0 <= corrupt <= 1.0)
            or not (0.0 <= reorder <= 1.0)
            or delay_ms < 0.0
            or not os.path.isfile(filepath)
        ):
            if not quiet_result:
                self._print_result_block(
                    mode=mode if mode in valid_modes else "-",
                    status="INVALID_INPUT",
                    filename=filepath,
                    file_bytes=None,
                    packets_sent=None,
                )
            return {"status": "INVALID_INPUT"}

        chunks, file_size, local_sha256 = self._split_file(filepath)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        channel = UnreliableChannel(
            loss=loss,
            corrupt=corrupt,
            delay_ms=delay_ms,
            reorder=reorder,
            log_fn=print,
            seed=seed,
        )
        rtt_est = RTTEstimator()
        cc = CongestionController(algorithm=cc_algo)
        isn = random.randint(1000, 100000)

        try:
            initial_rwnd = 65536
            conn_start = time.monotonic()

            if mode != "raw":
                ok, initial_rwnd, syn_timeouts = self._handshake(sock, channel, isn)
                if not ok:
                    elapsed = time.monotonic() - conn_start
                    if not quiet_result:
                        self._print_result_block(
                            mode=mode,
                            status="CONNECTION_ERROR",
                            filename=filepath,
                            file_bytes=file_size,
                            packets_sent=0,
                            timeouts=syn_timeouts,
                            completion_time=elapsed,
                        )
                    return {"status": "CONNECTION_ERROR"}

            # Exchange start metadata
            start_meta = {
                "type": "start",
                "mode": mode,
                "filename": os.path.basename(filepath),
                "file_size": file_size,
                "total_packets": len(chunks),
                "delay_ms": delay_ms,
            }
            meta_resp = self._send_meta(sock, channel, start_meta, seq_num=1)
            if meta_resp is None:
                elapsed = time.monotonic() - conn_start
                if not quiet_result:
                    self._print_result_block(
                        mode=mode,
                        status="CONNECTION_ERROR",
                        filename=filepath,
                        file_bytes=file_size,
                        packets_sent=0,
                        timeouts=5,
                        completion_time=elapsed,
                    )
                return {"status": "CONNECTION_ERROR"}

            # Start data transfer timer (excludes TIME_WAIT)
            transfer_start = time.monotonic()
            retransmissions = 0
            fast_rtx = 0
            timeouts = 0
            ok = True

            if mode == "raw":
                packets_sent, total_bytes_sent = self._transfer_raw(sock, channel, chunks)
            elif mode == "stop_and_wait":
                ok, packets_sent, retransmissions, timeouts, total_bytes_sent = (
                    self._transfer_stop_and_wait(sock, channel, chunks, isn, rtt_est)
                )
            elif mode == "gbn":
                ok, packets_sent, retransmissions, fast_rtx, timeouts, total_bytes_sent = (
                    self._transfer_gbn(
                        sock, channel, chunks, isn, rtt_est, cc, initial_rwnd, transfer_start
                    )
                )
            else:  # sr
                ok, packets_sent, retransmissions, fast_rtx, timeouts, total_bytes_sent = (
                    self._transfer_sr(
                        sock, channel, chunks, isn, rtt_est, cc, initial_rwnd, transfer_start
                    )
                )

            if not ok:
                elapsed = time.monotonic() - transfer_start
                if not quiet_result:
                    self._print_result_block(
                        mode=mode,
                        status="CONNECTION_ERROR",
                        filename=filepath,
                        file_bytes=file_size,
                        packets_sent=packets_sent,
                        retransmissions=retransmissions,
                        fast_rtx=fast_rtx,
                        timeouts=timeouts,
                        completion_time=elapsed,
                    )
                return {"status": "CONNECTION_ERROR"}

            # Request final integrity report from receiver
            end_resp = self._send_meta(sock, channel, {"type": "end"}, seq_num=2)
            transfer_end = time.monotonic()
            completion_time = max(0.001, transfer_end - transfer_start)

            if end_resp is None:
                if not quiet_result:
                    self._print_result_block(
                        mode=mode,
                        status="CONNECTION_ERROR",
                        filename=filepath,
                        file_bytes=file_size,
                        packets_sent=packets_sent,
                        retransmissions=retransmissions,
                        fast_rtx=fast_rtx,
                        timeouts=timeouts,
                        completion_time=completion_time,
                    )
                return {"status": "CONNECTION_ERROR"}

            report = json.loads(end_resp.payload.decode("utf-8"))
            bytes_received = int(report.get("bytes_received", 0))
            remote_sha256 = report.get("sha256", "")
            integrity = "MATCH" if (remote_sha256 == local_sha256 and bytes_received == file_size) else "MISMATCH"

            # Teardown connection for Mini-TCP modes
            if mode != "raw":
                self._teardown(sock, channel, fin_seq=isn + len(chunks) + 1, rto_s=rtt_est.rto)

            throughput = (total_bytes_sent / 1024.0) / completion_time
            goodput = (bytes_received / 1024.0) / completion_time
            est_ms = rtt_est.est_rtt * 1000.0 if rtt_est.est_rtt is not None else None
            rto_ms = rtt_est.rto * 1000.0 if rtt_est.est_rtt is not None else None

            if mode in ("gbn", "sr"):
                self.last_history = list(cc.history)
                self.last_algo = cc_algo

            if not quiet_result:
                self._print_result_block(
                    mode=mode,
                    status="OK",
                    filename=filepath,
                    file_bytes=file_size,
                    packets_sent=packets_sent,
                    retransmissions=retransmissions,
                    fast_rtx=fast_rtx,
                    timeouts=timeouts,
                    completion_time=completion_time,
                    throughput=throughput,
                    goodput=goodput,
                    final_est_rtt_ms=est_ms,
                    final_rto_ms=rto_ms,
                    integrity=integrity,
                )

            return {
                "status": "OK",
                "completion_time": completion_time,
                "throughput": throughput,
                "goodput": goodput,
                "integrity": integrity,
                "history": list(cc.history),
            }
        finally:
            channel.flush(timeout_s=0.5)
            sock.close()

    def handle_compare_cc(self, filepath: str, loss: float, delay_ms: float):
        """Compare TCP Reno vs TCP Tahoe under identical fault conditions (Bonus B3)."""
        seed = 42
        reno_res = self.execute_send(
            filepath=filepath,
            mode="gbn",
            loss=loss,
            corrupt=0.0,
            delay_ms=delay_ms,
            reorder=0.0,
            cc_algo="reno",
            seed=seed,
            quiet_result=True,
        )
        if reno_res.get("status") != "OK":
            print("Comparison failed during TCP Reno run.")
            return

        tahoe_res = self.execute_send(
            filepath=filepath,
            mode="gbn",
            loss=loss,
            corrupt=0.0,
            delay_ms=delay_ms,
            reorder=0.0,
            cc_algo="tahoe",
            seed=seed,
            quiet_result=True,
        )
        if tahoe_res.get("status") != "OK":
            print("Comparison failed during TCP Tahoe run.")
            return

        print(
            f"Reno  -> Completion Time: {reno_res['completion_time']:.2f} s | "
            f"Goodput: {reno_res['goodput']:.2f} KiB/s"
        )
        print(
            f"Tahoe -> Completion Time: {tahoe_res['completion_time']:.2f} s | "
            f"Goodput: {tahoe_res['goodput']:.2f} KiB/s"
        )
        plot_tahoe_vs_reno(reno_res["history"], tahoe_res["history"], "tahoe_vs_reno.png")
        print("Comparison chart saved to tahoe_vs_reno.png")

    def run(self):
        """Main interactive CLI loop."""
        print("Mini-TCP Sender ready.")
        while True:
            try:
                line = input("Enter command: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nBye.")
                break

            if not line:
                continue

            parts = line.split()
            cmd = parts[0].lower()

            if cmd == "exit":
                print("Bye.")
                break

            elif cmd == "plot":
                if not self.last_history:
                    print("No congestion control data to plot yet. Run a gbn/sr transfer first.")
                else:
                    plot_cwnd(self.last_history, "cwnd_plot.png")
                    print("Congestion control chart saved to cwnd_plot.png")

            elif cmd == "dashboard":
                if len(parts) == 2 and parts[1].lower() == "on":
                    self.dashboard.enabled = True
                    print("Real-time dashboard enabled.")
                elif len(parts) == 2 and parts[1].lower() == "off":
                    self.dashboard.enabled = False
                    print("Real-time dashboard disabled.")
                else:
                    print("Usage: dashboard <on|off>")

            elif cmd == "compare_cc":
                if len(parts) != 4:
                    print("Usage: compare_cc <file> <loss> <delay_ms>")
                    continue
                try:
                    filepath = parts[1]
                    loss = float(parts[2])
                    delay_ms = float(parts[3])
                except ValueError:
                    print("Invalid numeric arguments for compare_cc.")
                    continue
                self.handle_compare_cc(filepath, loss, delay_ms)

            elif cmd == "send":
                if len(parts) != 7:
                    self._print_result_block(
                        mode="-",
                        status="INVALID_INPUT",
                        filename=parts[1] if len(parts) > 1 else "-",
                        file_bytes=None,
                        packets_sent=None,
                    )
                    continue
                filepath = parts[1]
                mode = parts[2].lower()
                try:
                    loss = float(parts[3])
                    corrupt = float(parts[4])
                    delay_ms = float(parts[5])
                    reorder = float(parts[6])
                except ValueError:
                    self._print_result_block(
                        mode=mode,
                        status="INVALID_INPUT",
                        filename=filepath,
                        file_bytes=None,
                        packets_sent=None,
                    )
                    continue
                self.execute_send(filepath, mode, loss, corrupt, delay_ms, reorder)

            else:
                print("Unknown command. Valid commands: send, plot, compare_cc, dashboard, exit")


if __name__ == "__main__":
    MiniTCPSender().run()