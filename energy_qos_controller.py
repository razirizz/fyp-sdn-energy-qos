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


class EnergyQoSSDNController(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(EnergyQoSSDNController, self).__init__(*args, **kwargs)

        # Connected Open vSwitch datapaths and their port MAC addresses
        self.datapaths = {}
        self.port_hw_addrs = {}

        # Port telemetry tracking
        self.prev_port_stats = {}
        self.e1_p3_mbps = 0.0
        self.e1_p4_mbps = 0.0

        # Power model constants from Chapter 3 Section 3.6
        self.total_switches = 20
        self.total_links = 48
        self.e_base = 118
        self.e_link = 48
        self.full_power = (
            self.total_switches * self.e_base
            + self.total_links * self.e_link
        )

        # Control thresholds and cooldown settings
        self.poll_interval = 2
        self.low_load_threshold_mbps = 3.0
        self.sleep_trigger_polls = 2
        self.fast_lane_cooldown_polls = 3
        self.priority_dscp = 46

        # State flags for Sleep Mode and QoS Fast-Lane
        self.sleep_mode_active = False
        self.fast_lane_active = False
        self.low_load_polls = 0
        self.fast_lane_idle_polls = 0
        self.fast_lane_saw_traffic = False

        # Green active path ports that stay awake during Sleep Mode
        # Switches: e1(13), a1(5), c1(1), a7(11), e8(20)
        self.green_active_ports = {
            (13, 1), (13, 2), (13, 3),  # e1 -> h1, h2, a1
            (5, 1), (5, 3),             # a1 -> e1, c1
            (1, 1), (1, 4),             # c1 -> a1, a7
            (11, 2), (11, 3),           # a7 -> e8, c1
            (20, 1), (20, 2), (20, 3),  # e8 -> h15, h16, a7
        }

        # Blue backup path ports woken up for DSCP 46 fast lane
        # Extra switches: a2(6), c3(3), a8(12)
        self.fast_lane_ports = [
            (13, 4), (6, 1),            # e1 <-> a2
            (6, 3), (3, 1),             # a2 <-> c3
            (3, 4), (12, 3),            # c3 <-> a8
            (12, 2), (20, 4),           # a8 <-> e8
        ]

        # Exact hop-by-hop ports for the blue fast lane
        self.fast_lane_forward_ports = {
            13: 4,  # e1 -> a2
            6: 3,   # a2 -> c3
            3: 4,   # c3 -> a8
            12: 2,  # a8 -> e8
            20: 1,  # e8 -> h15
        }
        self.fast_lane_reverse_ports = {
            20: 4,  # e8 -> a8
            12: 3,  # a8 -> c3
            3: 1,   # c3 -> a2
            6: 1,   # a2 -> e1
            13: 2,  # e1 -> h2
        }

        # Static host IP to MAC table (h1 to h16) for ARP Proxy
        self.host_ip_to_mac = {}
        for host_id in range(1, 17):
            ip_addr = f"10.0.0.{host_id}"
            mac_addr = f"00:00:00:00:00:{host_id:02x}"
            self.host_ip_to_mac[ip_addr] = mac_addr

        # Prepare CSV output file for proposed controller logging
        base_dir = os.path.dirname(os.path.abspath(__file__))
        results_dir = os.path.join(base_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        self.csv_path = os.path.join(results_dir, "proposed_power_log.csv")
        self._init_csv()
        self.elapsed_sec = 0

        # Start periodic port monitoring thread
        self.monitor_thread = hub.spawn(self._monitor)

    def _init_csv(self):
        with open(self.csv_path, mode="w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "elapsed_sec",
                "mode",
                "active_switches",
                "sleeping_switches",
                "active_links",
                "sleeping_links",
                "power_units",
                "pes_percent",
                "e1_p3_mbps",
                "e1_p4_mbps",
            ])

    def _get_power_state(self):
        if not self.sleep_mode_active:
            mode = "ALL_AWAKE"
            active_sw = 20
            active_links = 48
        elif self.fast_lane_active:
            mode = "FAST_LANE"
            active_sw = 8
            active_links = 12
        else:
            mode = "SLEEP"
            active_sw = 5
            active_links = 8

        power_units = active_sw * self.e_base + active_links * self.e_link
        pes_percent = ((self.full_power - power_units) / self.full_power) * 100.0
        return mode, active_sw, active_links, power_units, pes_percent

    def _log_proposed_power(self):
        mode, active_sw, active_links, power_units, pes = self._get_power_state()
        sleep_sw = self.total_switches - active_sw
        sleep_links = self.total_links - active_links

        with open(self.csv_path, mode="a", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                self.elapsed_sec,
                mode,
                active_sw,
                sleep_sw,
                active_links,
                sleep_links,
                power_units,
                round(pes, 2),
                round(self.e1_p3_mbps, 3),
                round(self.e1_p4_mbps, 3),
            ])

        self.logger.info(
            "[PROPOSED t=%ds] MODE=%s | Switches=%d/20 | Links=%d/48 | Power=%d | PES=%.1f%% | e1-p3=%.2f Mbps | e1-p4=%.2f Mbps",
            self.elapsed_sec,
            mode,
            active_sw,
            active_links,
            power_units,
            pes,
            self.e1_p3_mbps,
            self.e1_p4_mbps,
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

        # Request port descriptions so we save every port's MAC address for OFPPortMod
        desc_req = parser.OFPPortDescStatsRequest(datapath, 0)
        datapath.send_msg(desc_req)

        # Install table-miss rule so unknown packets go to the controller
        match = parser.OFPMatch()
        actions = [
            parser.OFPActionOutput(
                ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER
            )
        ]
        self.add_flow(datapath, priority=0, match=match, actions=actions)

        # Install priority trap rule on shared edge switches e1 (13) and e8 (20)
        # Any DSCP 46 packet beats normal priority=10 rules and wakes the fast lane
        if datapath.id in (13, 20):
            trap_match = parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_IP,
                ip_dscp=self.priority_dscp,
            )
            self.add_flow(
                datapath,
                priority=15,
                match=trap_match,
                actions=actions,
                cookie=15,
            )

    @set_ev_cls(ofp_event.EventOFPPortDescStatsReply, MAIN_DISPATCHER)
    def _port_desc_stats_reply_handler(self, ev):
        dpid = ev.msg.datapath.id
        for port in ev.msg.body:
            if port.port_no == ofproto_v1_3.OFPP_LOCAL:
                continue
            self.port_hw_addrs[(dpid, port.port_no)] = port.hw_addr

    def add_flow(
        self,
        datapath,
        priority,
        match,
        actions,
        buffer_id=None,
        idle_timeout=0,
        cookie=0,
    ):
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        inst = [
            parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)
        ]
        if buffer_id is not None and buffer_id != ofproto.OFP_NO_BUFFER:
            mod = parser.OFPFlowMod(
                datapath=datapath,
                cookie=cookie,
                buffer_id=buffer_id,
                priority=priority,
                idle_timeout=idle_timeout,
                match=match,
                instructions=inst,
            )
        else:
            mod = parser.OFPFlowMod(
                datapath=datapath,
                cookie=cookie,
                priority=priority,
                idle_timeout=idle_timeout,
                match=match,
                instructions=inst,
            )
        datapath.send_msg(mod)

    def _delete_fast_lane_flows(self):
        # Delete only cookie=20 fast-lane rules, leaving priority=15 trap rules intact
        for dpid in (13, 6, 3, 12, 20):
            dp = self.datapaths.get(dpid)
            if dp is None:
                continue
            ofproto = dp.ofproto
            parser = dp.ofproto_parser
            mod = parser.OFPFlowMod(
                datapath=dp,
                cookie=20,
                cookie_mask=0xFFFFFFFFFFFFFFFF,
                table_id=0,
                command=ofproto.OFPFC_DELETE,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                match=parser.OFPMatch(),
            )
            dp.send_msg(mod)

    def _set_port_state(self, dpid, port_no, up=True):
        dp = self.datapaths.get(dpid)
        hw_addr = self.port_hw_addrs.get((dpid, port_no))
        if dp is None or hw_addr is None:
            return

        ofproto = dp.ofproto
        parser = dp.ofproto_parser
        config = 0 if up else ofproto.OFPPC_PORT_DOWN
        mask = ofproto.OFPPC_PORT_DOWN

        mod = parser.OFPPortMod(
            datapath=dp,
            port_no=port_no,
            hw_addr=hw_addr,
            config=config,
            mask=mask,
            advertise=0,
        )
        dp.send_msg(mod)

    def _enter_sleep_mode(self):
        # Put all unused switch ports into OpenFlow PORT_DOWN sleep state
        for dpid, port_no in list(self.port_hw_addrs.keys()):
            if (dpid, port_no) not in self.green_active_ports:
                self._set_port_state(dpid, port_no, up=False)

        self.sleep_mode_active = True
        self.logger.info(
            "*** ENERGY CONSOLIDATION: Low load detected (< %.1f Mbps). Put 15 idle switches (40 links) to SLEEP! ***",
            self.low_load_threshold_mbps,
        )

    def _wake_fast_lane(self):
        self.fast_lane_active = True
        self.fast_lane_idle_polls = 0
        self.fast_lane_saw_traffic = True

        # 1. Send OpenFlow Port-Up commands to wake a2, c3, a8 and fast-lane ports
        for dpid, port_no in self.fast_lane_ports:
            self._set_port_state(dpid, port_no, up=True)

        # 2. Proactively install bidirectional DSCP 46 rules (priority=20) on all 5 switches
        for dpid, out_port in self.fast_lane_forward_ports.items():
            dp = self.datapaths.get(dpid)
            if dp is None:
                continue
            parser = dp.ofproto_parser
            match = parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_IP,
                ipv4_dst="10.0.0.15",
                ip_dscp=self.priority_dscp,
            )
            actions = [parser.OFPActionOutput(out_port)]
            self.add_flow(dp, priority=20, match=match, actions=actions, cookie=20)

        for dpid, out_port in self.fast_lane_reverse_ports.items():
            dp = self.datapaths.get(dpid)
            if dp is None:
                continue
            parser = dp.ofproto_parser
            match = parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_IP,
                ipv4_dst="10.0.0.2",
                ip_dscp=self.priority_dscp,
            )
            actions = [parser.OFPActionOutput(out_port)]
            self.add_flow(dp, priority=20, match=match, actions=actions, cookie=20)

        self.logger.info(
            "*** QOS FAST-LANE WAKE-UP: DSCP %d detected! Woke a2, c3, a8 for h2 <-> h15 fast lane! ***",
            self.priority_dscp,
        )

    def _sleep_fast_lane(self):
        # 1. Remove priority=20 fast-lane rules so future spikes trigger wake-up again
        self._delete_fast_lane_flows()

        # 2. Put the 8 blue fast-lane ports back into OpenFlow PORT_DOWN sleep state
        for dpid, port_no in self.fast_lane_ports:
            self._set_port_state(dpid, port_no, up=False)

        self.fast_lane_active = False
        self.fast_lane_idle_polls = 0
        self.fast_lane_saw_traffic = False
        self.logger.info(
            "*** POST-SPIKE RECOVERY: Blue fast lane idle for %ds. Put a2, c3, a8 back to SLEEP! ***",
            self.fast_lane_cooldown_polls * self.poll_interval,
        )

    def _get_consolidated_out_port(self, dpid, dst_ip):
        if dst_ip not in self.host_ip_to_mac:
            return None

        host_id = int(dst_ip.split(".")[-1])
        dst_edge_idx = (host_id - 1) // 2
        dst_pod = (host_id - 1) // 4
        dst_host_port = 1 if (host_id % 2 == 1) else 2

        # Edge switches (DPID 13 to 20)
        if 13 <= dpid <= 20:
            sw_edge_idx = dpid - 13
            if dst_edge_idx == sw_edge_idx:
                return dst_host_port
            return 3

        # Aggregation switches (DPID 5 to 12)
        if 5 <= dpid <= 12:
            sw_pod = (dpid - 5) // 2
            if dst_pod == sw_pod:
                return 1 if (dst_edge_idx % 2 == 0) else 2
            return 3

        # Core switches (DPID 1 to 4)
        if 1 <= dpid <= 4:
            return dst_pod + 1

        return None

    def _handle_arp(self, datapath, in_port, eth, arp_pkt):
        if arp_pkt.opcode != arp.ARP_REQUEST:
            return

        target_ip = arp_pkt.dst_ip
        if target_ip not in self.host_ip_to_mac:
            return

        target_mac = self.host_ip_to_mac[target_ip]
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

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

        # Answer ARP directly with ARP Proxy
        if eth.ethertype == ether_types.ETH_TYPE_ARP:
            arp_pkt = pkt.get_protocol(arp.arp)
            if arp_pkt is not None:
                self._handle_arp(datapath, in_port, eth, arp_pkt)
            return

        if eth.ethertype == ether_types.ETH_TYPE_IP:
            ip_pkt = pkt.get_protocol(ipv4.ipv4)
            if ip_pkt is None:
                return

            # Read the 6-bit DSCP priority tag from the IPv4 ToS byte
            dscp = ip_pkt.tos >> 2

            # QoS Priority Fast-Lane check for DSCP 46 packets between h2 and h15
            if dscp == self.priority_dscp and ip_pkt.dst in (
                "10.0.0.15",
                "10.0.0.2",
            ):
                if not self.fast_lane_active:
                    self._wake_fast_lane()
                    # Short 10 ms pause so Open vSwitch finishes bringing ports UP
                    hub.sleep(0.01)

                if ip_pkt.dst == "10.0.0.15":
                    out_port = self.fast_lane_forward_ports.get(datapath.id)
                else:
                    out_port = self.fast_lane_reverse_ports.get(datapath.id)

                if out_port is None:
                    return

                actions = [parser.OFPActionOutput(out_port)]
                data = msg.data if msg.buffer_id == ofproto.OFP_NO_BUFFER else None
                out = parser.OFPPacketOut(
                    datapath=datapath,
                    buffer_id=msg.buffer_id,
                    in_port=in_port,
                    actions=actions,
                    data=data,
                )
                datapath.send_msg(out)
                return

            # Normal background traffic uses the green consolidated path
            out_port = self._get_consolidated_out_port(datapath.id, ip_pkt.dst)
            if out_port is None:
                return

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
            # Wait until all 20 switches connect and report their 80 switch ports
            if (
                len(self.datapaths) == self.total_switches
                and len(self.port_hw_addrs) >= 80
            ):
                e1_dp = self.datapaths.get(13)
                if e1_dp is not None:
                    self._request_port_stats(e1_dp)

                self.elapsed_sec += self.poll_interval

                # Module 1: Check low-load threshold to activate Sleep Mode
                if not self.sleep_mode_active:
                    if self.e1_p3_mbps < self.low_load_threshold_mbps:
                        self.low_load_polls += 1
                        if self.low_load_polls >= self.sleep_trigger_polls:
                            self._enter_sleep_mode()
                    else:
                        self.low_load_polls = 0

                # Module 2: Check post-spike cooldown to return blue fast lane to sleep
                if self.fast_lane_active:
                    if self.fast_lane_saw_traffic:
                        self.fast_lane_idle_polls = 0
                        self.fast_lane_saw_traffic = False
                    else:
                        self.fast_lane_idle_polls += 1
                        if (
                            self.fast_lane_idle_polls
                            >= self.fast_lane_cooldown_polls
                        ):
                            self._sleep_fast_lane()

                self._log_proposed_power()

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
            if stat.port_no == ofproto_v1_3.OFPP_LOCAL:
                continue

            key = (dpid, stat.port_no)
            total_bytes = stat.rx_bytes + stat.tx_bytes
            total_pkts = stat.rx_packets + stat.tx_packets
            curr_time = stat.duration_sec + (stat.duration_nsec / 1e9)

            if key in self.prev_port_stats:
                prev_bytes, prev_pkts, prev_time = self.prev_port_stats[key]
                dt = curr_time - prev_time
                if dt > 0:
                    mbps = ((total_bytes - prev_bytes) * 8.0) / (dt * 1_000_000.0)
                    delta_pkts = total_pkts - prev_pkts

                    # Green consolidated path load on e1 port 3
                    if dpid == 13 and stat.port_no == 3:
                        self.e1_p3_mbps = max(0.0, mbps)

                    # Blue fast-lane activity on e1 port 4
                    if dpid == 13 and stat.port_no == 4:
                        self.e1_p4_mbps = max(0.0, mbps)
                        if delta_pkts > 0:
                            self.fast_lane_saw_traffic = True

            self.prev_port_stats[key] = (total_bytes, total_pkts, curr_time)