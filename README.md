# Brother Printer

Shows the status of a Brother laser printer in eisy: online, ready/printing/error, low toner, low paper, door open, paper jam, toner and drum life, page count and paper.

Built and tested against a **Brother HL-L2325DW** only.

## What you get

A controller node and one printer node with:

| Value | Where it comes from |
|---|---|
| Online | Printer answers on the network |
| Printer State (Ready, Printing, Warming Up, Warning, Down, Sleeping, Offline) | SNMP status plus the front-panel text (shown next to the state) |
| Printing, Low Toner, Low Paper, Door Open, Paper Jam (each Yes/No) | SNMP status and error flags; Low Toner is also set when the toner page shows 10% or less |
| Error (None, Low/No Toner, Low/No Paper, Door Open, Paper Jam, Offline, Service) | SNMP error flags - shows only the single most serious problem |
| Toner Left %, Drum Left % | The printer's own web "Maintenance Information" page |
| Page Count | SNMP |
| Paper (OK, Low, Empty) | SNMP error flags |

The five Yes/No values are separate so each can be used on its own in a program, and several can be Yes at once (for example Low Toner and Low Paper). The Error value is kept for a quick one-line summary. Low Paper is Yes for both low and empty paper; Paper shows which.

There is a **Refresh** command on the printer node. Status is read every 30 seconds; toner and drum every 10 minutes. The printer is marked Offline after two missed readings in a row. While Offline, Printing is set to No; the other Yes/No values keep their last reading.

## Setup

1. Install the plugin and open its configuration page.
2. Enter `printer_host` (the printer's IP address), or leave it blank and press **Discover** on the controller to search the network.
3. Leave `snmp_community` as `public` unless you changed it on the printer.
4. SNMP must be on in the printer (Network > Protocol, "Enable Industry Standard SNMP"). If the web page answers but SNMP does not, the plugin shows a notice and only toner, drum and page count are available.

Give the printer a DHCP reservation in your router so its address never changes.

## Finding the printer by itself (mDNS)

With `printer_host` blank, **Discover** searches for Brother printers (IPP, LPD and raw-print service types) and uses the first one found. Set `printer_model` if you have more than one Brother. If the printer stops answering for several readings in a row, the plugin searches again and switches to the new address only if it matches the printer it already knows (by name or by model).

## What is and is not tested

Tested on a real HL-L2325DW: reading the Sleeping state, toner, drum, page count and "no errors" over SNMP and the web page, plus offline handling for an unreachable address and a wrong community name.

Checked only with automated tests using made-up readings, never on the real printer: the five Yes/No values turning on. Printing, warming up, low/no toner, low/no paper, door open, jams and offline come from the standard SNMP definitions and have not been seen on a real printer. Whether polling keeps the printer awake is unknown.

The HL-L2325DW reports toner over SNMP only as "some remaining", so its low-toner flag may never trip; that is why Low Toner also turns on when the web page shows 10% or less.

The automatic mDNS finding uses the platform's search; the exact shape of its replies on a real eisy has not been confirmed (so far the searches on the test eisy returned empty lists from the plugin), so the plugin reads them defensively and logs what arrives. Entering the IP address by hand does not depend on it.

Toner percentage cannot be read over SNMP on this model, which is why it is taken from the printer's web page. Other Brother models may lay that page out differently.

No account, password or cloud service is used. Everything stays on your network.

## License Notice

This plugin's development referenced the following source(s), whose license is not on the standard permissive allowlist. Review their license terms before relying on or redistributing this plugin:

- [BRN Printer sCounters Info](https://github.com/saper-2/BRN-Printer-sCounters-Info) -- license: NOASSERTION

See LICENSE.md for full third-party attribution.
