import time
from dataclasses import dataclass
from typing import Optional

from packet import MSS


@dataclass
class CwndRecord:
    """Single snapshot of congestion control state for plotting."""
    elapsed_s: float
    cwnd_mss: float
    ssthresh_mss: float
    state: str
    event: str = ""


class CongestionController:
    """
    Implements TCP Reno and TCP Tahoe congestion control state machines.
    All window sizes are tracked in bytes (MSS = 1000 bytes).
    """

    STATE_SLOW_START = "SLOW_START"
    STATE_CONGESTION_AVOIDANCE = "CONGESTION_AVOIDANCE"
    STATE_FAST_RECOVERY = "FAST_RECOVERY"

    def __init__(
        self,
        algorithm: str = "reno",
        mss: int = MSS,
        init_ssthresh_mss: int = 16,
    ):
        algo = algorithm.lower()
        if algo not in ("reno", "tahoe"):
            raise ValueError(f"Unsupported congestion control algorithm: {algorithm}")

        self.algorithm = algo
        self.mss = mss
        self.cwnd: float = float(mss)
        self.ssthresh: float = float(init_ssthresh_mss * mss)
        self.state: str = self.STATE_SLOW_START

        self._start_time: float = time.monotonic()
        self.history: list[CwndRecord] = []
        self._record(event="init")

    def reset_timer(self):
        """Reset the plot timeline right when data transfer starts."""
        self._start_time = time.monotonic()
        self.history.clear()
        self._record(event="start")

    def _record(self, event: str = ""):
        elapsed = max(0.0, time.monotonic() - self._start_time)
        self.history.append(
            CwndRecord(
                elapsed_s=elapsed,
                cwnd_mss=self.cwnd / self.mss,
                ssthresh_mss=self.ssthresh / self.mss,
                state=self.state,
                event=event,
            )
        )

    @property
    def cwnd_bytes(self) -> int:
        """Current congestion window in bytes (at least 1 MSS)."""
        return max(self.mss, int(self.cwnd))

    @property
    def cwnd_packets(self) -> int:
        """Current congestion window in number of packets (at least 1)."""
        return max(1, int(self.cwnd // self.mss))

    def on_new_ack(self):
        """Update cwnd and state when a new cumulative ACK arrives."""
        if self.state == self.STATE_FAST_RECOVERY:
            # Exit Fast Recovery back to Congestion Avoidance (Reno)
            self.cwnd = self.ssthresh
            self.state = self.STATE_CONGESTION_AVOIDANCE
            self._record(event="new_ack_exit_fr")
            return

        if self.state == self.STATE_SLOW_START:
            # Exponential growth: +1 MSS per new ACK
            self.cwnd += self.mss
            if self.cwnd >= self.ssthresh:
                self.state = self.STATE_CONGESTION_AVOIDANCE
            self._record(event="new_ack_ss")
        else:
            # Congestion Avoidance (AIMD): +MSS^2 / cwnd per new ACK
            self.cwnd += (self.mss * self.mss) / self.cwnd
            self._record(event="new_ack_ca")

    def on_dup_ack(self, dup_count: int) -> bool:
        """
        Handle a duplicate ACK.
        Returns True if Fast Retransmit should be triggered (at dup_count == 3).
        """
        if dup_count == 3:
            self.ssthresh = float(max(int(self.cwnd // 2), self.mss))
            if self.algorithm == "reno":
                # TCP Reno: enter Fast Recovery
                self.cwnd = self.ssthresh + 3 * self.mss
                self.state = self.STATE_FAST_RECOVERY
                self._record(event="3_dup_ack")
            else:
                # TCP Tahoe: drop straight to 1 MSS and Slow Start
                self.cwnd = float(self.mss)
                self.state = self.STATE_SLOW_START
                self._record(event="3_dup_ack_tahoe")
            return True

        if dup_count > 3 and self.state == self.STATE_FAST_RECOVERY:
            # Inflate window for each additional dup ACK in Fast Recovery
            self.cwnd += self.mss
            self._record(event="dup_ack_fr")

        return False

    def on_timeout(self):
        """Handle RTO timeout: halve ssthresh and reset cwnd to 1 MSS."""
        self.ssthresh = float(max(int(self.cwnd // 2), self.mss))
        self.cwnd = float(self.mss)
        self.state = self.STATE_SLOW_START
        self._record(event="timeout")

    def effective_window_packets(self, rwnd_bytes: Optional[int] = None) -> int:
        """
        Compute send window in packets using min(cwnd, rwnd).
        Supports Flow Control (B1) when rwnd_bytes is provided.
        """
        if rwnd_bytes is None:
            return self.cwnd_packets
        if rwnd_bytes <= 0:
            return 0
        eff_bytes = min(self.cwnd_bytes, rwnd_bytes)
        return max(1, eff_bytes // self.mss)