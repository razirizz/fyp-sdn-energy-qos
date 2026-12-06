# Dynamic Energy-Aware Routing and QoS Traffic Control Using Software-Defined Networking

This repository contains the complete Mininet testbed, Ryu OpenFlow 1.3 controllers, automated 3-phase traffic scripts, raw experiment datasets, and Chapter 4 visualization code for my Final Year Project at Universiti Teknologi MARA (UiTM Shah Alam).

The project evaluates an energy-aware Software-Defined Networking (SDN) controller on a 4-pod Fat-Tree data center topology. During low-load intervals, the controller consolidates background traffic onto a single active path and places 15 idle Open vSwitch switches into sleep mode via OpenFlow `OFPPortMod` (`OFPPC_PORT_DOWN`) commands. When high-priority `DSCP 46` traffic arrives under heavy congestion, the controller wakes up a dedicated backup fast lane (`a2`, `c3`, `a8`) on demand, isolates urgent packets from the flooded link, and returns the backup switches to sleep after a 6-second idle cooldown.

## Testbed Architecture and Software Stack

| Component | Specification |
| :--- | :--- |
| **Operating System** | Ubuntu 22.04 LTS (VMware Workstation) |
| **Network Emulator** | Mininet 2.3 with Open vSwitch (OpenFlow 1.3) |
| **SDN Controller** | Ryu 4.34 on Python 3.8 (`ryu-env` virtual environment, TCP port `6653`) |
| **Topology** | 4-pod Fat-Tree (`20` switches: `4` Core, `8` Aggregation, `8` Edge, `16` hosts) |
| **Link Parameters** | `10 Mbps` bandwidth, `1 ms` propagation delay, `100`-packet queue limit (`TCLink`) |
| **Traffic and Analysis Tools** | `iPerf3`, `Scapy`, `Ping`, and `Matplotlib` |

## Repository Structure

| Stage | File or Folder | Description |
| :--- | :--- | :--- |
| **Stage 1** | `fattree_topo.py` | Builds the 4-pod Fat-Tree topology with fixed host IPs (`10.0.0.1` to `10.0.0.16`) and deterministic port numbering |
| **Stage 2A** | `baseline_controller.py` | Standard Ryu SDN controller keeping all `20/20` switches and `48/48` links active (`4664` power units, `0.0%` PES) |
| **Stage 2B** | `energy_qos_controller.py` | Proposed Ryu controller with threshold sleep consolidation (below `3.0 Mbps`), `DSCP 46` fast-lane wake-up, and 6-second cooldown recovery |
| **Stage 3** | `scapy_priority.py` | Layer 2 Scapy `DSCP 46` (`tos=0xb8`) packet injector on `h2` and UDP latency/PDR receiver on `h15` |
| **Stage 3** | `run_experiment.py` | Automated 90-second 3-phase runner covering Phase 1 Low Load (`2 Mbps` TCP), Phase 2 Priority Spike (`25 Mbps` UDP flood + `3,000` Scapy priority packets + `15` priority pings), and Phase 3 Recovery (`2 Mbps` TCP) |
| **Stage 4** | `analyze_results.py` | Parses all CSV and Ping logs in `results/` to generate `chapter4_summary_table.csv` and four 300 DPI thesis charts |
| **Outputs** | `results/` | Raw power logs, `iPerf3` JSON files, Scapy packet logs, Ping logs, summary table, and `results/figures/` |

## How to Run the Experiments

### 1. Run the Baseline SDN Experiment (Terminal 1 and Terminal 2)

Start the baseline controller in Terminal 1:

```bash
cd ~/sdn_project
source ~/sdn_project/ryu-env/bin/activate
ryu-manager baseline_controller.py --ofp-tcp-listen-port 6653
```

Run the automated 3-phase workload in Terminal 2:

```bash
cd ~/sdn_project
sudo mn -c
sudo python3 run_experiment.py --mode baseline
```

Stop Terminal 1 with `Ctrl + C` as soon as Terminal 2 prints `BASELINE EXPERIMENT COMPLETE`, then run `sudo mn -c`.

### 2. Run the Proposed Energy-Aware QoS Experiment

Start the proposed controller in Terminal 1:

```bash
cd ~/sdn_project
source ~/sdn_project/ryu-env/bin/activate
ryu-manager energy_qos_controller.py --ofp-tcp-listen-port 6653
```

Run the exact same 3-phase workload in Terminal 2:

```bash
cd ~/sdn_project
sudo mn -c
sudo python3 run_experiment.py --mode proposed
```

Stop Terminal 1 with `Ctrl + C` once `PROPOSED EXPERIMENT COMPLETE` appears, then clean up Mininet and restore file permissions:

```bash
sudo mn -c
sudo chown -R $USER:$USER ~/sdn_project/results
```

### 3. Generate Chapter 4 Figures and Summary Table

Deactivate `ryu-env` and run the analysis script using system Python with Matplotlib installed:

```bash
deactivate 2>/dev/null || true
cd ~/sdn_project
python3 analyze_results.py
```

## Key Experimental Results

| Performance Metric | Baseline SDN | Proposed Energy-Aware QoS | Improvement |
| :--- | :--- | :--- | :--- |
| **Average Percentage Energy Saved (PES)** | `0.00%` (`4664` units) | `74.67%` (`974` SLEEP, `1520` FAST_LANE) | **+74.67% energy saved** |
| **Scapy Priority Packets Delivered** | `1,664 / 3,000` (`1,336` lost) | `3,000 / 3,000` (`0` lost) | **+1,336 packets saved** |
| **Scapy Priority PDR** | `55.47%` | `100.00%` | **+44.53% reliability gain** |
| **Scapy Avg One-Way Latency** | `118.026 ms` | `7.581 ms` | **93.58% lower latency** |
| **Ping Priority PDR (15 Packets)** | `60.00%` (`40%` loss) | `100.00%` (`0%` loss) | **Zero priority packet loss** |
| **Ping Avg RTT (All 15 Packets)** | `119.543 ms` | `22.499 ms` | **81.18% lower RTT** |
| **Ping Steady-State RTT (Packets 2 to 15)** | `114.388 ms` | `12.864 ms` | **Pure data-plane isolation** |

## Visual Results Preview

### 1. Network Power Consumption Over Time
![Network Power Consumption Over Time](results/figures/fig1_power_consumption.png)

### 2. Priority Packet One-Way Latency Under Congestion
![DSCP 46 Priority Packet One-Way Latency](results/figures/fig2_priority_latency.png)

### 3. QoS Performance Comparison (PDR and Latency)
![QoS Performance Comparison](results/figures/fig3_qos_comparison.png)

### 4. Traffic Isolation Across Edge Switch e1 Ports
![Proposed Controller Traffic Isolation](results/figures/fig4_traffic_isolation.png)

## Author

**Muhammad Fakhurrazi Bin Yahaya** (`@razirizz`)
Bachelor of Computer Science (Hons.) Computer Networking, Universiti Teknologi MARA (UiTM) Shah Alam