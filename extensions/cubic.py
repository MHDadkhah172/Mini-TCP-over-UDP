import os
import sys
import time

# Allow importing modules from the main project folder
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from congestion import CongestionController
from packet import MSS


class CubicCongestionController(CongestionController):
    """TCP CUBIC congestion control using inheritance (RFC 8312 inspired)."""

    def __init__(self, mss: int = MSS, init_ssthresh_mss: int = 16, cubic_c: float = 1.5):
        super().__init__(algorithm="reno", mss=mss, init_ssthresh_mss=init_ssthresh_mss)
        self.algorithm = "cubic"
        self.cubic_c = cubic_c
        self.cubic_beta = 0.7
        self.w_max = 0.0
        self.cubic_k = 0.0
        self.epoch_start = 0.0

    def reset_timer(self, now: float = None):
        super().reset_timer()
        self.epoch_start = time.monotonic() if now is None else now
        self.w_max = 0.0
        self.cubic_k = 0.0

    def _cubic_reset(self, now: float = None):
        if now is None:
            now = time.monotonic()

        cwnd_mss = self.cwnd / self.mss
        # Fast convergence when cwnd drops below previous W_max
        if cwnd_mss < self.w_max:
            self.w_max = cwnd_mss * (1.0 + self.cubic_beta) / 2.0
        else:
            self.w_max = cwnd_mss

        self.ssthresh = float(max(int(self.cwnd * self.cubic_beta), self.mss))
        self.cubic_k = ((self.w_max * (1.0 - self.cubic_beta)) / self.cubic_c) ** (1.0 / 3.0)
        self.epoch_start = now

    def on_new_ack(self, now: float = None):
        if now is None:
            now = time.monotonic()

        if self.state == self.STATE_FAST_RECOVERY:
            self.cwnd = self.ssthresh
            self.state = self.STATE_CONGESTION_AVOIDANCE
            self._record(event="new_ack_exit_fr")
            return

        if self.state == self.STATE_SLOW_START:
            self.cwnd += self.mss
            if self.cwnd >= self.ssthresh:
                self.state = self.STATE_CONGESTION_AVOIDANCE
                if self.epoch_start == 0.0:
                    self.epoch_start = now
            self._record(event="new_ack_ss")
            return

        # CUBIC Congestion Avoidance with TCP-friendly floor
        t = max(0.0, now - self.epoch_start)
        target_mss = self.cubic_c * ((t - self.cubic_k) ** 3) + self.w_max
        cwnd_mss = max(1.0, self.cwnd / self.mss)

        # Standard Reno-equivalent increment (1 MSS per RTT)
        reno_inc = (self.mss * self.mss) / self.cwnd

        if target_mss > cwnd_mss:
            cubic_inc = ((target_mss - cwnd_mss) / cwnd_mss) * self.mss
            self.cwnd += max(cubic_inc, reno_inc)
        else:
            # Never grow slower than Reno (TCP-friendly region)
            self.cwnd += reno_inc
        self._record(event="new_ack_cubic")

    def on_dup_ack(self, dup_count: int, now: float = None) -> bool:
        if dup_count == 3:
            self._cubic_reset(now=now)
            self.cwnd = self.ssthresh + 3 * self.mss
            self.state = self.STATE_FAST_RECOVERY
            self._record(event="3_dup_ack")
            return True
        if dup_count > 3 and self.state == self.STATE_FAST_RECOVERY:
            self.cwnd += self.mss
            self._record(event="dup_ack_fr")
        return False

    def on_timeout(self, now: float = None):
        self._cubic_reset(now=now)
        self.cwnd = float(self.mss)
        self.state = self.STATE_SLOW_START
        self._record(event="timeout")
