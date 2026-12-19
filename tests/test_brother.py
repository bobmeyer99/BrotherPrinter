import os
import socket
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import printer_node as pn  # noqa: E402
import brother_manager as bm  # noqa: E402


def make_response(rid, pairs, err=0):
    vbs = b''.join(pn._tlv(0x30, pn._oid(o) + tlv) for o, tlv in pairs)
    pdu = pn._tlv(0xA2, pn._int(rid) + pn._int(err) + pn._int(0) + pn._tlv(0x30, vbs))
    return pn._tlv(0x30, pn._int(1) + pn._tlv(4, b'public') + pdu)


PAIRS = [
    ('1.3.6.1.2.1.25.3.5.1.1.1', pn._tlv(2, b'\x03')),
    ('1.3.6.1.2.1.25.3.5.1.2.1', pn._tlv(4, b'\x00')),
    ('1.3.6.1.2.1.43.10.2.1.4.1.1', pn._tlv(0x41, (1263).to_bytes(2, 'big'))),
    ('1.3.6.1.2.1.43.16.5.1.2.1.1', pn._tlv(4, b'Ready')),
    ('1.3.6.1.2.1.99.99.1', pn._tlv(0x81, b'')),
]

INFO_HTML = ('<dl class="items"><dt>Model&#32;Name</dt><dd>Brother&nbsp;HL-L2325DW</dd></dl>'
             '<dl class="items"><dt>Page&#32;Counter</dt><dd>1263</dd></dl>'
             '<h3>Remaining&#32;Life</h3><dl class="items"><dt>Drum&#32;Unit*</dt><dd>96%</dd>'
             '<dt>Toner**</dt><dd>50%</dd></dl>'
             '<h3>Replace&#32;Count</h3><dl class="items"><dt>Toner</dt><dd>1<span>Time(s)</span></dd></dl>')

PRINTER = {
    'instance': 'Brother HL-L2325DW', 'service_type': '_ipp._tcp',
    'host': 'brwf0a654d37564.local', 'port': 631, 'addresses': ['192.168.0.140'],
    'txt': {'usb_MFG': 'Brother', 'ty': 'Brother HL-L2325DW',
            'UUID': 'e3248000-80ce-11db-8000-f0a654d37564'},
}
OTHER = {'instance': 'ESP32-WebServer', 'host': 'yolink.local', 'addresses': ['192.168.0.149']}


class TestSnmp(unittest.TestCase):
    def test_encoding(self):
        self.assertEqual(pn._oid('1.3.6.1.2.1.1.1.0'), bytes.fromhex('06082b06010201010100'))
        self.assertEqual(pn._len(300), b'\x82\x01\x2c')
        self.assertEqual(pn._int(-3), b'\x02\x01\xfd')
        self.assertEqual(pn._int(128), b'\x02\x02\x00\x80')
        self.assertEqual(pn._dec_oid(pn._oid('1.3.6.1.4.1.2435.2.3')[2:]), '1.3.6.1.4.1.2435.2.3')

    def test_parse_response(self):
        rid, err, vals = pn.parse_response(make_response(77, PAIRS))
        self.assertEqual((rid, err), (77, 0))
        self.assertEqual(vals['1.3.6.1.2.1.25.3.5.1.1.1'], 3)
        self.assertEqual(vals['1.3.6.1.2.1.25.3.5.1.2.1'], b'\x00')
        self.assertEqual(vals['1.3.6.1.2.1.43.10.2.1.4.1.1'], 1263)
        self.assertEqual(vals['1.3.6.1.2.1.43.16.5.1.2.1.1'], b'Ready')
        self.assertIsNone(vals['1.3.6.1.2.1.99.99.1'])

    def test_snmp_get_against_local_agent(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(('127.0.0.1', 0))
        port = srv.getsockname()[1]

        def agent():
            data, addr = srv.recvfrom(4096)
            _, body, _ = pn._read(data, 0)
            _, _, p = pn._read(body, 0)
            _, _, p = pn._read(body, p)
            _, pdu, _ = pn._read(body, p)
            _, rb, _ = pn._read(pdu, 0)
            srv.sendto(make_response(int.from_bytes(rb, 'big', signed=True), PAIRS), addr)

        t = threading.Thread(target=agent, daemon=True)
        t.start()
        vals = pn.snmp_get('127.0.0.1', 'public', [p[0] for p in PAIRS], timeout=2, port=port)
        t.join(3)
        srv.close()
        self.assertEqual(vals['1.3.6.1.2.1.43.10.2.1.4.1.1'], 1263)

    def test_snmp_get_no_answer(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(('127.0.0.1', 0))
        port = srv.getsockname()[1]
        self.assertIsNone(pn.snmp_get('127.0.0.1', 'public', ['1.3.6.1.2.1.1.1.0'],
                                      timeout=0.2, retries=0, port=port))
        srv.close()

    def test_read_snmp(self):
        orig = pn.snmp_get
        pn.snmp_get = lambda *a, **k: {
            pn.OID_PRINTER_STATUS: 3, pn.OID_DEVICE_STATUS: 2, pn.OID_ERROR_STATE: b'\x00',
            pn.OID_PAGES: 1263, pn.OID_PANEL: b'Ready', pn.OID_DESCR: b'Brother HL-L2325DW'}
        try:
            s = pn.read_snmp('x', 'public')
        finally:
            pn.snmp_get = orig
        self.assertEqual(s, {'state': 1, 'error': 0, 'paper': 0, 'pages': 1263,
                             'flags': {'low_toner': False, 'low_paper': False,
                                       'door_open': False, 'jam': False},
                             'panel': 'Ready', 'model': 'Brother HL-L2325DW'})

    def test_read_snmp_no_answer(self):
        orig = pn.snmp_get
        pn.snmp_get = lambda *a, **k: None
        try:
            self.assertIsNone(pn.read_snmp('x', 'public'))
        finally:
            pn.snmp_get = orig


class TestInterpretation(unittest.TestCase):
    def test_state(self):
        self.assertEqual(pn.state_code(3, 2, 'Ready'), 1)
        self.assertEqual(pn.state_code(4, 2, 'Printing'), 2)
        self.assertEqual(pn.state_code(5, 2, ''), 3)
        self.assertEqual(pn.state_code(3, 2, 'Sleep'), 6)
        self.assertEqual(pn.state_code(3, 5, ''), 5)
        self.assertEqual(pn.state_code(3, 3, ''), 4)

    def test_error(self):
        for flags, want in [(b'\x00', 0), (b'\x20', 1), (b'\x10', 2), (b'\x80', 3), (b'\x40', 4),
                            (b'\x08', 5), (b'\x04', 6), (b'\x02', 7), (b'\x01', 8),
                            (b'\x24', 6), (None, 0)]:
            self.assertEqual(pn.error_code(flags), want, flags)

    def test_paper(self):
        self.assertEqual(pn.paper_code(b'\x40'), 2)
        self.assertEqual(pn.paper_code(b'\x80'), 1)
        self.assertEqual(pn.paper_code(b'\x00'), 0)

    def test_parse_info(self):
        info = pn.parse_info(INFO_HTML)
        self.assertEqual(info, {'model': 'Brother HL-L2325DW', 'pages': 1263,
                                'drum': 96, 'toner': 50})

    def test_parse_info_empty(self):
        self.assertEqual(pn.parse_info('<html>nothing</html>'), {})


class TestConditions(unittest.TestCase):
    def test_condition_flags(self):
        none = {'low_toner': False, 'low_paper': False, 'door_open': False, 'jam': False}
        self.assertEqual(pn.condition_flags(b'\x00'), none)
        self.assertEqual(pn.condition_flags(None), none)
        self.assertEqual(pn.condition_flags(b'\x80'), dict(none, low_paper=True))    # lowPaper
        self.assertEqual(pn.condition_flags(b'\x40'), dict(none, low_paper=True))    # noPaper
        self.assertEqual(pn.condition_flags(b'\x20'), dict(none, low_toner=True))    # lowToner
        self.assertEqual(pn.condition_flags(b'\x10'), dict(none, low_toner=True))    # tonerEmpty
        self.assertEqual(pn.condition_flags(b'\x08'), dict(none, door_open=True))
        self.assertEqual(pn.condition_flags(b'\x04'), dict(none, jam=True))
        self.assertEqual(pn.condition_flags(b'\x02'), none)                          # offline only
        self.assertEqual(pn.condition_flags(b'\x01'), none)                          # service only

    def test_several_at_once(self):
        f = pn.condition_flags(b'\xa4')   # lowPaper + lowToner + jammed
        self.assertTrue(f['low_paper'] and f['low_toner'] and f['jam'])
        self.assertFalse(f['door_open'])

    def make_node(self):
        n = pn.PrinterNode.__new__(pn.PrinterNode)
        n.setDriver = MagicMock()
        n.manager = SimpleNamespace(snmp_ok=True)
        n.flag_low_toner = False
        n.toner_pct = None
        return n

    def last(self, n):
        return {c.args[0]: c.args[1] for c in n.setDriver.call_args_list}

    def snmp(self, state=1, flags=b'\x00', error=0):
        return {'state': state, 'error': error, 'paper': pn.paper_code(flags),
                'flags': pn.condition_flags(flags), 'pages': 10, 'panel': 'x', 'model': 'm'}

    def test_apply_idle(self):
        n = self.make_node()
        n.apply_snmp(self.snmp())
        v = self.last(n)
        for k in ('PRINTING', 'LOW_TONER', 'LOW_PAPER', 'DOOR_OPEN', 'JAM'):
            self.assertEqual(v[k], 0, k)

    def test_apply_printing(self):
        n = self.make_node()
        n.apply_snmp(self.snmp(state=2))
        self.assertEqual(self.last(n)['PRINTING'], 1)

    def test_apply_door_and_jam(self):
        n = self.make_node()
        n.apply_snmp(self.snmp(flags=b'\x0c', error=6))
        v = self.last(n)
        self.assertEqual((v['DOOR_OPEN'], v['JAM'], v['LOW_PAPER'], v['LOW_TONER']), (1, 1, 0, 0))

    def test_low_toner_from_flag_and_from_percent(self):
        n = self.make_node()
        n.apply_snmp(self.snmp(flags=b'\x20'))
        self.assertEqual(self.last(n)['LOW_TONER'], 1)
        n = self.make_node()
        n.apply_snmp(self.snmp())
        n.apply_web({'toner': 10})
        self.assertEqual(self.last(n)['LOW_TONER'], 1)
        n.apply_web({'toner': 11})
        self.assertEqual(self.last(n)['LOW_TONER'], 0)

    def test_percent_does_not_clear_flag(self):
        n = self.make_node()
        n.apply_snmp(self.snmp(flags=b'\x20'))
        n.apply_web({'toner': 80})
        self.assertEqual(self.last(n)['LOW_TONER'], 1)
        n.apply_snmp(self.snmp())          # flag gone, 80% -> no longer low
        self.assertEqual(self.last(n)['LOW_TONER'], 0)

    def test_offline_clears_printing_only(self):
        n = self.make_node()
        n.set_offline()
        v = self.last(n)
        self.assertEqual((v['ST'], v['PSTATE'], v['PRINTING']), (0, 0, 0))
        self.assertNotIn('JAM', v)


class TestMdns(unittest.TestCase):
    def test_flat_list(self):
        c = pn.extract_candidates([PRINTER, OTHER])
        self.assertEqual([x['ip'] for x in c], ['192.168.0.140'])
        self.assertEqual(c[0]['id'], 'brwf0a654d37564')

    def test_wrapped_and_duplicates(self):
        c = pn.extract_candidates({'results': [PRINTER, dict(PRINTER, service_type='_printer._tcp')]})
        self.assertEqual(len(c), 1)

    def test_no_address(self):
        self.assertEqual(pn.extract_candidates([{'instance': 'Brother X', 'host': 'a.local'}]), [])

    def test_garbage(self):
        self.assertEqual(pn.extract_candidates(None), [])
        self.assertEqual(pn.extract_candidates('hello'), [])
        self.assertEqual(pn.extract_candidates([]), [])

    def test_pick(self):
        other = dict(PRINTER, instance='Brother MFC-9999', addresses=['192.168.0.50'],
                     host='brw000000000001.local', txt={'ty': 'Brother MFC-9999'})
        c = pn.extract_candidates([other, PRINTER])
        self.assertEqual(pn.pick(c, '', '', 1)['ip'], '192.168.0.50')   # first Brother wins
        self.assertEqual(pn.pick(c, '', 'HL-L2325DW', 2)['ip'], '192.168.0.140')
        self.assertEqual(pn.pick(c, 'brwf0a654d37564', '', 2)['ip'], '192.168.0.140')
        self.assertIsNone(pn.pick(c, '', '', 2))


def make_mgr(param_host=''):
    ctl = SimpleNamespace(poly=MagicMock(), persist_dir=tempfile.mkdtemp(), address='brother',
                          search_mdns=MagicMock(return_value=True))
    m = bm.Manager(ctl)
    m.param_host = param_host
    m.started = True
    m._kick = MagicMock()
    return m


class TestManager(unittest.TestCase):
    def test_host_priority(self):
        m = make_mgr('1.1.1.1')
        self.assertEqual(m.host, '1.1.1.1')
        m._remember('2.2.2.2')
        self.assertEqual(m.host, '2.2.2.2')
        m.param_host = '3.3.3.3'          # user edits the setting: typed address wins again
        self.assertEqual(m.host, '3.3.3.3')
        m.param_host = ''
        m.saved = {'host': '4.4.4.4', 'param_host': ''}
        self.assertEqual(m.host, '4.4.4.4')

    def test_saved_survives_restart(self):
        m = make_mgr('')
        m._remember('9.9.9.9')
        m2 = bm.Manager(m.ctl)
        self.assertEqual(m2.host, '9.9.9.9')

    def test_adopt_when_no_host(self):
        m = make_mgr('')
        m.on_mdns([PRINTER, OTHER])
        self.assertEqual(m.host, '192.168.0.140')
        m._kick.assert_called_once()

    def test_adopt_respects_model_hint(self):
        m = make_mgr('')
        m.model_hint = 'MFC-9999'
        m.on_mdns([PRINTER])
        self.assertEqual(m.host, '')

    def test_ignored_while_printer_answers(self):
        m = make_mgr('10.0.0.5')
        m.misses = 0
        m.on_mdns([PRINTER])
        self.assertEqual(m.host, '10.0.0.5')

    def test_refind_switches_when_lost_and_model_known(self):
        m = make_mgr('10.0.0.5')
        m.saved['model'] = 'Brother HL-L2325DW'
        m.misses = 5
        m.on_mdns([PRINTER])
        self.assertEqual(m.host, '192.168.0.140')

    def test_refind_does_not_hop_to_other_printer(self):
        m = make_mgr('10.0.0.5')
        m.saved['model'] = 'Brother HL-L2325DW'
        m.misses = 5
        other = dict(PRINTER, instance='Brother MFC-9999', addresses=['192.168.0.50'],
                     host='brw000000000001.local', txt={'ty': 'Brother MFC-9999'})
        m.on_mdns([other])
        self.assertEqual(m.host, '10.0.0.5')

    def test_refind_without_any_identity_does_not_switch(self):
        m = make_mgr('10.0.0.5')
        m.misses = 5
        m.on_mdns([PRINTER])
        self.assertEqual(m.host, '10.0.0.5')

    def test_search_throttle_and_calls(self):
        m = make_mgr('')
        self.assertTrue(m.search('adopt', force=True))
        self.assertEqual(m.ctl.search_mdns.call_count, 6)
        m.ctl.search_mdns.assert_any_call('_ipp._tcp', None, None)
        m.ctl.search_mdns.assert_any_call('_ipp', None, 'tcp')
        self.assertFalse(m.search('adopt'))


if __name__ == '__main__':
    unittest.main()
