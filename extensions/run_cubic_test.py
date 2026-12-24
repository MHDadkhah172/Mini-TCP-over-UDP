import os
import random
import sys
import matplotlib.pyplot as plt

# Allow importing modules from the main project folder
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from congestion import CongestionController
from extensions.cubic import CubicCongestionController


def simulate_cc(controller, total_acks=1200, loss_prob=0.01, rtt_s=0.02, seed=42):
    """Run a deterministic simulation with synchronized virtual time."""
    rng = random.Random(seed)
    is_cubic = isinstance(controller, CubicCongestionController)
    sim_time = 0.0

    if is_cubic:
        controller.reset_timer(now=sim_time)
    else:
        controller.reset_timer()

    for _ in range(total_acks):
        # Advance simulated time based on current window size
        sim_time += rtt_s / max(1.0, controller.cwnd / controller.mss)
        prev_len = len(controller.history)

        if rng.random() < loss_prob:
            if rng.random() < 0.7:
                if is_cubic:
                    controller.on_dup_ack(3, now=sim_time)
                    controller.on_new_ack(now=sim_time)
                else:
                    controller.on_dup_ack(3)
                    controller.on_new_ack()
            else:
                if is_cubic:
                    controller.on_timeout(now=sim_time)
                else:
                    controller.on_timeout()
        else:
            if is_cubic:
                controller.on_new_ack(now=sim_time)
            else:
                controller.on_new_ack()

        # Sync elapsed_s for ALL records added in this step
        for rec in controller.history[prev_len:]:
            rec.elapsed_s = sim_time

    return controller.history


def main():
    reno_hist = simulate_cc(CongestionController(algorithm="reno"))
    tahoe_hist = simulate_cc(CongestionController(algorithm="tahoe"))
    cubic_hist = simulate_cc(CubicCongestionController())

    plt.figure(figsize=(20, 5.5), dpi=180)
    plt.plot([r.elapsed_s for r in reno_hist], [r.cwnd_mss for r in reno_hist], color="#1f77b4", linewidth=1.2, alpha=0.9, label="TCP Reno")
    plt.plot([r.elapsed_s for r in tahoe_hist], [r.cwnd_mss for r in tahoe_hist], color="#d62728", linestyle="--", linewidth=1.1, alpha=0.85, label="TCP Tahoe")
    plt.plot([r.elapsed_s for r in cubic_hist], [r.cwnd_mss for r in cubic_hist], color="#2ca02c", linewidth=1.4, alpha=0.95, label="TCP CUBIC")

    plt.title("Congestion Control Comparison: Reno vs Tahoe vs CUBIC", fontsize=13, fontweight="bold")
    plt.xlabel("Simulated Time (s)", fontsize=11)
    plt.ylabel("Window Size (MSS)", fontsize=11)
    plt.grid(True, linestyle=":", alpha=0.6)
    plt.legend(loc="upper right", fontsize=10)
    plt.tight_layout()

    output_file = "cc_comparison.png"
    plt.savefig(output_file, dpi=180, bbox_inches="tight")
    plt.close()
    print(f"Done! Saved comparison chart to {output_file}")


if __name__ == "__main__":
    main()
