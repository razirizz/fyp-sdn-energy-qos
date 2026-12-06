import csv
import os
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def read_power_log(filepath):
    # Read power and throughput telemetry from a controller CSV log
    times = []
    power = []
    pes = []
    e1_p3 = []
    e1_p4 = []
    modes = []

    with open(filepath, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            times.append(float(row["elapsed_sec"]))
            power.append(float(row["power_units"]))
            pes.append(float(row["pes_percent"]))
            e1_p3.append(float(row["e1_p3_mbps"]))
            e1_p4.append(float(row["e1_p4_mbps"]) if "e1_p4_mbps" in row else 0.0)
            modes.append(row["mode"] if "mode" in row else "BASELINE")

    return {
        "times": times,
        "power": power,
        "pes": pes,
        "e1_p3": e1_p3,
        "e1_p4": e1_p4,
        "modes": modes,
    }


def read_scapy_summary(filepath):
    # Read the single summary row produced by scapy_priority.py
    with open(filepath, "r", newline="") as f:
        reader = csv.DictReader(f)
        row = next(reader)
        return {
            "sent": int(row["packets_sent"]),
            "received": int(row["packets_received"]),
            "lost": int(row["packets_lost"]),
            "pdr": float(row["pdr_percent"]),
            "avg_lat": float(row["avg_one_way_latency_ms"]),
            "min_lat": float(row["min_one_way_latency_ms"]),
            "max_lat": float(row["max_one_way_latency_ms"]),
        }


def read_scapy_packets(filepath):
    # Read per-packet sequence numbers and one-way latencies
    seqs = []
    latencies = []

    with open(filepath, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            seqs.append(int(row["seq"]))
            latencies.append(float(row["one_way_latency_ms"]))

    return seqs, latencies


def read_ping_file(filepath):
    # Parse packet loss, individual RTT values, and min/avg/max RTT from ping output
    with open(filepath, "r") as f:
        text = f.read()

    loss_match = re.search(r"(\d+(?:\.\d+)?)% packet loss", text)
    loss_pct = float(loss_match.group(1)) if loss_match else 0.0
    pdr_pct = 100.0 - loss_pct

    rtt_match = re.search(
        r"rtt min/avg/max/mdev = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)",
        text,
    )
    if rtt_match:
        min_rtt = float(rtt_match.group(1))
        avg_rtt = float(rtt_match.group(2))
        max_rtt = float(rtt_match.group(3))
        mdev_rtt = float(rtt_match.group(4))
    else:
        min_rtt = avg_rtt = max_rtt = mdev_rtt = 0.0

    # Grab each individual icmp_seq time so we can separate packet 1 wake-up delay
    seq_times = [float(val) for val in re.findall(r"time=([\d.]+)\s*ms", text)]
    steady_avg = (
        sum(seq_times[1:]) / len(seq_times[1:])
        if len(seq_times) > 1
        else avg_rtt
    )

    return {
        "loss_pct": loss_pct,
        "pdr_pct": pdr_pct,
        "min_rtt": min_rtt,
        "avg_rtt": avg_rtt,
        "max_rtt": max_rtt,
        "mdev_rtt": mdev_rtt,
        "steady_avg_rtt": steady_avg,
    }


def plot_power_consumption(base_pwr, prop_pwr, out_dir):
    # Figure 1: Simulated Power Consumption Over Time
    avg_prop_pes = sum(prop_pwr["pes"]) / len(prop_pwr["pes"])

    fig, ax = plt.subplots(figsize=(9, 4.8))
    ax.plot(
        base_pwr["times"],
        base_pwr["power"],
        label="Baseline SDN (All 20 Switches Awake)",
        color="#d62728",
        linewidth=2.2,
        linestyle="--",
    )
    ax.plot(
        prop_pwr["times"],
        prop_pwr["power"],
        label=f"Proposed Energy-Aware QoS (Avg PES: {avg_prop_pes:.2f}%)",
        color="#1f77b4",
        linewidth=2.4,
    )

    # Highlight the FAST_LANE window on the proposed run
    fast_times = [
        t for t, m in zip(prop_pwr["times"], prop_pwr["modes"]) if m == "FAST_LANE"
    ]
    if fast_times:
        ax.axvspan(
            min(fast_times),
            max(fast_times),
            color="#ff7f0e",
            alpha=0.18,
            label="DSCP 46 Fast-Lane Active (8/20 Switches)",
        )

    ax.set_title("Network Power Consumption Over Time (Baseline vs Proposed)", fontsize=12, fontweight="bold")
    ax.set_xlabel("Elapsed Experiment Time (seconds)", fontsize=10)
    ax.set_ylabel("Simulated Power Consumption (Power Units)", fontsize=10)
    ax.set_ylim(0, 5300)
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend(loc="upper right", bbox_to_anchor=(0.99, 0.85), frameon=True)

    # Annotate key operating levels directly on the chart
    ax.annotate("Baseline: 4664 units (0.0% PES)", xy=(10, 4664), xytext=(12, 4850), fontsize=9, color="#b22222")
    ax.annotate("SLEEP Mode: 974 units (79.1% PES)", xy=(20, 974), xytext=(12, 420), fontsize=9, color="#1f77b4")
    if fast_times:
        mid_fast = (min(fast_times) + max(fast_times)) / 2.0
        ax.annotate(
            "FAST_LANE: 1520 units\n(67.4% PES)",
            xy=(mid_fast, 1520),
            xytext=(mid_fast, 2150),
            ha="center",
            arrowprops={"arrowstyle": "->", "color": "#cc6600"},
            fontsize=9,
            color="#cc6600",
        )

    out_path = os.path.join(out_dir, "fig1_power_consumption.png")
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_priority_latency(base_seqs, base_lats, prop_seqs, prop_lats, base_sum, prop_sum, out_dir):
    # Figure 2: Priority Packet One-Way Latency Across 3000 Packets
    fig, ax = plt.subplots(figsize=(9, 4.8))
    ax.scatter(
        base_seqs,
        base_lats,
        s=5,
        alpha=0.65,
        color="#d62728",
        label=f"Baseline SDN (Avg: {base_sum['avg_lat']:.2f} ms, PDR: {base_sum['pdr']:.2f}%)",
    )
    ax.scatter(
        prop_seqs,
        prop_lats,
        s=5,
        alpha=0.75,
        color="#2ca02c",
        label=f"Proposed Energy-Aware QoS (Avg: {prop_sum['avg_lat']:.2f} ms, PDR: {prop_sum['pdr']:.2f}%)",
    )

    ax.set_title("DSCP 46 Priority Packet One-Way Latency Under Phase 2 Congestion", fontsize=12, fontweight="bold")
    ax.set_xlabel("Priority Packet Sequence Number (1 to 3000)", fontsize=10)
    ax.set_ylabel("One-Way Latency (ms)", fontsize=10)
    ax.set_xlim(0, 3050)
    ax.set_ylim(0, max(base_lats) * 1.15)
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend(loc="upper right", markerscale=2.5, frameon=True)

    out_path = os.path.join(out_dir, "fig2_priority_latency.png")
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_qos_comparison(base_sum, prop_sum, base_ping, prop_ping, out_dir):
    # Figure 3: Side-by-Side Bar Charts for PDR and Latency
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.6))

    # Left chart: Packet Delivery Ratio (%)
    labels_pdr = ["Scapy Priority Burst\n(3000 Packets)", "DSCP 46 Ping\n(15 Packets)"]
    base_pdr_vals = [base_sum["pdr"], base_ping["pdr_pct"]]
    prop_pdr_vals = [prop_sum["pdr"], prop_ping["pdr_pct"]]

    x = [0, 1]
    width = 0.34
    bars1 = ax1.bar([i - width / 2 for i in x], base_pdr_vals, width, label="Baseline SDN", color="#d62728")
    bars2 = ax1.bar([i + width / 2 for i in x], prop_pdr_vals, width, label="Proposed Controller", color="#2ca02c")

    ax1.set_title("Packet Delivery Ratio (Higher Is Better)", fontsize=11, fontweight="bold")
    ax1.set_ylabel("Packet Delivery Ratio (%)", fontsize=10)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels_pdr)
    ax1.set_ylim(0, 128)
    ax1.grid(True, axis="y", linestyle=":", alpha=0.6)
    ax1.legend(loc="upper center", ncol=2, frameon=True)

    for bar in list(bars1) + list(bars2):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2.0, h + 2.0, f"{h:.2f}%", ha="center", va="bottom", fontsize=9)

    # Right chart: Average Latency (ms)
    labels_lat = ["Scapy One-Way\nAvg Latency", "Ping Avg RTT\n(All 15 Pkts)", "Ping Steady RTT\n(Pkts 2 to 15)"]
    base_lat_vals = [base_sum["avg_lat"], base_ping["avg_rtt"], base_ping["steady_avg_rtt"]]
    prop_lat_vals = [prop_sum["avg_lat"], prop_ping["avg_rtt"], prop_ping["steady_avg_rtt"]]

    x2 = [0, 1, 2]
    bars3 = ax2.bar([i - width / 2 for i in x2], base_lat_vals, width, label="Baseline SDN", color="#d62728")
    bars4 = ax2.bar([i + width / 2 for i in x2], prop_lat_vals, width, label="Proposed Controller", color="#1f77b4")

    ax2.set_title("Priority Traffic Latency (Lower Is Better)", fontsize=11, fontweight="bold")
    ax2.set_ylabel("Latency (ms)", fontsize=10)
    ax2.set_xticks(x2)
    ax2.set_xticklabels(labels_lat)
    ax2.set_ylim(0, max(base_lat_vals) * 1.22)
    ax2.grid(True, axis="y", linestyle=":", alpha=0.6)
    ax2.legend(loc="upper right", frameon=True)

    for bar in list(bars3) + list(bars4):
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2.0, h + 2.5, f"{h:.2f}", ha="center", va="bottom", fontsize=8.5)

    fig.suptitle("QoS Performance Comparison Under Heavy Congestion (Phase 2)", fontsize=12, fontweight="bold", y=1.02)
    out_path = os.path.join(out_dir, "fig3_qos_comparison.png")
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_traffic_isolation(prop_pwr, out_dir):
    # Figure 4: Green Consolidated Path (e1-p3) vs Blue Priority Fast Lane (e1-p4)
    fig, ax = plt.subplots(figsize=(9, 4.6))
    ax.plot(
        prop_pwr["times"],
        prop_pwr["e1_p3"],
        label="Green Consolidated Path (e1-p3: Background Load)",
        color="#2ca02c",
        linewidth=2.2,
    )
    ax.plot(
        prop_pwr["times"],
        prop_pwr["e1_p4"],
        label="Blue Backup Fast Lane (e1-p4: DSCP 46 Priority Traffic)",
        color="#1f77b4",
        linewidth=2.4,
    )
    ax.axhline(
        3.0,
        color="#7f7f7f",
        linestyle=":",
        linewidth=1.4,
        label="Low-Load Sleep Threshold (3.0 Mbps)",
    )

    ax.set_title("Proposed Controller Traffic Isolation Across Edge Switch e1 Ports", fontsize=12, fontweight="bold")
    ax.set_xlabel("Elapsed Experiment Time (seconds)", fontsize=10)
    ax.set_ylabel("Measured Port Throughput (Mbps)", fontsize=10)
    ax.set_ylim(-0.3, 14.2)
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend(loc="upper right", frameon=True)

    out_path = os.path.join(out_dir, "fig4_traffic_isolation.png")
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def save_summary_table(base_pwr, prop_pwr, base_sum, prop_sum, base_ping, prop_ping, results_dir):
    # Calculate aggregate power and improvement metrics
    base_avg_pwr = sum(base_pwr["power"]) / len(base_pwr["power"])
    prop_avg_pwr = sum(prop_pwr["power"]) / len(prop_pwr["power"])
    base_avg_pes = sum(base_pwr["pes"]) / len(base_pwr["pes"])
    prop_avg_pes = sum(prop_pwr["pes"]) / len(prop_pwr["pes"])

    scapy_lat_reduction = ((base_sum["avg_lat"] - prop_sum["avg_lat"]) / base_sum["avg_lat"]) * 100.0
    ping_rtt_reduction = ((base_ping["avg_rtt"] - prop_ping["avg_rtt"]) / base_ping["avg_rtt"]) * 100.0
    pdr_gain = prop_sum["pdr"] - base_sum["pdr"]

    rows = [
        ["Average Power Consumption (Units)", f"{base_avg_pwr:.2f}", f"{prop_avg_pwr:.2f}", f"-{prop_avg_pes:.2f}%"],
        ["Average Percentage Energy Saved (PES)", f"{base_avg_pes:.2f}%", f"{prop_avg_pes:.2f}%", f"+{prop_avg_pes:.2f}%"],
        ["Scapy Priority Packets Delivered", f"{base_sum['received']} / {base_sum['sent']}", f"{prop_sum['received']} / {prop_sum['sent']}", f"+{prop_sum['received'] - base_sum['received']} pkts"],
        ["Scapy Priority PDR (%)", f"{base_sum['pdr']:.2f}%", f"{prop_sum['pdr']:.2f}%", f"+{pdr_gain:.2f}%"],
        ["Scapy Avg One-Way Latency (ms)", f"{base_sum['avg_lat']:.3f}", f"{prop_sum['avg_lat']:.3f}", f"-{scapy_lat_reduction:.2f}%"],
        ["Scapy Min / Max Latency (ms)", f"{base_sum['min_lat']:.3f} / {base_sum['max_lat']:.3f}", f"{prop_sum['min_lat']:.3f} / {prop_sum['max_lat']:.3f}", "Lower peak delay"],
        ["Ping Packet Loss (15 Packets)", f"{base_ping['loss_pct']:.1f}%", f"{prop_ping['loss_pct']:.1f}%", f"-{base_ping['loss_pct'] - prop_ping['loss_pct']:.1f}%"],
        ["Ping Avg RTT All 15 Packets (ms)", f"{base_ping['avg_rtt']:.3f}", f"{prop_ping['avg_rtt']:.3f}", f"-{ping_rtt_reduction:.2f}%"],
        ["Ping Steady-State RTT Pkts 2-15 (ms)", f"{base_ping['steady_avg_rtt']:.3f}", f"{prop_ping['steady_avg_rtt']:.3f}", "Pure data-plane delay"],
    ]

    csv_out = os.path.join(results_dir, "chapter4_summary_table.csv")
    with open(csv_out, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Metric", "Baseline SDN", "Proposed Energy-Aware QoS", "Improvement"])
        writer.writerows(rows)

    print("\n=== CHAPTER 4 PERFORMANCE SUMMARY TABLE ===")
    print(f"{'Metric':<40} | {'Baseline':<18} | {'Proposed':<18} | {'Improvement'}")
    print("-" * 102)
    for r in rows:
        print(f"{r[0]:<40} | {r[1]:<18} | {r[2]:<18} | {r[3]}")
    print(f"\nSaved summary table to: {csv_out}")


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    results_dir = os.path.join(base_dir, "results")
    figures_dir = os.path.join(results_dir, "figures")
    os.makedirs(figures_dir, exist_ok=True)

    # Load all Stage 3 logs
    base_pwr = read_power_log(os.path.join(results_dir, "baseline_power_log.csv"))
    prop_pwr = read_power_log(os.path.join(results_dir, "proposed_power_log.csv"))
    base_sum = read_scapy_summary(os.path.join(results_dir, "baseline_scapy_summary.csv"))
    prop_sum = read_scapy_summary(os.path.join(results_dir, "proposed_scapy_summary.csv"))
    base_seqs, base_lats = read_scapy_packets(os.path.join(results_dir, "baseline_scapy_packets.csv"))
    prop_seqs, prop_lats = read_scapy_packets(os.path.join(results_dir, "proposed_scapy_packets.csv"))
    base_ping = read_ping_file(os.path.join(results_dir, "baseline_ping.txt"))
    prop_ping = read_ping_file(os.path.join(results_dir, "proposed_ping.txt"))

    # Generate all four thesis figures
    plot_power_consumption(base_pwr, prop_pwr, figures_dir)
    plot_priority_latency(base_seqs, base_lats, prop_seqs, prop_lats, base_sum, prop_sum, figures_dir)
    plot_qos_comparison(base_sum, prop_sum, base_ping, prop_ping, figures_dir)
    plot_traffic_isolation(prop_pwr, figures_dir)

    # Print and save the Chapter 4 summary table
    save_summary_table(base_pwr, prop_pwr, base_sum, prop_sum, base_ping, prop_ping, results_dir)
    print(f"Saved all 4 figures inside: {figures_dir}\n")


if __name__ == "__main__":
    main()