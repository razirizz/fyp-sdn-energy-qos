from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import RemoteController, OVSSwitch
from mininet.link import TCLink
from mininet.cli import CLI
from mininet.log import setLogLevel, info


class FatTreeTopo(Topo):
    def build(self):
        # Link settings matching Chapter 3 Table 3.3 (10 Mbps, 1 ms delay)
        # max_queue_size=100 ensures realistic congestion during Scenario 2 bursts
        link_opts = dict(bw=10, delay='1ms', max_queue_size=100)

        core_switches = []
        agg_switches = []
        edge_switches = []

        # 1. Create 4 Core switches (c1 to c4, DPID 1 to 4)
        for i in range(1, 5):
            sw = self.addSwitch(
                f'c{i}',
                dpid=f'{i:016x}',
                protocols='OpenFlow13'
            )
            core_switches.append(sw)

        # 2. Create 8 Aggregation switches (a1 to a8, DPID 5 to 12)
        for i in range(1, 9):
            dpid_val = i + 4
            sw = self.addSwitch(
                f'a{i}',
                dpid=f'{dpid_val:016x}',
                protocols='OpenFlow13'
            )
            agg_switches.append(sw)

        # 3. Create 8 Edge switches (e1 to e8, DPID 13 to 20)
        for i in range(1, 9):
            dpid_val = i + 12
            sw = self.addSwitch(
                f'e{i}',
                dpid=f'{dpid_val:016x}',
                protocols='OpenFlow13'
            )
            edge_switches.append(sw)

        # 4. Create 16 Hosts (h1 to h16) and connect 2 hosts to each Edge switch
        # Edge switch port 1 -> first host, port 2 -> second host
        host_id = 1
        for edge_sw in edge_switches:
            for host_port in range(1, 3):
                host = self.addHost(
                    f'h{host_id}',
                    ip=f'10.0.0.{host_id}/24',
                    mac=f'00:00:00:00:00:{host_id:02x}'
                )
                self.addLink(host, edge_sw, port2=host_port, **link_opts)
                host_id += 1

        # 5. Connect Aggregation switches to Edge switches inside each of the 4 pods
        # Agg ports 1, 2 go down to the two pod Edges
        # Edge ports 3, 4 go up to the two pod Aggs
        for pod in range(4):
            pod_agg = agg_switches[pod * 2 : (pod + 1) * 2]
            pod_edge = edge_switches[pod * 2 : (pod + 1) * 2]

            for agg_idx, a_sw in enumerate(pod_agg):
                edge_up_port = 3 + agg_idx
                for edge_idx, e_sw in enumerate(pod_edge):
                    agg_down_port = 1 + edge_idx
                    self.addLink(
                        a_sw,
                        e_sw,
                        port1=agg_down_port,
                        port2=edge_up_port,
                        **link_opts
                    )

        # 6. Connect Aggregation switches to Core switches
        # First Agg in each pod (a1, a3, a5, a7) connects to c1 (p3) and c2 (p4)
        # Second Agg in each pod (a2, a4, a6, a8) connects to c3 (p3) and c4 (p4)
        # Core switch port number matches the pod number (1 to 4)
        for pod in range(4):
            core_port = pod + 1
            first_agg = agg_switches[pod * 2]
            second_agg = agg_switches[pod * 2 + 1]

            self.addLink(first_agg, core_switches[0], port1=3, port2=core_port, **link_opts)
            self.addLink(first_agg, core_switches[1], port1=4, port2=core_port, **link_opts)

            self.addLink(second_agg, core_switches[2], port1=3, port2=core_port, **link_opts)
            self.addLink(second_agg, core_switches[3], port1=4, port2=core_port, **link_opts)


def run_network():
    topo = FatTreeTopo()
    net = Mininet(
        topo=topo,
        controller=None,
        switch=OVSSwitch,
        link=TCLink,
        autoSetMacs=False
    )

    # Connect all 20 switches to the Ryu controller on 127.0.0.1:6653
    net.addController(
        'c0',
        controller=RemoteController,
        ip='127.0.0.1',
        port=6653
    )

    info('*** Starting 4-Pod Fat-Tree Network (20 Switches, 16 Hosts)\n')
    net.start()

    info('*** Network Ready. Launching Mininet CLI...\n')
    CLI(net)

    info('*** Stopping Network\n')
    net.stop()


if __name__ == '__main__':
    setLogLevel('info')
    run_network()