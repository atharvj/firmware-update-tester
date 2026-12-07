"""Render existing schema 1 validation reports without changing their evidence."""

from collections import Counter
from html import escape


def summary(entries):
    counts = Counter(entry["status"] for entry in entries)
    return " · ".join(f"{counts[state]} {state}" for state in ("passed", "failed", "skipped", "unsupported"))


def boot_label(entry):
    partition = entry["active_partition"]
    slot = {"/dev/vda2": "slot A", "/dev/vda3": "slot B"}.get(partition)
    release = entry["final_version"]
    return ", ".join(part for part in (f"Linux {release}" if release else None, slot, partition) if part)


def recovery_label(entry):
    if entry["recovery_ms"] is None:
        return ""
    scope = ("first failed boot selection to confirmed rollback"
             if entry["scenario"] in ("rollback", "timeout", "data-mount-failure")
             else "QEMU restart to verified boot")
    return f"{entry['recovery_ms'] / 1000:.3f} s ({scope})"


def details(entry):
    yield f"Expected {entry['expected']}"
    yield f"Observed {entry['actual']}"
    if entry["observed_phase"]:
        yield (f"Phase {entry['observed_phase']} · app {entry['application_health'] or 'n/a'}"
               f" · data {entry['persistent_data_integrity'] or 'n/a'}")
    if recovery := recovery_label(entry):
        yield f"Recovery {recovery}"
    evidence = entry["evidence"]
    if samples := evidence.get("samples_after_stop"):
        yield f"Inactive slot samples matching update: {samples['payload']}/{samples['total']}"
    if failed_boots := evidence.get("unsuccessful_boots"):
        yield f"Failed boots before rollback: {failed_boots}"
    if control := evidence.get("control_detection"):
        yield f"Control {control}"
    if entry["logs"]:
        yield f"Logs {entry['logs']}/"


def terminal_report(report, root):
    entries = report["results"]
    print(f"Validation: {summary(entries)}")
    for entry in entries:
        identity = boot_label(entry)
        print(f"{entry['status'].upper():11} {entry['scenario']} #{entry['trial']}"
              + (f" [{identity}]" if identity else ""))
        for line in details(entry):
            print(f"  {line}")
    print(f"Logs and JSON report in {root}")


def html_report(report):
    entries = report["results"]
    rows = []
    for entry in entries:
        name = escape(f"{entry['scenario']} #{entry['trial']}")
        status = escape(entry["status"].title())
        boot = escape(boot_label(entry) or "—")
        items = "".join(f"<li>{escape(line)}</li>" for line in details(entry))
        rows.append(f"<tr><th scope='row'>{name}</th><td>{status}</td><td>{boot}</td>"
                    f"<td><details><summary>Evidence</summary><ul>{items}</ul></details></td></tr>")
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Firmware Update Tester validation</title>
<style>
  :root {{ color-scheme: light dark; font: 1rem/1.5 system-ui, sans-serif; }}
  body {{ max-width: 72rem; margin: 2rem auto; padding: 0 1rem; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ padding: .55rem; text-align: left; vertical-align: top; border-bottom: 1px solid GrayText; }}
  summary {{ cursor: pointer; }}
  li {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
  .table {{ overflow: auto; }}
</style>
<main><h1>Firmware Update Tester validation</h1>
<p>{escape(summary(entries))}</p>
<p>Started {escape(str(report.get('started_at', 'unknown')))} · Host {escape(str(report.get('platform', 'unknown')))}</p>
<div class="table" role="region" aria-label="Validation trial results" tabindex="0">
<table><thead><tr><th scope="col">Scenario</th><th scope="col">Result</th>
<th scope="col">Final boot</th><th scope="col">Checks and logs</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div></main></html>"""
