import argparse
import csv
import os
import socket
import time


def run_receiver(mode, listen_ip, port, duration, expected):
    # Create a UDP socket on h15 with a larger buffer for burst reception
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
    sock.bind((listen_ip, port))
    sock.settimeout(1.0)

    received_rows = []
    seen_seqs = set()
    end_time = time.time() + duration

    print(f"[RECEIVER] Listening on {listen_ip}:{port} for {duration}s...")

    while time.time() < end_time:
        try:
            data, _ = sock.recvfrom(2048)
            t_received = time.time()
            text = data.decode("utf-8", errors="ignore")
            parts = text.split(",")

            if len(parts) >= 2:
                seq = int(parts[0])
                t_sent = float(parts[1])

                if seq not in seen_seqs:
                    seen_seqs.add(seq)
                    latency_ms = max(0.0, (t_received - t_sent) * 1000.0)
                    received_rows.append((seq, t_sent, t_received, latency_ms))
        except socket.timeout:
            continue
        except ValueError:
            continue

    sock.close()

    # Save per-packet latency measurements to CSV
    base_dir = os.path.dirname(os.path.abspath(__file__))
    results_dir = os.path.join(base_dir, "results")
    os.makedirs(results_dir, exist_ok=True)
    packets_csv = os.path.join(results_dir, f"{mode}_scapy_packets.csv")
    with open(packets_csv, mode="w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["seq", "t_sent", "t_received", "one_way_latency_ms"])
        for seq, t_sent, t_received, lat in sorted(received_rows):
            writer.writerow([seq, f"{t_sent:.6f}", f"{t_received:.6f}", round(lat, 3)])

    # Calculate PDR and latency summary metrics (Equations 3.4 and 3.5)
    packets_received = len(received_rows)
    packets_lost = max(0, expected - packets_received)
    pdr_percent = (packets_received / float(expected)) * 100.0 if expected > 0 else 0.0

    if packets_received > 0:
        latencies = [row[3] for row in received_rows]
        avg_lat = sum(latencies) / packets_received
        min_lat = min(latencies)
        max_lat = max(latencies)
    else:
        avg_lat = 0.0
        min_lat = 0.0
        max_lat = 0.0

    summary_csv = os.path.join(results_dir, f"{mode}_scapy_summary.csv")
    with open(summary_csv, mode="w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "mode",
            "packets_sent",
            "packets_received",
            "packets_lost",
            "pdr_percent",
            "avg_one_way_latency_ms",
            "min_one_way_latency_ms",
            "max_one_way_latency_ms",
        ])
        writer.writerow([
            mode,
            expected,
            packets_received,
            packets_lost,
            round(pdr_percent, 2),
            round(avg_lat, 3),
            round(min_lat, 3),
            round(max_lat, 3),
        ])

    print(
        f"[RECEIVER DONE] Mode={mode} | Sent={expected} | Received={packets_received} "
        f"| Lost={packets_lost} | PDR={pdr_percent:.2f}% | Avg Latency={avg_lat:.2f} ms"
    )


def run_sender(dst_ip, port, count, interval, iface):
    # Import Scapy only in sender mode so the receiver binds immediately
    from scapy.all import Ether, IP, Raw, UDP, conf

    src_mac = "00:00:00:00:00:02"  # h2 fixed MAC from fattree_topo.py
    dst_mac = "00:00:00:00:00:0f"  # h15 fixed MAC from fattree_topo.py
    src_ip = "10.0.0.2"
    dscp_46_tos = 0xB8             # DSCP 46 (46 << 2 = 184 = 0xb8)
    padding = b"X" * 1300          # Larger payload to create ~3 Mbps priority burst

    print(f"[SENDER] Injecting {count} DSCP 46 priority packets to {dst_ip}:{port}...")

    # Open one persistent Layer 2 socket for fast burst injection
    l2_sock = conf.L2socket(iface=iface)
    try:
        for seq in range(1, count + 1):
            t_sent = time.time()
            payload = f"{seq},{t_sent:.6f},".encode("utf-8") + padding
            pkt = (
                Ether(src=src_mac, dst=dst_mac)
                / IP(src=src_ip, dst=dst_ip, tos=dscp_46_tos)
                / UDP(sport=50000, dport=port)
                / Raw(load=payload)
            )
            l2_sock.send(pkt)
            if interval > 0:
                time.sleep(interval)
    finally:
        l2_sock.close()

    print(f"[SENDER DONE] Finished sending {count} DSCP 46 priority packets.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scapy DSCP 46 Priority Burst Tool")
    parser.add_argument("role", choices=["sender", "receiver"], help="Run as sender (h2) or receiver (h15)")
    parser.add_argument("--mode", default="proposed", help="Experiment mode label (baseline or proposed)")
    parser.add_argument("--ip", default="10.0.0.15", help="Target or listen IP address")
    parser.add_argument("--port", type=int, default=9999, help="UDP port for priority burst")
    parser.add_argument("--count", type=int, default=2000, help="Number of priority packets to send")
    parser.add_argument("--interval", type=float, default=0.003, help="Seconds between sent packets")
    parser.add_argument("--duration", type=int, default=28, help="Seconds for receiver to listen")
    parser.add_argument("--expected", type=int, default=2000, help="Expected packet count for PDR calculation")
    parser.add_argument("--iface", default="h2-eth0", help="Sender network interface")
    args = parser.parse_args()

    if args.role == "receiver":
        run_receiver(args.mode, args.ip, args.port, args.duration, args.expected)
    else:
        run_sender(args.ip, args.port, args.count, args.interval, args.iface)