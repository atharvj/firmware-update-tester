"""Join the validated SysML model to observations from the QEMU test runner."""

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from qemu_guest import ROOT

VERSION = "v0.13.0"
MODEL = ROOT / "model/firmware-update.sysml"
PROCEDURES = ROOT / "model/verification.json"
TOOL = ROOT / f".work/tools/opensysml-{VERSION}/sysml"
MISSING = object()
OPERATIONS = {"eq", "min", "below", "present", "same", "differs"}


def sysml(*args):
    program = os.environ.get("FUT_SYSML") or (str(TOOL) if TOOL.is_file() else "sysml")
    if not shutil.which(program):
        raise ValueError("Install the pinned SysML tool with scripts/fetch-sysml.sh or set FUT_SYSML.")
    result = subprocess.run([program, *args], capture_output=True, text=True, timeout=45)
    if result.returncode:
        diagnostic = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        raise ValueError(f"OpenSysML exited {result.returncode}:\n{diagnostic}")
    return result.stdout


def render_view(view, model=MODEL):
    with tempfile.TemporaryDirectory() as directory:
        diagram = Path(directory) / "view.mmd"
        sysml("-no-record-cache", "-strict", "-render", f"FirmwareUpdate::{view}",
              "-render-form", "mermaid", "-o", diagram, model)
        return diagram.read_text()


def export_model(model):
    if sysml("-version").splitlines()[0] != f"sysml {VERSION}":
        raise ValueError(f"Use OpenSysML {VERSION}; the trace reader expects its API JSON shape.")
    # Validate separately so a failed syntax/semantic check can never yield trace results.
    sysml("-no-record-cache", "-strict", "-validate", model)
    with tempfile.TemporaryDirectory() as directory:
        export = Path(directory) / "model.json"
        sysml("-no-record-cache", "-strict", "-convert", "api-json", "-o", export, model)
        return json.loads(export.read_text())


def ref(element, name):
    return (element.get(name) or {}).get("@id")


def model_index(elements):
    by_id = {element["@id"]: element for element in elements}
    requirements = {}
    component_names = {
        element["qualifiedName"].removeprefix("FirmwareUpdate::").replace("::", ".")
        for element in elements if element["@type"] == "PartUsage" and "qualifiedName" in element
    }
    declared_cases = {
        element["@id"]: element["declaredName"] for element in elements
        if element["@type"] == "VerificationCaseUsage" and ref(element, "owner") == "FirmwareUpdate"
    }
    documentation = {ref(element, "owner"): element["body"].strip()
                     for element in elements if element["@type"] == "Documentation"}
    for element in elements:
        if element["@type"] != "RequirementUsage" or ref(element, "owner") != "FirmwareUpdate":
            continue
        identifier = element.get("declaredShortName") or ""
        if not re.fullmatch(r"FUT-\d{3}", identifier) or identifier in requirements:
            raise ValueError(f"Requirement needs a unique FUT-NNN identifier: {identifier!r}")
        criterion = documentation.get(element["@id"])
        if not criterion:
            raise ValueError(f"{identifier} has no acceptance criterion in the model.")
        requirements[identifier] = {"id": identifier, "name": element["declaredName"],
                                    "criterion": criterion, "components": []}
    identifiers = {element["@id"]: element["declaredShortName"] for element in elements
                   if element["@type"] == "RequirementUsage" and ref(element, "owner") == "FirmwareUpdate"}

    cases = {name: set() for name in declared_cases.values()}
    for element in elements:
        if element["@type"] == "SatisfyRequirementUsage":
            requirement = identifiers.get(ref(element, "references"))
            subject = element.get("subject")
            if not requirement or subject not in component_names:
                raise ValueError("A SysML satisfy relationship needs a modeled requirement and component.")
            requirements[requirement]["components"].append(subject)
        if element["@type"] == "RequirementVerificationMembership":
            objective = by_id[ref(element, "owner")]
            case = declared_cases.get(ref(objective, "owner"))
            verified = by_id[ref(element, "memberElement")]
            requirement = identifiers.get(ref(verified, "references"))
            if not case or not requirement:
                raise ValueError("A SysML verify relationship needs a modeled case and requirement.")
            cases[case].add(requirement)
    return requirements, cases


def catalog(scenarios, model=MODEL, procedures=PROCEDURES):
    requirements, modeled_cases = model_index(export_model(model))
    mapping = json.loads(procedures.read_text())
    checks, cases, deferred = (mapping[key] for key in ("checks", "procedures", "deferred"))
    referenced = set(deferred)
    for case in cases.values():
        referenced.update(case["requirements"])
    if missing := referenced - requirements.keys():
        raise ValueError(f"Missing modeled requirements: {', '.join(sorted(missing))}")
    if missing := requirements.keys() - referenced:
        raise ValueError(f"Requirements without verification coverage: {', '.join(sorted(missing))}")
    if cases.keys() != modeled_cases.keys():
        unknown = cases.keys() ^ modeled_cases.keys()
        raise ValueError(f"Verification cases missing from model or procedures: {', '.join(sorted(unknown))}")
    for group, criteria in checks.items():
        if not criteria or any(len(c) != 3 or not isinstance(c[0], str) or c[1] not in OPERATIONS
                               for c in criteria):
            raise ValueError(f"Invalid evidence criteria: {group}")
    for name, entry in cases.items():
        scenario = entry["scenario"]
        if scenario not in scenarios or scenarios[scenario][0] == "unsupported":
            raise ValueError(f"{name} needs an executable scenario; got {scenario!r}.")
        links = entry["requirements"]
        if links.keys() != modeled_cases[name] or not links:
            raise ValueError(f"{name} procedure requirements differ from its SysML verify links.")
        for requirement, groups in links.items():
            if (not groups or any(group not in checks for group in groups)
                    or not requirements[requirement]["components"] or requirement in deferred):
                raise ValueError(f"Missing or invalid evidence coverage for {requirement} in {name}.")
    if any(not isinstance(reason, str) or not reason.strip() for reason in deferred.values()):
        raise ValueError("Deferred requirements need a reason.")
    return {"requirements": requirements, "cases": cases, "checks": checks, "deferred": deferred,
            "model": {"tool": f"OpenSysML {VERSION}", "file": model.name,
                      "sha256": sha256(model.read_bytes()).hexdigest()}}


def observation(value, path):
    if not path:
        return value
    key, *tail = path
    if key == "*" and isinstance(value, list):
        items = [observation(item, tail) for item in value]
        return MISSING if any(item is MISSING for item in items) else items
    if isinstance(value, dict) and key in value:
        return observation(value[key], tail)
    if isinstance(value, list) and key.isdecimal() and int(key) < len(value):
        return observation(value[int(key)], tail)
    return MISSING


def evaluate(criterion, trial):
    field, operation, wanted = criterion
    observed = observation(trial, field.split("."))
    expected = observation(trial, wanted.split(".")) if operation in ("same", "differs") else wanted
    absent = observed is MISSING or expected is MISSING
    if absent:
        passed = None
    elif operation == "present":
        passed = bool(observed) is wanted
    elif operation in ("eq", "same"):
        passed = observed == expected
    elif operation == "differs":
        passed = observed != expected
    else:
        passed = type(observed) in (int, float) and type(expected) in (int, float) and (
            observed >= expected if operation == "min" else observed < expected)
    return {"field": field, "operation": operation, "expected": None if expected is MISSING else expected,
            "expected_field": wanted if operation in ("same", "differs") else None,
            "observed": None if observed is MISSING else observed,
            "status": "missing" if passed is None else ("passed" if passed else "failed")}


def trial_evidence(trial, criteria):
    status = trial["status"]
    observations = [evaluate(criterion, trial) for criterion in criteria] if status == "passed" else []
    if status == "passed":
        states = {item["status"] for item in observations}
        status = ("failed" if "failed" in states else "inconclusive" if "missing" in states else "passed")
    elif status != "failed":
        status = "not-run"
    return {"trial": trial["trial"], "status": status, "logs": trial.get("logs"),
            "observed": trial.get("actual"), "checks": observations}


def worst_status(statuses):
    return next(status for status in ("failed", "inconclusive", "not-run", "passed") if status in statuses)


def assess(mapping, report):
    trials = defaultdict(list)
    for trial in report["results"]:
        trials[trial["scenario"]].append(trial)
    procedures = defaultdict(list)
    for name, case in mapping["cases"].items():
        scenario = case["scenario"]
        for requirement, groups in case["requirements"].items():
            criteria = [item for group in groups for item in mapping["checks"][group]]
            evidence = [trial_evidence(trial, criteria) for trial in trials[scenario]]
            status = worst_status({item["status"] for item in evidence}) if evidence else "not-run"
            procedures[requirement].append({"case": name, "scenario": scenario, "status": status,
                                            "trials": evidence})
    rows = []
    for identifier, requirement in mapping["requirements"].items():
        links = procedures[identifier]
        outcome = worst_status({case["status"] for case in links}) if links else "uncovered"
        rows.append({**requirement, "status": outcome, "verification": links,
                     "reason": mapping["deferred"].get(identifier)})
    return {"model": mapping["model"], "requirements": rows}


def verification_exit(assessment, strict_coverage=False):
    statuses = {row["status"] for row in assessment["requirements"]}
    if "failed" in statuses:
        return 1
    if (statuses & {"not-run", "inconclusive"}) or (strict_coverage and "uncovered" in statuses):
        return 2
    return 0
