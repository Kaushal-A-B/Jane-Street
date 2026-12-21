import sigrokdecode as srd


class Decoder(srd.Decoder):
    api_version = 3
    id = 'ieee488_probe'
    name = 'ieee488 probe'
    longname = 'ieee488 python-output probe'
    desc = 'Prints the packets a stacked decoder gets from ieee488 (test helper, not part of sigrok).'
    license = 'gplv2+'
    inputs = ['ieee488']
    outputs = []
    tags = ['Debug/trace']
    annotations = (('pkt', 'Packet'),)
    annotation_rows = (('pkts', 'Packets', (0,)),)

    def reset(self):
        pass

    def start(self):
        self.out_ann = self.register(srd.OUTPUT_ANN)

    def decode(self, ss, es, data):
        ptype, addr, pdata = data
        if isinstance(pdata, (bytes, bytearray)):
            pdata = list(pdata)
        self.put(ss, es, self.out_ann, [0, ['%s|%r|%r' % (ptype, addr, pdata)]])
