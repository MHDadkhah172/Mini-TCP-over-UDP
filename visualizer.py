import matplotlib.pyplot as plt


class LiveDashboard:
    """Dummy live dashboard to keep compatibility with sender.py."""
    def __init__(self, *args, **kwargs):
        pass

    def start(self, *args, **kwargs):
        pass

    def update(self, *args, **kwargs):
        pass

    def stop(self, *args, **kwargs):
        pass

    def finish(self, *args, **kwargs):
        pass

    def close(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        # Ignore any other method called by sender.py without error
        return lambda *args, **kwargs: None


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

    # Wide figure so peaks and events are clearly visible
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

    # Wide figure for clear comparison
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