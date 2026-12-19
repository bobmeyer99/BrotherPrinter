'''Brother printer node plus the helpers it needs (SNMP v2c reader, web page parser,
mDNS result handling).  Polling/finding logic is in brother_manager.py.'''
import html
import json
import random
import re
import socket
import threading
import time

import requests
import udi_interface

LOGGER = udi_interface.LOGGER

MDNS_TYPES = ('_ipp._tcp', '_printer._tcp', '_pdl-datastream._tcp')

LOW_TONER_PCT = 10   # web page toner at or below this counts as Low Toner

OID_PRINTER_STATUS = '1.3.6.1.2.1.25.3.5.1.1.1'
OID_DEVICE_STATUS = '1.3.6.1.2.1.25.3.2.1.5.1'
OID_ERROR_STATE = '1.3.6.1.2.1.25.3.5.1.2.1'
OID_PAGES = '1.3.6.1.2.1.43.10.2.1.4.1.1'
OID_PANEL = '1.3.6.1.2.1.43.16.5.1.2.1.1'
OID_DESCR = '1.3.6.1.2.1.25.3.2.1.3.1'


# ----------------------------------------------------------------------------
# Minimal SNMP v2c GET (BER encode / decode)
# ----------------------------------------------------------------------------
def _len(n):
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, 'big')
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, val):
    return bytes([tag]) + _len(len(val)) + val


def _int(n):
    length = max(1, (n.bit_length() + 8) // 8)
    return _tlv(2, n.to_bytes(length, 'big', signed=True))


def _oid(s):
    p = [int(x) for x in s.strip('.').split('.')]
    out = bytearray([40 * p[0] + p[1]])
    for n in p[2:]:
        chunk = [n & 0x7f]
        n >>= 7
        while n:
            chunk.append(0x80 | (n & 0x7f))
            n >>= 7
        out.extend(reversed(chunk))
    return _tlv(6, bytes(out))


def _read(buf, pos):
    tag = buf[pos]
    pos += 1
    ln = buf[pos]
    pos += 1
    if ln & 0x80:
        n = ln & 0x7f
        ln = int.from_bytes(buf[pos:pos + n], 'big')
        pos += n
    if pos + ln > len(buf):
        raise ValueError('truncated SNMP data')
    return tag, buf[pos:pos + ln], pos + ln


def _dec_oid(b):
    first = b[0]
    parts = [first // 40, first % 40]
    n = 0
    for c in b[1:]:
        n = (n << 7) | (c & 0x7f)
        if not c & 0x80:
            parts.append(n)
            n = 0
    return '.'.join(str(x) for x in parts)


def _dec_val(tag, v):
    if tag == 0x02:
        return int.from_bytes(v, 'big', signed=True) if v else 0
    if tag in (0x41, 0x42, 0x43, 0x46):
        return int.from_bytes(v, 'big')
    if tag == 0x04:
        return bytes(v)
    if tag == 0x06:
        return _dec_oid(v)
    if tag == 0x40 and len(v) == 4:
        return '.'.join(str(x) for x in v)
    return None  # NULL, noSuchObject (0x80), noSuchInstance (0x81), endOfMibView (0x82)


def build_get(community, rid, oids):
    vbs = b''.join(_tlv(0x30, _oid(o) + _tlv(5, b'')) for o in oids)
    pdu = _tlv(0xA0, _int(rid) + _int(0) + _int(0) + _tlv(0x30, vbs))
    return _tlv(0x30, _int(1) + _tlv(4, community.encode()) + pdu)


def parse_response(data):
    '''Returns (request_id, error_status, {oid: value}).'''
    tag, body, _ = _read(data, 0)
    if tag != 0x30:
        raise ValueError('not an SNMP message')
    _t, _v, pos = _read(body, 0)
    _t, _c, pos = _read(body, pos)
    tag, pdu, _ = _read(body, pos)
    if tag != 0xA2:
        raise ValueError('not an SNMP response')
    _t, rb, p = _read(pdu, 0)
    _t, eb, p = _read(pdu, p)
    _t, _ib, p = _read(pdu, p)
    _t, vbs, _ = _read(pdu, p)
    values = {}
    q = 0
    while q < len(vbs):
        _t, vb, q = _read(vbs, q)
        _t1, o, r = _read(vb, 0)
        t2, v, _ = _read(vb, r)
        values[_dec_oid(o)] = _dec_val(t2, v)
    return (int.from_bytes(rb, 'big', signed=True),
            int.from_bytes(eb, 'big', signed=True) if eb else 0,
            values)


def snmp_get(host, community, oids, timeout=2.0, retries=1, port=161):
    '''One SNMP v2c GET for several OIDs. Returns {oid: value} or None if no answer.'''
    rid = random.randint(1, 0x7ffffff)
    packet = build_get(community, rid, oids)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _ in range(retries + 1):
            try:
                sock.sendto(packet, (host, port))
            except OSError:
                return None
            deadline = time.time() + timeout
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                try:
                    data, _addr = sock.recvfrom(65535)
                except socket.timeout:
                    break
                except OSError:
                    return None
                try:
                    got, err, vals = parse_response(data)
                except Exception:
                    continue
                if got != rid:
                    continue
                if err != 0:
                    return {}
                return vals
        return None
    finally:
        sock.close()


# ----------------------------------------------------------------------------
# Interpreting printer values
# ----------------------------------------------------------------------------
def _bit(flags, n):
    i = n // 8
    return bool(flags and len(flags) > i and flags[i] & (0x80 >> (n % 8)))


def state_code(printer_status, device_status, panel):
    '''0 Offline,1 Ready,2 Printing,3 Warming Up,4 Warning,5 Down,6 Sleeping'''
    if panel and 'sleep' in panel.lower():
        return 6
    if device_status == 5:
        return 5
    if printer_status == 4:
        return 2
    if printer_status == 5:
        return 3
    if device_status == 3:
        return 4
    if printer_status == 3:
        return 1
    return 1 if device_status == 2 else 4


def error_code(flags):
    '''hrPrinterDetectedErrorState bits (RFC 2790): lowPaper0 noPaper1 lowToner2 tonerEmpty3
    doorOpen4 jammed5 offline6 serviceRequested7.  Returns the most serious one.
    0 None,1 Low Toner,2 No Toner,3 Low Paper,4 No Paper,5 Door Open,6 Paper Jam,7 Offline,8 Service'''
    if _bit(flags, 5):
        return 6
    if _bit(flags, 4):
        return 5
    if _bit(flags, 3):
        return 2
    if _bit(flags, 1):
        return 4
    if _bit(flags, 2):
        return 1
    if _bit(flags, 0):
        return 3
    if _bit(flags, 6):
        return 7
    if _bit(flags, 7):
        return 8
    return 0


def paper_code(flags):
    if _bit(flags, 1):
        return 2
    if _bit(flags, 0):
        return 1
    return 0


def condition_flags(flags):
    '''Independent yes/no conditions from the same error bits (several can be true at once).
    low_toner includes toner-empty, low_paper includes no-paper.'''
    return {
        'low_toner': _bit(flags, 2) or _bit(flags, 3),
        'low_paper': _bit(flags, 0) or _bit(flags, 1),
        'door_open': _bit(flags, 4),
        'jam': _bit(flags, 5),
    }


def read_snmp(host, community):
    vals = snmp_get(host, community, [OID_PRINTER_STATUS, OID_DEVICE_STATUS, OID_ERROR_STATE,
                                      OID_PAGES, OID_PANEL, OID_DESCR])
    if not vals:
        return None
    ps = vals.get(OID_PRINTER_STATUS)
    ds = vals.get(OID_DEVICE_STATUS)
    if ps is None and ds is None:
        return None
    flags = vals.get(OID_ERROR_STATE)
    panel = vals.get(OID_PANEL)
    panel = panel.decode('latin-1').strip() if isinstance(panel, bytes) else ''
    descr = vals.get(OID_DESCR)
    descr = descr.decode('latin-1').strip() if isinstance(descr, bytes) else ''
    pages = vals.get(OID_PAGES)
    return {
        'state': state_code(ps, ds, panel),
        'error': error_code(flags),
        'paper': paper_code(flags),
        'flags': condition_flags(flags),
        'pages': pages if isinstance(pages, int) else None,
        'panel': panel,
        'model': descr,
    }


# ----------------------------------------------------------------------------
# Web information page (toner / drum percentages)
# ----------------------------------------------------------------------------
def _clean(s):
    return html.unescape(re.sub(r'<[^>]+>', '', s)).replace('\xa0', ' ').strip()


def parse_info(text):
    out = {}
    for dt, dd in re.findall(r'<dt>(.*?)</dt>\s*<dd>(.*?)</dd>', text, re.S | re.I):
        label = _clean(dt).lower()
        value = _clean(dd)
        m = re.match(r'(\d+)\s*%', value)
        if label.startswith('drum unit') and m and 'drum' not in out:
            out['drum'] = min(100, int(m.group(1)))
        elif label.startswith('toner') and m and 'toner' not in out:
            out['toner'] = min(100, int(m.group(1)))
        elif label.startswith('page counter') and 'pages' not in out and value.isdigit():
            out['pages'] = int(value)
        elif label.startswith('model name') and 'model' not in out:
            out['model'] = value
    return out


def fetch_info(host, timeout=5):
    try:
        r = requests.get('http://%s/general/information.html?kind=item' % host, timeout=timeout)
        if r.status_code != 200:
            return None
        r.encoding = 'iso-8859-1'
        info = parse_info(r.text)
        return info or None
    except Exception as ex:
        LOGGER.debug('Brother web page not reachable at %s: %s', host, ex)
        return None


# ----------------------------------------------------------------------------
# mDNS result handling (result shape is NOT confirmed on a real eisy - be defensive)
# ----------------------------------------------------------------------------
_IP_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
_BRW_RE = re.compile(r'brw[0-9a-f]{12}', re.I)
_UUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I)


def _norm(s):
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


def _ips(text):
    out = []
    for m in _IP_RE.findall(text):
        parts = [int(x) for x in m.split('.')]
        if any(p > 255 for p in parts):
            continue
        if parts[0] in (0, 127) or (parts[0] == 169 and parts[1] == 254):
            continue
        if m not in out:
            out.append(m)
    return out


def _ips_of(obj, text):
    if isinstance(obj, dict):
        for k in ('addresses', 'address', 'ip', 'ipv4', 'host_ip'):
            if k in obj:
                found = _ips(json.dumps(obj[k], default=str))
                if found:
                    return found
    return _ips(text)


def _is_brother(text):
    low = text.lower()
    return 'brother' in low or bool(_BRW_RE.search(low))


def _find(obj, out):
    children = []
    if isinstance(obj, dict):
        children = list(obj.values())
    elif isinstance(obj, (list, tuple)):
        children = list(obj)
    found = False
    for ch in children:
        if isinstance(ch, (dict, list, tuple)) and _find(ch, out):
            found = True
    if found:
        return True
    if not isinstance(obj, (dict, list, tuple)):
        return False
    text = json.dumps(obj, default=str)
    if _is_brother(text):
        ips = _ips_of(obj, text)
        if ips:
            m = _BRW_RE.search(text) or _UUID_RE.search(text)
            out.append({'ip': ips[0], 'text': text, 'id': m.group(0).lower() if m else ''})
            return True
    return False


def extract_candidates(results):
    '''Find Brother printers with an IPv4 address anywhere in an mDNS result of unknown shape.'''
    found = []
    _find(results, found)
    seen = set()
    out = []
    for c in found:
        if c['ip'] not in seen:
            seen.add(c['ip'])
            out.append(c)
    return out


def pick(cands, ident, model, min_score):
    '''3 = same printer id, 2 = model matches, 1 = any Brother.'''
    nm = _norm(model)
    ni = _norm(ident)
    best, best_score = None, 0
    for c in cands:
        t = _norm(c['text'])
        score = 1
        if nm and nm in t:
            score = 2
        if ni and ni in t:
            score = 3
        if score >= min_score and score > best_score:
            best, best_score = c, score
    return best


# ----------------------------------------------------------------------------
# Node
# ----------------------------------------------------------------------------
class PrinterNode(udi_interface.Node):
    id = 'printer'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 25},
        {'driver': 'PSTATE', 'value': 0, 'uom': 25},
        {'driver': 'PRINTING', 'value': 0, 'uom': 25},
        {'driver': 'LOW_TONER', 'value': 0, 'uom': 25},
        {'driver': 'LOW_PAPER', 'value': 0, 'uom': 25},
        {'driver': 'DOOR_OPEN', 'value': 0, 'uom': 25},
        {'driver': 'JAM', 'value': 0, 'uom': 25},
        {'driver': 'ERR', 'value': 0, 'uom': 25},
        {'driver': 'TONER', 'value': 0, 'uom': 51},
        {'driver': 'DRUM', 'value': 0, 'uom': 51},
        {'driver': 'PAGES', 'value': 0, 'uom': 56},
        {'driver': 'PAPER', 'value': 0, 'uom': 25},
    ]

    def __init__(self, polyglot, primary, address, name, manager):
        super().__init__(polyglot, primary, address, name)
        self.manager = manager
        self.flag_low_toner = False   # from the printer's SNMP error flags
        self.toner_pct = None         # from the printer's web page

    def set_online(self, on):
        self.setDriver('ST', 1 if on else 0)

    def set_offline(self):
        self.setDriver('ST', 0)
        self.setDriver('PSTATE', 0, text='Offline')
        self.setDriver('PRINTING', 0)

    def _update_low_toner(self):
        low = self.flag_low_toner or (self.toner_pct is not None and self.toner_pct <= LOW_TONER_PCT)
        self.setDriver('LOW_TONER', 1 if low else 0)

    def apply_snmp(self, s):
        self.setDriver('ST', 1)
        self.setDriver('PSTATE', s['state'], text=s.get('panel') or None)
        self.setDriver('PRINTING', 1 if s['state'] == 2 else 0)
        fl = s.get('flags') or {}
        self.setDriver('LOW_PAPER', 1 if fl.get('low_paper') else 0)
        self.setDriver('DOOR_OPEN', 1 if fl.get('door_open') else 0)
        self.setDriver('JAM', 1 if fl.get('jam') else 0)
        self.flag_low_toner = bool(fl.get('low_toner'))
        self._update_low_toner()
        self.setDriver('ERR', s['error'])
        self.setDriver('PAPER', s['paper'])
        if s.get('pages') is not None:
            self.setDriver('PAGES', s['pages'])

    def apply_web(self, info):
        if 'toner' in info:
            self.setDriver('TONER', info['toner'])
            self.toner_pct = info['toner']
            self._update_low_toner()
        if 'drum' in info:
            self.setDriver('DRUM', info['drum'])
        if 'pages' in info and not self.manager.snmp_ok:
            self.setDriver('PAGES', info['pages'])

    def refresh(self, command=None):
        threading.Thread(target=self.manager.poll_all, daemon=True).start()

    commands = {'REFRESH': refresh}
