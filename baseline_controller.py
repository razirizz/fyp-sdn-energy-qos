# Stage 2A: Baseline SDN Controller
import csv
import os
from operator import attrgetter

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import (
    CONFIG_DISPATCHER,
    DEAD_DISPATCHER,
    MAIN_DISPATCHER,
    set_ev_cls,
)
from ryu.lib import hub
from ryu.lib.packet import arp, ether_types, ethernet, ipv4, packet
from ryu.ofproto import ofproto_v1_3


class BaselineSDNController(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(BaselineSDNController, self).__init__(*args, **kwargs)

        # Store all connected Open vSwitch datapaths (key: dpid)
        self.datapaths = {}

        # Track previous port stats to calculate live link load in Mbps
        self.prev_port_stats = {}
        self.e1_uplink_mbps = 0.0

        # Power model constants from Chapter 3 Section 3.6
        self.total_switches = 20
        self.total_links = 48
        self.e_base = 118
        self.e_link = 48
        self.poll_interval = 2

        # Build static host IP to MAC table (h1 to h16) for ARP Proxy
        self.host_ip_to_mac = {}
        for host_id in range(1, 17):
            ip_addr = f"10.0.0.{host_id}"
            mac_addr = f"00:00:00:00:00:{host_id:02x}"
            self.host_ip_to_mac[ip_addr] = mac_addr

        # Prepare CSV output file for baseline power logging
        base_dir = os.path.dirname(os.path.abspath(__file__))
        results_dir = os.path.join(base_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        self.csv_path = os.path.join(results_dir, "baseline_power_log.csv")
        self._init_csv()
        self.elapsed_sec = 0

        # Start periodic port monitoring thread
        self.monitor_thread = hub.spawn(self._monitor)

    def _init_csv(self):
        with open(self.csv_path, mode="w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "elapsed_sec",
                "active_switches",
                "sleeping_switches",
                "active_links",
                "sleeping_links",
                "power_units",
                "pes_percent",
                "e1_p3_mbps",
            ])

    def _log_baseline_power(self):
        # All 20 switches and 48 links stay awake in the baseline run
        power_units = (
            self.total_switches * self.e_base
            + self.total_links * self.e_link
        )
        pes_percent = 0.0

        with open(self.csv_path, mode="a", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                self.elapsed_sec,
                self.total_switches,
                0,
                self.total_links,
                0,
                power_units,
                pes_percent,
                round(self.e1_uplink_mbps, 3),
            ])

        self.logger.info(
            "[BASELINE t=%ds] Switches=%d/20 | Links=%d/48 | Power=%d | PES=0.0%% | e1-p3=%.2f Mbps",
            self.elapsed_sec,
            self.total_switches,
            self.total_links,
            power_units,
            self.e1_uplink_mbps,
        )

    @set_ev_cls(
        ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER]
    )
    def _state_change_handler(self, ev):
        datapath = ev.datapath
        if ev.state == MAIN_DISPATCHER:
            if datapath.id not in self.datapaths:
                self.datapaths[datapath.id] = datapath
                self.logger.info(
                    "Switch connected: DPID %d (total: %d/20)",
                    datapath.id,
                    len(self.datapaths),
                )
        elif ev.state == DEAD_DISPATCHER:
            if datapath.id in self.datapaths:
                del self.datapaths[datapath.id]
                self.logger.info(
                    "Switch disconnected: DPID %d (total: %d/20)",
                    datapath.id,
                    len(self.datapaths),
                )

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        datapath = ev.msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Install table-miss rule so unknown packets go to the controller
        match = parser.OFPMatch()
        actions = [
            parser.OFPActionOutput(
                ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER
            )
        ]
        self.add_flow(datapath, priority=0, match=match, actions=actions)

    def add_flow(
        self,
        datapath,
        priority,
        match,
        actions,
        buffer_id=None,
        idle_timeout=0,
    ):
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        inst = [
            parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)
        ]
        if buffer_id is not None and buffer_id != ofproto.OFP_NO_BUFFER:
            mod = parser.OFPFlowMod(
                datapath=datapath,
                buffer_id=buffer_id,
                priority=priority,
                idle_timeout=idle_timeout,
                match=match,
                instructions=inst,
            )
        else:
            mod = parser.OFPFlowMod(
                datapath=datapath,
                priority=priority,
                idle_timeout=idle_timeout,
                match=match,
                instructions=inst,
            )
        datapath.send_msg(mod)

    def _get_baseline_out_port(self, dpid, dst_ip):
        # Extract host number (1 to 16) from destination IP 10.0.0.X
        if dst_ip not in self.host_ip_to_mac:
            return None

        host_id = int(dst_ip.split(".")[-1])
        dst_edge_idx = (host_id - 1) // 2  # 0 to 7 (e1 to e8)
        dst_pod = (host_id - 1) // 4       # 0 to 3 (Pod 1 to Pod 4)
        dst_host_port = 1 if (host_id % 2 == 1) else 2

        # Layer 1: Edge switches (DPID 13 to 20)
        if 13 <= dpid <= 20:
            sw_edge_idx = dpid - 13
            if dst_edge_idx == sw_edge_idx:
                return dst_host_port
            # Send all non-local traffic up to the first Agg switch (port 3)
            return 3

        # Layer 2: Aggregation switches (DPID 5 to 12)
        if 5 <= dpid <= 12:
            sw_pod = (dpid - 5) // 2
            if dst_pod == sw_pod:
                # Port 1 goes to first edge in pod, Port 2 goes to second edge
                return 1 if (dst_edge_idx % 2 == 0) else 2
            # Send inter-pod traffic up to Core switch (port 3 -> c1 or c3)
            return 3

        # Layer 3: Core switches (DPID 1 to 4)
        if 1 <= dpid <= 4:
            # Core ports 1 to 4 connect to Pods 1 to 4
            return dst_pod + 1

        return None

    def _handle_arp(self, datapath, in_port, eth, arp_pkt):
        # Only answer ARP requests for known Mininet hosts
        if arp_pkt.opcode != arp.ARP_REQUEST:
            return

        target_ip = arp_pkt.dst_ip
        if target_ip not in self.host_ip_to_mac:
            return

        target_mac = self.host_ip_to_mac[target_ip]
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Build ARP reply directly inside the controller
        reply_pkt = packet.Packet()
        reply_pkt.add_protocol(
            ethernet.ethernet(
                ethertype=ether_types.ETH_TYPE_ARP,
                dst=eth.src,
                src=target_mac,
            )
        )
        reply_pkt.add_protocol(
            arp.arp(
                opcode=arp.ARP_REPLY,
                src_mac=target_mac,
                src_ip=target_ip,
                dst_mac=arp_pkt.src_mac,
                dst_ip=arp_pkt.src_ip,
            )
        )
        reply_pkt.serialize()

        actions = [parser.OFPActionOutput(in_port)]
        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=ofproto.OFPP_CONTROLLER,
            actions=actions,
            data=reply_pkt.data,
        )
        datapath.send_msg(out)

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _packet_in_handler(self, ev):
        msg = ev.msg
        datapath = msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        in_port = msg.match["in_port"]

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)
        if eth is None:
            return

        # Ignore LLDP and IPv6 background noise
        if eth.ethertype in (
            ether_types.ETH_TYPE_LLDP,
            ether_types.ETH_TYPE_IPV6,
        ):
            return

        # Handle ARP requests with our ARP Proxy
        if eth.ethertype == ether_types.ETH_TYPE_ARP:
            arp_pkt = pkt.get_protocol(arp.arp)
            if arp_pkt is not None:
                self._handle_arp(datapath, in_port, eth, arp_pkt)
            return

        # Handle IPv4 traffic using baseline shortest-path routing
        if eth.ethertype == ether_types.ETH_TYPE_IP:
            ip_pkt = pkt.get_protocol(ipv4.ipv4)
            if ip_pkt is None:
                return

            out_port = self._get_baseline_out_port(datapath.id, ip_pkt.dst)
            if out_port is None:
                return

            # Install OpenFlow 1.3 rule on this switch (no DSCP matching in baseline)
            match = parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_IP,
                ipv4_dst=ip_pkt.dst,
            )
            actions = [parser.OFPActionOutput(out_port)]
            self.add_flow(
                datapath,
                priority=10,
                match=match,
                actions=actions,
                idle_timeout=60,
            )

            # Forward the first packet right away
            data = msg.data if msg.buffer_id == ofproto.OFP_NO_BUFFER else None
            out = parser.OFPPacketOut(
                datapath=datapath,
                buffer_id=msg.buffer_id,
                in_port=in_port,
                actions=actions,
                data=data,
            )
            datapath.send_msg(out)

    def _monitor(self):
        while True:
            # Start polling and logging once all 20 switches are connected
            if len(self.datapaths) == self.total_switches:
                e1_dp = self.datapaths.get(13)
                if e1_dp is not None:
                    self._request_port_stats(e1_dp)
                self.elapsed_sec += self.poll_interval
                self._log_baseline_power()
            hub.sleep(self.poll_interval)

    def _request_port_stats(self, datapath):
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        req = parser.OFPPortStatsRequest(datapath, 0, ofproto.OFPP_ANY)
        datapath.send_msg(req)

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def _port_stats_reply_handler(self, ev):
        dpid = ev.msg.datapath.id
        body = ev.msg.body

        for stat in sorted(body, key=attrgetter("port_no")):
            # Skip internal LOCAL switch port
            if stat.port_no == ofproto_v1_3.OFPP_LOCAL:
                continue

            key = (dpid, stat.port_no)
            total_bytes = stat.rx_bytes + stat.tx_bytes
            curr_time = stat.duration_sec + (stat.duration_nsec / 1e9)

            if key in self.prev_port_stats:
                prev_bytes, prev_time = self.prev_port_stats[key]
                dt = curr_time - prev_time
                if dt > 0:
                    mbps = ((total_bytes - prev_bytes) * 8.0) / (dt * 1_000_000.0)
                    # Track e1 port 3 (DPID 13, port 3) live bottleneck load
                    if dpid == 13 and stat.port_no == 3:
                        self.e1_uplink_mbps = max(0.0, mbps)

            self.prev_port_stats[key] = (total_bytes, curr_time)