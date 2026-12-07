"""Render existing schema 1 validation reports without changing their evidence."""

from collections import Counter
from html import escape
import json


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
             if entry["evidence"].get("automatic_recovery_ms") is not None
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
    for boot in evidence.get("boots", []):
        if can := boot.get("can"):
            yield (f"CAN slot {boot['slot']} (attempts {boot['attempts_at_boot']}) · {can['reason']} "
                   f"· {can['frames']} valid frames · {can['elapsed_ms']} ms · {can['cpu_us']} µs CPU")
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


def requirements_summary(assessment):
    counts = Counter(row["status"] for row in assessment["requirements"])
    return " · ".join(f"{counts[status]} {status}"
                      for status in ("passed", "failed", "not-run", "inconclusive", "uncovered"))


def terminal_requirements(assessment):
    print(f"Requirements: {requirements_summary(assessment)}")
    for row in assessment["requirements"]:
        print(f"{row['id']} {row['status'].upper():12} {row['criterion']}")
        if row["reason"]:
            print(f"  {row['reason']}")
        for case in row["verification"]:
            print(f"  {case['case']}: {case['scenario']} ({case['status']})")
            for trial in case["trials"]:
                if trial["status"] != "passed":
                    print(f"    Trial {trial['trial']}: {trial['status']} · {trial['observed']}")
                    for check in trial["checks"]:
                        if check["status"] != "passed":
                            print(f"      {check['field']}: {check['status']} (observed {check['observed']!r})")


def text(value):
    return escape(str(value))


def check_html(check):
    observed = json.dumps(check["observed"], ensure_ascii=False)
    expected = json.dumps(check["expected"], ensure_ascii=False)
    compare = check["expected_field"]
    if compare:
        expected = f"{compare} ({expected})"
    return (f"<li><code>{text(check['field'])}</code> {text(check['operation'])} {text(expected)}"
            f" · observed {text(observed)} · {text(check['status'])}</li>")


def procedure_html(case):
    header = f"{case['case']} · {case['scenario']} · {case['status']}"
    trials = []
    for trial in case["trials"]:
        checks = "".join(check_html(check) for check in trial["checks"])
        location = f" · logs {trial['logs']}/" if trial["logs"] else ""
        trials.append(f"<li>Trial {text(trial['trial'])} · {text(trial['status'])}{text(location)}"
                      f"<p>{text(trial['observed'])}</p>" + (f"<ul>{checks}</ul>" if checks else "") + "</li>")
    evidence = f"<ul>{''.join(trials)}</ul>" if trials else "<p>No recorded matching trial.</p>"
    return f"<details><summary>{text(header)}</summary>{evidence}</details>"


def requirement_section(assessment):
    rows = []
    for row in assessment["requirements"]:
        components = ", ".join(row["components"]) or "—"
        procedures = "".join(procedure_html(case) for case in row["verification"])
        if not procedures:
            procedures = f"<p>{text(row['reason'])}</p>"
        rows.append(f"<tr><th scope='row'>{text(row['id'])}</th><td>{text(row['status'].title())}</td>"
                    f"<td>{text(row['criterion'])}<p><code>{text(components)}</code></p></td><td>{procedures}</td></tr>")
    model, source = assessment["model"], assessment["source"]
    return f"""<section aria-labelledby="requirements"><h2 id="requirements">Requirements</h2>
<p>{text(requirements_summary(assessment))}</p>
<details><summary>Trace inputs</summary><p>Model {text(model['file'])} · {text(model['tool'])}</p>
<p>Model SHA-256 <code>{text(model['sha256'])}</code></p>
<p>Evidence {text(source['file'])} · SHA-256 <code>{text(source['sha256'])}</code></p></details>
<div class="table" role="region" aria-label="Requirement trace results" tabindex="0">
<table><thead><tr><th scope="col">ID</th><th scope="col">Result</th>
<th scope="col">Acceptance criterion and components</th><th scope="col">Procedure and observed evidence</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div></section>"""


def html_report(report, assessment=None):
    entries = report["results"]
    rows = []
    for entry in entries:
        name = escape(f"{entry['scenario']} #{entry['trial']}")
        status = escape(entry["status"].title())
        boot = escape(boot_label(entry) or "—")
        items = "".join(f"<li>{escape(line)}</li>" for line in details(entry))
        rows.append(f"<tr><th scope='row'>{name}</th><td>{status}</td><td>{boot}</td>"
                    f"<td><details><summary>Evidence</summary><ul>{items}</ul></details></td></tr>")
    trace = requirement_section(assessment) if assessment is not None else ""
    trials_heading = "<h2>Scenario results</h2>" if trace else ""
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
  code {{ overflow-wrap: anywhere; }}
  .table {{ overflow: auto; }}
</style>
<main><h1>Firmware Update Tester validation</h1>
{trace}{trials_heading}
<p>{escape(summary(entries))}</p>
<p>Started {escape(str(report.get('started_at', 'unknown')))} · Host {escape(str(report.get('platform', 'unknown')))}</p>
<div class="table" role="region" aria-label="Validation trial results" tabindex="0">
<table><thead><tr><th scope="col">Scenario</th><th scope="col">Result</th>
<th scope="col">Final boot</th><th scope="col">Checks and logs</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div></main></html>"""
