import argparse
import os
import subprocess
import time

from mininet.link import TCLink
from mininet.log import info, setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController

from fattree_topo import FatTreeTopo


def run_experiment(mode):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    ryu_python = os.path.join(base_dir, "ryu-env", "bin", "python")
    scapy_script = os.path.join(base_dir, "scapy_priority.py")
    results_dir = os.path.join(base_dir, "results")
    os.makedirs(results_dir, exist_ok=True)

    # Build the 4-pod Fat-Tree topology from Stage 1
    topo = FatTreeTopo()
    net = Mininet(
        topo=topo,
        controller=None,
        switch=OVSSwitch,
        link=TCLink,
        autoSetMacs=False,
    )
    net.addController(
        "c0",
        controller=RemoteController,
        ip="127.0.0.1",
        port=6653,
    )

    info(f"\n*** Starting {mode.upper()} 3-Phase Experiment ***\n")
    iperf_srv = None
    net.start()

    try:
        h1 = net.get("h1")
        h2 = net.get("h2")
        h15 = net.get("h15")
        h16 = net.get("h16")

        # Wait 6s so all 20 switches connect and proposed mode enters SLEEP
        info("*** Waiting 6 seconds for switches and initial controller state...\n")
        time.sleep(6)

        # Start iPerf3 server on h16
        iperf_srv = h16.popen("iperf3", "-s")
        time.sleep(1)

        # Warm up ARP and basic path for background hosts (h1 <-> h16)
        h1.cmd("ping -c 1 10.0.0.16")

        # ------------------------------------------------------------------
        # PHASE 1: LOW LOAD (30 seconds) - 2 Mbps TCP background traffic
        # ------------------------------------------------------------------
        info("\n*** [PHASE 1 / 0s-30s] Low Load: h1 -> h16 (2 Mbps TCP) ***\n")
        p1_path = os.path.join(results_dir, f"{mode}_iperf_phase1.json")
        with open(p1_path, "w") as f_p1:
            p1_proc = h1.popen(
                "iperf3", "-c", "10.0.0.16", "-b", "2M", "-t", "30", "-J",
                stdout=f_p1,
                stderr=subprocess.STDOUT,
            )
            p1_proc.wait()

        # ------------------------------------------------------------------
        # PHASE 2: PRIORITY SPIKE (30 seconds) - 25 Mbps UDP + Scapy DSCP 46
        # ------------------------------------------------------------------
        info("\n*** [PHASE 2 / 30s-60s] Priority Spike: Heavy UDP + Scapy DSCP 46 + Ping ***\n")
        p2_path = os.path.join(results_dir, f"{mode}_iperf_phase2.json")
        ping_path = os.path.join(results_dir, f"{mode}_ping.txt")
        recv_log_path = os.path.join(results_dir, f"{mode}_scapy_receiver.log")

        with open(p2_path, "w") as f_p2, open(ping_path, "w") as f_ping, open(recv_log_path, "w") as f_recv:
            # Start heavy 25 Mbps UDP background load to saturate the 10 Mbps green path
            p2_proc = h1.popen(
                "iperf3", "-c", "10.0.0.16", "-u", "-b", "25M", "-l", "1400", "-t", "30", "-J",
                stdout=f_p2,
                stderr=subprocess.STDOUT,
            )

            # Wait 1s then start the Scapy UDP receiver on h15
            time.sleep(1)
            recv_proc = h15.popen(
                ryu_python, scapy_script, "receiver",
                "--mode", mode,
                "--ip", "10.0.0.15",
                "--port", "9999",
                "--duration", "28",
                "--expected", "3000",
                stdout=f_recv,
                stderr=subprocess.STDOUT,
            )

            # Wait 1s so receiver binds and green queue fills, then launch priority burst + ping
            time.sleep(1)
            send_proc = h2.popen(
                ryu_python, scapy_script, "sender",
                "--mode", mode,
                "--ip", "10.0.0.15",
                "--port", "9999",
                "--count", "3000",
                "--interval", "0.001",
                "--iface", "h2-eth0",
            )
            ping_proc = h2.popen(
                "ping", "-Q", "0xb8", "-c", "15", "-i", "1", "10.0.0.15",
                stdout=f_ping,
                stderr=subprocess.STDOUT,
            )

            # Wait for all Phase 2 processes to complete cleanly
            send_proc.wait()
            ping_proc.wait()
            p2_proc.wait()
            recv_proc.wait()

        # ------------------------------------------------------------------
        # PHASE 3: POST-SPIKE RECOVERY (30 seconds) - Return to 2 Mbps TCP
        # ------------------------------------------------------------------
        info("\n*** [PHASE 3 / 60s-90s] Post-Spike Recovery: h1 -> h16 (2 Mbps TCP) ***\n")
        p3_path = os.path.join(results_dir, f"{mode}_iperf_phase3.json")
        with open(p3_path, "w") as f_p3:
            p3_proc = h1.popen(
                "iperf3", "-c", "10.0.0.16", "-b", "2M", "-t", "30", "-J",
                stdout=f_p3,
                stderr=subprocess.STDOUT,
            )
            p3_proc.wait()
    finally:
        # Clean up iPerf3 server and stop Mininet even if interrupted with Ctrl+C
        if iperf_srv is not None:
            iperf_srv.terminate()
        info(f"\n*** Stopping {mode.upper()} Network ***\n")
        net.stop()

    # Print quick summary from the saved Scapy summary CSV
    summary_csv = os.path.join(results_dir, f"{mode}_scapy_summary.csv")
    info(f"\n=== {mode.upper()} EXPERIMENT COMPLETE ===\n")
    if os.path.exists(summary_csv):
        with open(summary_csv, "r") as f_sum:
            info(f_sum.read() + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Automated 3-Phase SDN Experiment Runner")
    parser.add_argument(
        "--mode",
        required=True,
        choices=["baseline", "proposed"],
        help="Match the controller running in Terminal 1 (baseline or proposed)",
    )
    args = parser.parse_args()

    setLogLevel("info")
    run_experiment(args.mode)