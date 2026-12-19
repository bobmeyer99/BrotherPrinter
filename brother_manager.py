"""Settings, polling and mDNS finding for the Brother Printer plugin.

Hand-added helper module (not a node class, so it is not part of the scaffold tool's
node_classes).  printer_node.py holds the node and the pure helper functions.
"""
import json
import os
import threading
import time

from printer_node import (LOGGER, MDNS_TYPES, PrinterNode, extract_candidates, fetch_info,
                          pick, read_snmp)


class Manager:
    ADDRESS = 'printer'

    def __init__(self, ctl):
        self.ctl = ctl
        self.poly = ctl.poly
        self.lock = threading.RLock()
        self.param_host = ''
        self.community = 'public'
        self.model_hint = ''
        self.node = None
        self.started = False
        self.misses = 0
        self.snmp_ok = False
        self.last_search = 0.0
        self.state_path = os.path.join(getattr(ctl, 'persist_dir', '.'), 'printer.json')
        self.saved = {}
        self._load()

    # -- persistence ---------------------------------------------------------
    def _load(self):
        try:
            with open(self.state_path) as f:
                self.saved = json.load(f)
        except Exception:
            self.saved = {}

    def _save(self):
        try:
            with open(self.state_path, 'w') as f:
                json.dump(self.saved, f)
        except Exception as ex:
            LOGGER.error('Could not save printer state: %s', ex)

    def _remember(self, ip):
        self.saved['host'] = ip
        self.saved['param_host'] = self.param_host
        self._save()

    @property
    def host(self):
        """The address in use: a found/switched address wins until the typed setting changes."""
        s = self.saved
        if s.get('host') and (not self.param_host or s.get('param_host', '') == self.param_host):
            return s['host']
        return self.param_host

    def _notice(self, key, msg):
        try:
            if msg:
                self.poly.Notices[key] = msg
            else:
                self.poly.Notices.delete(key)
        except Exception:
            pass

    # -- events --------------------------------------------------------------
    def on_params(self, params):
        with self.lock:
            old = self.host
            self.param_host = str(params.get('printer_host', '') or '').strip()
            self.community = str(params.get('snmp_community', '') or '').strip() or 'public'
            self.model_hint = str(params.get('printer_model', '') or '').strip()
            if self.started and self.host != old:
                self.misses = 0
                if self.host:
                    self._kick()

    def on_start(self):
        with self.lock:
            self.started = True
            if self.host:
                self._ensure_node()
                self.poll_all()
            else:
                self._no_host_notice()
                self.search('adopt', force=True)

    def on_discover(self):
        with self.lock:
            self.search('refind' if self.host else 'adopt', force=True)

    def _no_host_notice(self):
        self._notice('host', 'No printer address set and none found yet. Enter printer_host '
                             'in the configuration, or press Discover to search the network.')

    def _kick(self):
        threading.Thread(target=self._kick_run, daemon=True).start()

    def _kick_run(self):
        with self.lock:
            self._ensure_node()
            self.poll_all()

    # -- node ----------------------------------------------------------------
    def _ensure_node(self):
        if self.node is None and self.host:
            node = PrinterNode(self.poly, self.ctl.address,
                               self.poly.getValidAddress(self.ADDRESS),
                               self.poly.getValidName('Brother Printer'), self)
            self.poly.addNode(node)
            self.node = node

    # -- polling -------------------------------------------------------------
    def poll_all(self):
        self.poll_fast()
        self.poll_slow()

    def poll_fast(self):
        with self.lock:
            if not self.started:
                return
            host = self.host
            if not host:
                self._no_host_notice()
                self.search('adopt')
                return
            self._notice('host', None)
            self._ensure_node()
            snap = read_snmp(host, self.community)
            if snap is not None:
                self.misses = 0
                self.snmp_ok = True
                self._notice('snmp', None)
                if snap.get('model') and self.saved.get('model') != snap['model']:
                    self.saved['model'] = snap['model']
                    self._save()
                self.node.apply_snmp(snap)
                return
            self.snmp_ok = False
            info = fetch_info(host)
            if info:
                self.misses = 0
                self._notice('snmp', 'The printer web page answers but SNMP does not. Turn on '
                                     '"Enable Industry Standard SNMP" in the printer network '
                                     'settings and check snmp_community. Only toner, drum and '
                                     'page count are shown.')
                self.node.set_online(True)
                self.node.apply_web(info)
                return
            self.misses += 1
            LOGGER.warning('Brother printer at %s did not answer (%d)', host, self.misses)
            if self.misses >= 2:
                self.node.set_offline()
            if self.misses >= 5 and self.misses % 5 == 0:
                self.search('refind')

    def poll_slow(self):
        with self.lock:
            if not self.started or not self.host or self.node is None:
                return
            info = fetch_info(self.host)
            if info:
                self.node.apply_web(info)

    # -- mDNS ----------------------------------------------------------------
    def search(self, mode, force=False):
        now = time.time()
        if not force and now - self.last_search < 20:
            return False
        self.last_search = now
        fn = getattr(self.ctl, 'search_mdns', None)
        if fn is None:
            LOGGER.warning('mDNS search is not available')
            return False
        LOGGER.info('Searching the network for a Brother printer (%s)', mode)
        # The exact form the platform wants (full '_ipp._tcp' string, or '_ipp' + 'tcp') is not
        # confirmed, so ask both ways; duplicate answers are merged by IP address.
        for t in MDNS_TYPES:
            base, _, proto = t.rpartition('.')
            for args in ((t, None, None), (base, None, proto.lstrip('_'))):
                try:
                    ok = fn(*args)
                    LOGGER.debug('search_mdns%s -> %s', args, ok)
                except Exception as ex:
                    LOGGER.error('search_mdns%s failed: %s', args, ex)
        return True

    def on_mdns(self, results):
        try:
            LOGGER.debug('mDNS results: %s', json.dumps(results, default=str)[:2000])
            cands = extract_candidates(results)
        except Exception:
            LOGGER.exception('Could not read mDNS results')
            return
        if not cands:
            return
        LOGGER.info('mDNS: Brother candidate(s): %s', [(c['ip'], c['id']) for c in cands])
        with self.lock:
            host = self.host
            for c in cands:
                if host and c['ip'] == host and c['id'] and self.saved.get('id') != c['id']:
                    self.saved['id'] = c['id']
                    self._save()
            if host and self.misses < 2:
                return          # the printer is answering: never hop away from it
            strict = bool(host) or bool(self.model_hint)
            model = self.model_hint or self.saved.get('model', '')
            best = pick(cands, self.saved.get('id', ''), model, 2 if strict else 1)
            if not best:
                LOGGER.info('mDNS: no candidate matches this printer; not switching')
                return
            if best['ip'] == host:
                return
            LOGGER.warning('Brother printer found at %s (was %s)', best['ip'], host or 'none')
            if best['id']:
                self.saved['id'] = best['id']
            self._remember(best['ip'])
            self.misses = 0
            self._notice('host', None)
        self._kick()


_MGR_LOCK = threading.Lock()


def get_mgr(ctl):
    """One Manager per controller, created on first use."""
    with _MGR_LOCK:
        m = getattr(ctl, '_br_mgr', None)
        if m is None:
            m = Manager(ctl)
            ctl._br_mgr = m
        return m
