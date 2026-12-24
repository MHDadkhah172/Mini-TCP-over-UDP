import time
from typing import Optional

import matplotlib
import matplotlib.pyplot as plt

from congestion import CwndRecord


def plot_cwnd(
    history: list[CwndRecord],
    output_path: str = "cwnd_plot.png",
    title: str = "Mini-TCP Congestion Control (TCP Reno)",
):
    """Save the sawtooth cwnd and ssthresh chart to a PNG file (M6)."""
    if not history:
        raise ValueError("No congestion control data available to plot.")

    times = [r.elapsed_s for r in history]
    cwnds = [r.cwnd_mss for r in history]
    ssthreshes = [r.ssthresh_mss for r in history]

    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(times, cwnds, label="cwnd (MSS)", color="#1f77b4", linewidth=2)
    ax.step(
        times,
        ssthreshes,
        where="post",
        label="ssthresh (MSS)",
        color="#d62728",
        linestyle="--",
        linewidth=1.5,
    )

    # Mark 3-dup-ACK and Timeout events on the chart
    dup_t = [r.elapsed_s for r in history if r.event in ("3_dup_ack", "3_dup_ack_tahoe")]
    dup_c = [r.cwnd_mss for r in history if r.event in ("3_dup_ack", "3_dup_ack_tahoe")]
    if dup_t:
        ax.scatter(dup_t, dup_c, color="#ff7f0e", marker="o", s=45, zorder=5, label="3 Dup ACKs")

    to_t = [r.elapsed_s for r in history if r.event == "timeout"]
    to_c = [r.cwnd_mss for r in history if r.event == "timeout"]
    if to_t:
        ax.scatter(to_t, to_c, color="#9467bd", marker="x", s=55, zorder=5, label="Timeout")

    ax.set_title(title)
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Window Size (MSS)")
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend()
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def plot_tahoe_vs_reno(
    reno_history: list[CwndRecord],
    tahoe_history: list[CwndRecord],
    output_path: str = "tahoe_vs_reno.png",
):
    """Save a side-by-side comparison chart of TCP Reno vs TCP Tahoe (B3)."""
    fig, ax = plt.subplots(figsize=(10, 5))

    if reno_history:
        ax.plot(
            [r.elapsed_s for r in reno_history],
            [r.cwnd_mss for r in reno_history],
            label="TCP Reno cwnd (MSS)",
            color="#1f77b4",
            linewidth=2,
        )
    if tahoe_history:
        ax.plot(
            [r.elapsed_s for r in tahoe_history],
            [r.cwnd_mss for r in tahoe_history],
            label="TCP Tahoe cwnd (MSS)",
            color="#d62728",
            linestyle="--",
            linewidth=2,
        )

    ax.set_title("TCP Reno vs TCP Tahoe Congestion Control Comparison")
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("cwnd (MSS)")
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend()
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


class LiveDashboard:
    """
    Real-time matplotlib dashboard showing cwnd, ssthresh, and throughput
    during file transfer (Bonus B4).
    """

    def __init__(self, update_interval_s: float = 0.15):
        self.update_interval_s = update_interval_s
        self.enabled = False
        self._last_draw = 0.0

        self._times: list[float] = []
        self._cwnds: list[float] = []
        self._ssthreshes: list[float] = []
        self._throughputs: list[float] = []

        self._fig: Optional[plt.Figure] = None
        self._ax_cwnd = None
        self._ax_tput = None
        self._line_cwnd = None
        self._line_ssthresh = None
        self._line_tput = None

    def start(self):
        """Initialize the interactive dashboard window."""
        if not self.enabled:
            return
        self._times.clear()
        self._cwnds.clear()
        self._ssthreshes.clear()
        self._throughputs.clear()
        self._last_draw = 0.0

        plt.ion()
        self._fig, (self._ax_cwnd, self._ax_tput) = plt.subplots(2, 1, figsize=(9, 6))
        self._fig.suptitle("Mini-TCP Real-Time Dashboard")

        (self._line_cwnd,) = self._ax_cwnd.plot([], [], label="cwnd (MSS)", color="#1f77b4", linewidth=2)
        (self._line_ssthresh,) = self._ax_cwnd.plot(
            [], [], label="ssthresh (MSS)", color="#d62728", linestyle="--"
        )
        self._ax_cwnd.set_ylabel("Window (MSS)")
        self._ax_cwnd.grid(True, linestyle=":", alpha=0.6)
        self._ax_cwnd.legend(loc="upper left")

        (self._line_tput,) = self._ax_tput.plot([], [], label="Throughput (KiB/s)", color="#2ca02c", linewidth=2)
        self._ax_tput.set_xlabel("Time (s)")
        self._ax_tput.set_ylabel("Throughput (KiB/s)")
        self._ax_tput.grid(True, linestyle=":", alpha=0.6)
        self._ax_tput.legend(loc="upper left")

        self._fig.tight_layout()
        plt.show(block=False)
        plt.pause(0.01)

    def update(self, elapsed_s: float, cwnd_mss: float, ssthresh_mss: float, throughput_kibs: float):
        """Push a new data point and refresh the window periodically."""
        if not self.enabled or self._fig is None:
            return

        self._times.append(elapsed_s)
        self._cwnds.append(cwnd_mss)
        self._ssthreshes.append(ssthresh_mss)
        self._throughputs.append(throughput_kibs)

        now = time.monotonic()
        if now - self._last_draw < self.update_interval_s:
            return
        self._last_draw = now

        try:
            self._line_cwnd.set_data(self._times, self._cwnds)
            self._line_ssthresh.set_data(self._times, self._ssthreshes)
            self._ax_cwnd.relim()
            self._ax_cwnd.autoscale_view()

            self._line_tput.set_data(self._times, self._throughputs)
            self._ax_tput.relim()
            self._ax_tput.autoscale_view()

            self._fig.canvas.draw_idle()
            self._fig.canvas.flush_events()
        except Exception:
            # Ignore GUI close errors if the user closes the window early
            pass

    def close(self):
        """Finalize and close the interactive dashboard."""
        if self._fig is not None:
            try:
                plt.ioff()
                plt.close(self._fig)
            except Exception:
                pass
            self._fig = None
