"""Assemble parsed assets into a single :class:`Integration`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional

from ..extract.package import ExportPackage
from ..model.ir import (Connection, Integration, Mapping, Step, Task,
                        TaskParameter, WebService)
from . import assets as asset_parsers
from .mapping import parse_mapping
from .process import parse_ai_connection, parse_process
from .taskflow import parse_taskflow


def build_integration(package: ExportPackage,
                      image_dir: Optional[Path] = None) -> Integration:
    """Parse every asset in ``package`` and wire the references together."""
    integration = Integration()
    integration.warnings.extend(package.warnings)
    warnings = integration.warnings

    # An Application Integration export shares none of its vocabulary with a
    # Data Integration one, so it is read by its own parser rather than by
    # threading a second shape through every step below.
    if package.by_type("PROCESS") and not _has_data_integration_assets(package):
        _build_from_processes(package, integration, warnings)
        _derive_defaults(integration)
        return integration

    # 1. Connections first - mappings resolve their adapters against these.
    for asset in package.by_type("Connection"):
        conn = asset_parsers.parse_connection(asset)
        if conn:
            integration.connections.append(conn)
        else:
            warnings.append(f"{asset.name}: could not read connection.json")
    conn_index = asset_parsers.build_connection_index(integration.connections)

    # 2. Business services - the REST/SOAP endpoints mappings call mid-stream.
    #    Read before the mappings so each mapping can claim the ones it names.
    services_by_guid: Dict[str, WebService] = {}
    for asset in package.by_type("BSERVICE"):
        service = asset_parsers.parse_business_service(asset)
        if service is None:
            warnings.append(f"{asset.name}: could not read businessService.json")
            continue
        # parse_business_service leaves the raw connection GUID in conn_name;
        # only here is the connection index available to resolve it.
        conn = conn_index.get(service.conn_name)
        if conn is not None:
            service.conn_name, service.conn_type = conn.name, conn.conn_type
        else:
            warnings.append(
                f"Business service '{service.name}' uses connection "
                f"{service.conn_name}, which is not in this package")
            service.conn_name, service.conn_type = "", ""
        if service.guid:
            services_by_guid[service.guid] = service

    # 3. Mappings (the transformation graphs).
    mappings_by_guid: Dict[str, "object"] = {}
    mappings_by_name: Dict[str, "object"] = {}
    for asset in package.by_type("DTEMPLATE"):
        mapping = parse_mapping(asset, conn_index, image_dir, warnings)
        integration.mappings.append(mapping)
        if mapping.guid:
            mappings_by_guid[mapping.guid] = mapping
        mappings_by_name[mapping.name] = mapping

    _attach_web_services(integration.mappings, services_by_guid, warnings)

    # 4. Tasks, linked to their mapping.
    tasks_by_name: Dict[str, Task] = {}
    for asset in package.by_type("MTT"):
        task = asset_parsers.parse_mapping_task(asset)
        if not task:
            warnings.append(f"{asset.name}: could not read mtTask.json")
            continue
        ref = getattr(task, "_mapping_ref", "")
        task.mapping = mappings_by_guid.get(ref) or mappings_by_name.get(
            _mapping_name_for(task.name)
        )
        if task.mapping is None and ref:
            warnings.append(
                f"{task.name}: mapping {ref} is not in this package by reference"
                + (" or by name" if task.name else "")
            )
        integration.tasks.append(task)
        tasks_by_name[task.name] = task

    # A task whose reference and name both missed, in a package holding exactly
    # one task and one mapping, has only one thing it could possibly run. That
    # is elimination, not a guess - but say so, because it is not what the
    # export actually stated.
    _link_by_elimination(integration, warnings)

    for asset in package.by_type("MI_TASK"):
        task = asset_parsers.parse_mass_ingestion(asset)
        if not task:
            warnings.append(f"{asset.name}: could not read MI_TASK payload")
            continue
        integration.tasks.append(task)
        tasks_by_name[task.name] = task

    for asset in package.by_type("MI_FILE_LISTENER"):
        task = asset_parsers.parse_file_listener(asset)
        if not task:
            warnings.append(f"{asset.name}: could not read file listener payload")
            continue
        integration.tasks.append(task)
        tasks_by_name[task.name] = task

    # 5. Taskflow - gives execution order and step-level parameters.
    taskflows = package.by_type("TASKFLOW")
    if taskflows:
        root = _root_taskflow(package, taskflows)
        others = [t for t in taskflows if t is not root]

        meta, steps = parse_taskflow(root.path, warnings)
        integration.meta = meta
        integration.steps = steps
        _resolve_step_tasks(steps, tasks_by_name, warnings, package)

        # Every other taskflow in the package is documented too, continuing the
        # sequence under its own label. Analysing only the first left the
        # mappings the others call unreached, and every expression, column
        # mapping and sort key inside them went unreported - the package looked
        # half-parsed when it had simply been half-read.
        for offset, asset in enumerate(sorted(others, key=lambda a: a.name), start=1):
            sub_meta, sub_steps = parse_taskflow(asset.path, warnings)
            if not sub_steps:
                continue
            for step in sub_steps:
                step.seq = f"S{offset}.{step.seq}"
                step.branch = step.branch or asset.name
                step.depth += 1
            _resolve_step_tasks(sub_steps, tasks_by_name, warnings, package)
            integration.steps.extend(sub_steps)

        if others:
            warnings.append(
                "Package holds %d taskflows and all are documented: '%s' "
                "first, the rest after it as S1-S%d (%s). They are separate "
                "orchestrations unless one calls another, so read each "
                "sequence on its own."
                % (len(taskflows), root.name, len(others),
                   ", ".join(sorted(a.name for a in others)))
            )

    integration.meta.project = package.project_name
    integration.meta.folder = package.project_name
    integration.meta.source_org = package.metadata.get("sourceOrgName", "")
    if not integration.meta.taskflow_name and taskflows:
        integration.meta.taskflow_name = taskflows[0].name

    # 5. A package with no taskflow still has to be documented.
    if not integration.steps:
        _document_without_a_taskflow(integration, warnings)
        if not integration.meta.taskflow_name:
            integration.meta.taskflow_name = _package_name(package, integration)

    _derive_defaults(integration)
    return integration


def _document_without_a_taskflow(integration: Integration,
                                 warnings: List[str]) -> None:
    """Give a package with no taskflow something to document.

    IICS exports a single asset as readily as a whole orchestration, so a
    package is often just one mapping, or a mapping task and the mapping it
    runs, with nothing to sequence them. Every renderer works from steps, so
    without this the workbook and the document come out empty - which is
    exactly what a single-mapping export used to produce.

    The assets are listed in name order. That is not execution order, and the
    Parse Report says so rather than leaving a reader to assume otherwise.
    """
    step_types = {"MCT": "Mapping Task", "MI_TASK": "Mass Ingestion Task"}
    steps: List[Step] = []

    for task in sorted(integration.tasks, key=lambda t: t.name):
        steps.append(Step(
            seq="", title=task.name,
            step_type=step_types.get(task.task_type, task.task_type or "Task"),
            task_name=task.name, task=task,
        ))

    # A mapping exported on its own has no task to run it. Wrap it so the
    # renderers see the shape they see everywhere else; the wrapper is
    # scaffolding, not an asset, so it is deliberately not added to
    # integration.tasks - the Parse Report should still say zero tasks.
    already = {id(t.mapping) for t in integration.tasks if t.mapping}
    for mapping in sorted(integration.mappings, key=lambda m: m.name):
        if id(mapping) in already:
            continue
        steps.append(Step(
            seq="", title=mapping.name, step_type="Mapping",
            task=Task(name=mapping.name, task_type="MAPPING", guid=mapping.guid,
                      description=mapping.description, mapping=mapping),
        ))

    if not steps:
        return

    for number, step in enumerate(steps, start=1):
        step.seq = str(number)
    integration.steps = steps

    warnings.append(
        f"This package contains no taskflow, so there is no execution order to "
        f"report. The {len(steps)} asset(s) it does contain are documented "
        f"below in name order - do not read that as the order they run in."
    )


def _package_name(package: ExportPackage, integration: Integration) -> str:
    """What to call a package that has no taskflow to take a name from.

    IICS stamps the export with the name of whatever was selected, suffixed
    with a timestamp, so that is the most faithful answer available.
    """
    exported = str(package.metadata.get("name", "") or "")
    exported = re.sub(r"-\d{10,}$", "", exported)
    if exported:
        return exported
    if len(integration.tasks) == 1:
        return integration.tasks[0].name
    if len(integration.mappings) == 1:
        return integration.mappings[0].name
    return package.project_name or ""


#: Prefixes teams put on a mapping task that runs mapping ``m_<name>``. IICS
#: does not impose one, so several are in use across a single estate; longest
#: first so ``mct_`` is never read as a shorter prefix.
_TASK_PREFIXES = ("mctt_", "mct_", "mtt_", "mt_", "t_")


def _mapping_name_for(task_name: str) -> str:
    """``mct_FOO`` / ``mt_FOO`` conventionally run mapping ``m_FOO``."""
    for prefix in _TASK_PREFIXES:
        if task_name.startswith(prefix):
            return "m_" + task_name[len(prefix):]
    return task_name


def _link_by_elimination(integration: Integration, warnings: List[str]) -> None:
    """Link the only task to the only mapping when nothing else matched.

    A package built around one mapping task is the common single-integration
    export. If its ``mappingId`` points at a GUID the export did not carry and
    the naming convention does not match either, there is still exactly one
    mapping it can be running.
    """
    unlinked = [t for t in integration.tasks
                if t.task_type == "MCT" and t.mapping is None]
    if len(unlinked) != 1 or len(integration.mappings) != 1:
        return
    mapping = integration.mappings[0]
    if any(t.mapping is mapping for t in integration.tasks):
        return

    unlinked[0].mapping = mapping
    warnings.append(
        f"{unlinked[0].name} does not name its mapping in a way this package "
        f"can resolve, so it has been matched to '{mapping.name}' - the only "
        f"mapping present. Confirm that is the mapping it runs."
    )


def _derive_defaults(integration: Integration) -> None:
    """Fill metadata that is safely derivable from the package itself."""
    meta = integration.meta

    # Only the taskflow's own description describes the integration. A step's
    # description describes that step, so it is left for AI or a human rather
    # than passed off as the integration's business purpose.
    #
    # The exception is a package that is a single asset: there the asset's
    # description is not one step's description among many, it is the whole of
    # what this package does.
    if not meta.description and len(integration.steps) == 1:
        only = integration.steps[0]
        described = only.task.description if only.task else ""
        meta.description = described or (
            only.task.mapping.description if only.task and only.task.mapping else ""
        )

    if not meta.display_name:
        meta.display_name = meta.taskflow_name

    # Error handling is stated by the taskflow's fault handlers.
    modes = {s.on_error for s in integration.steps if s.on_error}
    if modes and not meta.error_handling:
        meta.error_handling = "\n".join(sorted(modes))

    if not meta.current_status:
        meta.current_status = (
            "Active" if meta.publication_status == "published" else meta.publication_status
        )


# ------------------------------------------------- Application Integration

def _has_data_integration_assets(package: ExportPackage) -> bool:
    return any(package.by_type(t) for t in ("TASKFLOW", "DTEMPLATE", "MTT", "MI_TASK"))


def _build_from_processes(package: ExportPackage,
                          integration: Integration,
                          warnings: List[str]) -> None:
    """Document a package of Application Integration processes.

    The package holds the process that was exported plus every process it
    calls. The exported one becomes the integration; the others are its
    subprocesses and are documented after it, each step labelled with the
    process it belongs to so a reader can tell the shared logging routines
    from the integration's own flow.
    """
    for asset in package.by_type("AI_CONNECTION"):
        conn = parse_ai_connection(asset.path)
        if conn:
            integration.connections.append(conn)
        else:
            warnings.append(f"{asset.name}: could not read connection definition")

    processes = package.by_type("PROCESS")
    root = _root_process(package, processes, warnings)
    others = [p for p in processes if p is not root]

    meta, steps, mappings, tasks = parse_process(root.path, warnings)
    integration.meta = meta
    integration.steps = steps
    integration.mappings = mappings
    integration.tasks = tasks

    # Shared subprocesses, each continuing the sequence under its own label.
    for offset, asset in enumerate(sorted(others, key=lambda a: a.name), start=1):
        sub_meta, sub_steps, sub_mappings, sub_tasks = parse_process(
            asset.path, warnings)
        if not sub_steps:
            continue
        for step in sub_steps:
            step.seq = f"S{offset}.{step.seq}"
            step.branch = step.branch or asset.name
            step.depth += 1
        integration.steps.extend(sub_steps)
        integration.mappings.extend(sub_mappings)
        integration.tasks.extend(sub_tasks)

    integration.meta.project = _process_project(root, package)
    integration.meta.folder = integration.meta.project
    integration.meta.source_org = package.metadata.get("sourceOrgName", "")
    if not integration.meta.taskflow_name:
        integration.meta.taskflow_name = _package_name(package, integration)

    if others:
        warnings.append(
            "Subprocesses documented after the main flow, sequence S1-S%d: %s"
            % (len(others), ", ".join(sorted(a.name for a in others)))
        )

    _note_unexported_connections(integration, warnings)


def _note_unexported_connections(integration: Integration,
                                 warnings: List[str]) -> None:
    """Name endpoints the process calls whose connection was left behind.

    A process references its connections by name; exporting the process does
    not pull them in. Those endpoints are real - they appear in the Connection
    Details sheet - but their host, schema and credentials are not in this
    package, and a migration planned without them would be planned short.
    """
    defined = {c.name for c in integration.connections}
    referenced: Dict[str, str] = {}
    for mapping in integration.mappings:
        for tx in mapping.transformations:
            if tx.connection_name and tx.connection_name not in defined:
                referenced.setdefault(tx.connection_name, tx.object_name)

    if not referenced:
        return

    for name in sorted(referenced):
        integration.connections.append(Connection(
            name=name,
            conn_type="referenced only - definition not in this export",
        ))
    warnings.append(
        "%d connection(s) are used by this process but their definitions were "
        "not exported, so host, schema and credentials are unknown: %s"
        % (len(referenced), ", ".join(sorted(referenced)))
    )


def _root_process(package: ExportPackage,
                  processes: List,
                  warnings: List[str]):
    """The process the package was exported for.

    The export is stamped with the selected asset's name, so that settles it
    outright. Failing that, the root is the one no other process calls - a
    subprocess is always referenced by its caller.
    """
    exported = re.sub(r"-\d{10,}$", "", str(package.metadata.get("name", "") or ""))
    for asset in processes:
        if asset.name == exported:
            return asset

    called = set()
    for asset in processes:
        try:
            text = asset.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in re.finditer(r"<\w*:?subflowPath>([^<]+)<", text):
            called.add(match.group(1).strip())

    roots = [a for a in processes if a.name not in called]
    if len(roots) == 1:
        return roots[0]
    if roots:
        warnings.append(
            "Package holds %d processes that nothing calls (%s); '%s' was "
            "documented as the integration"
            % (len(roots), ", ".join(sorted(a.name for a in roots)), roots[0].name)
        )
        return roots[0]
    return processes[0]


def _process_project(asset, package: ExportPackage) -> str:
    """The project a process lives in, from its path in the export."""
    path = (asset.obj_path or "").strip("/")
    if path.startswith("Explore/"):
        path = path[len("Explore/"):]
    return path.split("/")[0] if path else package.project_name


def _attach_web_services(mappings: List[Mapping],
                         services_by_guid: Dict[str, WebService],
                         warnings: List[str]) -> None:
    """Give each mapping the business services it names.

    The reference is by GUID and lives on the mapping, not on the service, so
    the link can only be made once both have been read.
    """
    for mapping in mappings:
        for guid in getattr(mapping, "_bservice_refs", ()) or ():
            service = services_by_guid.get(guid)
            if service is None:
                warnings.append(
                    f"{mapping.name}: calls business service {guid}, which is "
                    f"not in this package")
                continue
            if service not in mapping.web_services:
                mapping.web_services.append(service)


def _resolve_step_tasks(steps: List[Step], tasks_by_name: Dict[str, Task],
                        warnings: List[str],
                        package: Optional[ExportPackage] = None) -> None:
    """Point each step at the task asset it runs.

    A taskflow writes the step's "Task Name" whether or not it names an asset:
    a command step or a file-watch step puts its own label there. The package
    settles it. A value naming nothing is a label, and is kept as a parameter
    so the step still reads correctly - reporting it as an unresolved task
    reference would be wrong, and dropping it would lose what the step does.
    """
    declared = package.object_types if package is not None else {}
    unreadable: Dict[str, str] = {}

    for step in steps:
        name = step.task_name
        if not name:
            continue

        step.task = tasks_by_name.get(name)
        if step.task is not None:
            continue

        obj_type = declared.get(name)
        if obj_type:
            # The package holds it; this parser cannot read that type yet.
            unreadable.setdefault(name, obj_type)
            continue

        if declared:
            step.parameters.insert(0, TaskParameter(
                name="Step label", value=name, path=step.title, source="label"))
            step.task_name = ""
        else:
            warnings.append(
                f"Step '{step.title}': task {name} not in package"
            )

    for name in sorted(unreadable):
        warnings.append(
            f"Step reference '{name}' is a {unreadable[name]} asset in this "
            f"package that could not be read, so what it does is not described"
        )


def _root_taskflow(package: ExportPackage, taskflows: List):
    """The taskflow the package was exported for.

    The export is stamped with the selected asset's name, so that settles it.
    Failing that, the root is the one no other taskflow runs as a subtaskflow -
    a child is always named by its parent.
    """
    exported = re.sub(r"-\d{10,}$", "", str(package.metadata.get("name", "") or ""))
    for asset in taskflows:
        if asset.name == exported:
            return asset

    names = {a.name for a in taskflows}
    called = set()
    for asset in taskflows:
        try:
            text = asset.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for other in names - {asset.name}:
            if other in text:
                called.add(other)

    roots = [a for a in taskflows if a.name not in called]
    return roots[0] if roots else taskflows[0]
