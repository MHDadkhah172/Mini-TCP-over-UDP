import time
import matplotlib
matplotlib.use("TkAgg")
import matplotlib.pyplot as plt


class LiveDashboard:
    """Real-time matplotlib dashboard for cwnd, ssthresh, and throughput (B4)."""

    def __init__(self, update_interval: float = 0.3):
        self.enabled = False
        self.update_interval = update_interval
        self._last_draw = 0.0

        self.times = []
        self.cwnds = []
        self.ssthreshs = []
        self.tputs = []

        self.fig = None
        self.ax1 = None
        self.ax2 = None
        self.line_cwnd = None
        self.line_ssthresh = None
        self.line_tput = None

    def start(self):
        if not self.enabled:
            return

        self.times.clear()
        self.cwnds.clear()
        self.ssthreshs.clear()
        self.tputs.clear()
        self._last_draw = 0.0

        plt.ion()
        self.fig, (self.ax1, self.ax2) = plt.subplots(2, 1, figsize=(10, 6), sharex=True)
        self.fig.canvas.manager.set_window_title("Mini-TCP Live Dashboard (B4)")

        (self.line_cwnd,) = self.ax1.plot([], [], color="#1f77b4", label="cwnd (MSS)", linewidth=1.8)
        (self.line_ssthresh,) = self.ax1.plot([], [], color="#d62728", linestyle="--", label="ssthresh (MSS)", linewidth=1.4)
        self.ax1.set_ylabel("Window Size (MSS)")
        self.ax1.set_title("Real-Time Congestion Control & Throughput")
        self.ax1.grid(True, linestyle=":", alpha=0.6)
        self.ax1.legend(loc="upper right")

        (self.line_tput,) = self.ax2.plot([], [], color="#2ca02c", label="Throughput (KiB/s)", linewidth=1.8)
        self.ax2.set_xlabel("Time (s)")
        self.ax2.set_ylabel("Throughput (KiB/s)")
        self.ax2.grid(True, linestyle=":", alpha=0.6)
        self.ax2.legend(loc="upper right")

        plt.tight_layout()
        plt.show(block=False)
        plt.pause(0.05)

    def _redraw(self):
        if not self.times or self.fig is None:
            return
        self.line_cwnd.set_data(self.times, self.cwnds)
        self.line_ssthresh.set_data(self.times, self.ssthreshs)
        self.line_tput.set_data(self.times, self.tputs)

        self.ax1.set_xlim(0, max(1.0, self.times[-1] * 1.05))
        self.ax1.set_ylim(0, max(18.0, max(self.cwnds + self.ssthreshs) * 1.15))
        self.ax2.set_ylim(0, max(10.0, max(self.tputs) * 1.15))

        try:
            self.fig.canvas.draw()
            self.fig.canvas.flush_events()
            plt.pause(0.01)
        except Exception:
            pass

    def update(self, elapsed_s: float, cwnd_mss: float, ssthresh_mss: float, tput_kibs: float):
        if not self.enabled or self.fig is None:
            return

        self.times.append(elapsed_s)
        self.cwnds.append(cwnd_mss)
        self.ssthreshs.append(ssthresh_mss)
        self.tputs.append(tput_kibs)

        now = time.monotonic()
        if now - self._last_draw < self.update_interval:
            return
        self._last_draw = now
        self._redraw()

    def close(self):
        if not self.enabled or self.fig is None:
            return
        self._redraw()
        plt.ioff()
        self.fig = None

    def stop(self, *args, **kwargs):
        self.close()

    def finish(self, *args, **kwargs):
        self.close()


def plot_cwnd(
    history: list,
    output_path: str = "cwnd_plot.png",
    title: str = "Mini-TCP Congestion Control (TCP Reno)",
):
    """Plot cwnd_mss, ssthresh_mss, timeouts, and 3 dup ACKs from CwndRecord list."""
    if not history:
        print("No congestion control history to plot.")
        return

    times = [r.elapsed_s for r in history]
    cwnds = [r.cwnd_mss for r in history]
    ssthreshs = [r.ssthresh_mss for r in history]

    dup_ack_t = [r.elapsed_s for r in history if r.event in ("3_dup_ack", "3_dup_ack_tahoe")]
    dup_ack_c = [r.cwnd_mss for r in history if r.event in ("3_dup_ack", "3_dup_ack_tahoe")]

    timeout_t = [r.elapsed_s for r in history if r.event == "timeout"]
    timeout_c = [r.cwnd_mss for r in history if r.event == "timeout"]

    plt.figure(figsize=(18, 5), dpi=180)
    plt.plot(times, cwnds, color="#1f77b4", linewidth=1.2, label="cwnd (MSS)")
    plt.step(times, ssthreshs, where="post", color="#d62728", linestyle="--", linewidth=1.1, label="ssthresh (MSS)")

    if dup_ack_t:
        plt.scatter(dup_ack_t, dup_ack_c, color="#ff7f0e", s=45, zorder=5, label="3 Dup ACKs")
    if timeout_t:
        plt.scatter(timeout_t, timeout_c, color="#9467bd", marker="x", s=24, linewidths=0.9, alpha=0.75, zorder=4, label="Timeout")

    plt.title(title, fontsize=13, fontweight="bold")
    plt.xlabel("Time (s)", fontsize=11)
    plt.ylabel("Window Size (MSS)", fontsize=11)
    plt.grid(True, linestyle=":", alpha=0.6)
    plt.legend(loc="upper right", fontsize=9.5)
    plt.tight_layout()
    plt.savefig(output_path, dpi=180, bbox_inches="tight")
    plt.close()


def plot_tahoe_vs_reno(
    reno_history: list,
    tahoe_history: list,
    output_path: str = "tahoe_vs_reno.png",
):
    """Compare TCP Reno and TCP Tahoe cwnd on the same chart."""
    r_t = [r.elapsed_s for r in reno_history]
    r_c = [r.cwnd_mss for r in reno_history]

    t_t = [r.elapsed_s for r in tahoe_history]
    t_c = [r.cwnd_mss for r in tahoe_history]

    plt.figure(figsize=(18, 5), dpi=180)
    plt.plot(r_t, r_c, color="#1f77b4", linewidth=1.2, alpha=0.9, label="TCP Reno cwnd (MSS)")
    plt.plot(t_t, t_c, color="#d62728", linestyle="--", linewidth=1.1, alpha=0.85, label="TCP Tahoe cwnd (MSS)")

    plt.title("TCP Reno vs TCP Tahoe Congestion Control Comparison", fontsize=13, fontweight="bold")
    plt.xlabel("Time (s)", fontsize=11)
    plt.ylabel("Window Size (MSS)", fontsize=11)
    plt.grid(True, linestyle=":", alpha=0.6)
    plt.legend(loc="upper right", fontsize=9.5)
    plt.tight_layout()
    plt.savefig(output_path, dpi=180, bbox_inches="tight")
    plt.close()