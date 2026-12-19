## 2026-12-19T01:15:34.089710+00:00

Initial version: Brother HL-L2325DW status via SNMP v2c (state, errors, paper, page count) plus web information page (toner/drum %). mDNS finding of the printer by name/model, with re-find if the IP changes. Manager/polling logic lives in brother_manager.py (hand-added helper module, not a node class).

Sources consulted: Printer SNMP OID Reference: Page Counters & Toner Levels, SNMP Printer Monitoring: Toner, Pages & Status, Monitoring printers HP, Kyocera, Brother via snmp with zabbix, SNMP Printer OIDs: Toner, Page Count & Status Reference, Free Mib Browser Online, Monitor Printers via SNMP, Configure SNMP on printers for monitoring (HP/Epson/Brother), BRN Printer sCounters Info (NOASSERTION), forum.iobroker.net

## 2026-12-19T01:47:20.198533+00:00

1.0.1: the system rejected the profile ('editors.3.ranges.0 / editors.4.ranges.0: Invalid input'), so the node had no nodedefs. Changed min/max/step/prec in the br_percent and br_pages editors from quoted strings to numbers. README: removed duplicate title, corrected tested-state wording (Sleeping). Tests: kept the 6-call mDNS search expectation.

## 2026-12-19T01:57:20.784163+00:00

1.1.0: added separate yes/no properties PRINTING, LOW_TONER, LOW_PAPER, DOOR_OPEN, JAM (editor br_yesno). Low toner = SNMP flag or web toner <= 10%. Existing PSTATE/ERR/PAPER unchanged. Tests extended.

