"""Turn the IR into the flat rows the analysis documents are made of.

Keeping this separate from the writers means the Excel sheets, the Word tables
and any future renderer all describe the integration the same way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from ..model.ir import Integration, Mapping, Step, Transformation
from ..parse.mapping import flow_string

MAPPING_DETAIL_COLUMNS = [
    "S. No", "Taskflow", "TYPE", "SubTask", "Mapping Name",
    "Input fields", "Values", "Path",
    "Source Connection/ Connection Type", "Source Object",
    "Lookup/ Filter (if Any)",
    "Target Connection/ Connection Type", "Target Object",
    "Notes", "Flow",
]

FIELD_LEVEL_COLUMNS = [
    "S. No", "Taskflow", "TYPE", "SubTask", "Mapping Name", "Transformation",
    "Input fields", "Values", "Path", "Notes",
]

#: Where each leg of the integration reads from and writes to, on one row.
CONNECTION_DETAIL_COLUMNS = [
    "S. No", "Taskflow", "Mapping Name", "Schema",
    "Source Connection", "Source Object",
    "Target Connection", "Target Object",
]

#: The designer's Source Fields / Target Fields grids, plus the Field Mapping
#: tab's "Mapped Field" column, in one place.
OBJECT_FIELD_COLUMNS = [
    "S. No", "Taskflow", "Mapping Name", "Transformation", "Side",
    "Field Name", "Type", "Precision", "Scale", "Native Type",
    "Nullable", "Key", "Origin", "Mapped From",
]


@dataclass
class ObjectPair:
    """One source -> target leg of a step."""

    source_connection: str = ""
    source_object: str = ""
    lookup_filter: str = ""
    target_connection: str = ""
    target_object: str = ""
    notes: str = ""


@dataclass
class ParamRow:
    name: str = ""
    value: str = ""
    path: str = ""


# ---------------------------------------------------------------- sheet one

def mapping_detail_rows(integration: Integration) -> List[List[str]]:
    """Rows for the 'Mapping Details' sheet, one per source/target leg."""
    rows: List[List[str]] = []
    for step in integration.steps:
        pairs = _object_pairs(step)
        params = _param_rows(step)
        mapping = step.task.mapping if step.task and step.task.mapping else None
        flow = flow_string(mapping) if mapping else ""
        notes = _step_notes(step)

        count = max(len(pairs), len(params), 1)
        for i in range(count):
            pair = pairs[i] if i < len(pairs) else ObjectPair()
            param = params[i] if i < len(params) else ParamRow()
            rows.append([
                step.seq if i == 0 else "",
                step.title if i == 0 else "",
                step.step_type if i == 0 else "",
                step.task_name if i == 0 else "",
                step.mapping_name if i == 0 else "",
                param.name,
                param.value,
                param.path,
                pair.source_connection,
                pair.source_object,
                pair.lookup_filter,
                pair.target_connection,
                pair.target_object,
                _join(notes if i == 0 else "", pair.notes),
                flow if i == 0 else "",
            ])
    return rows


def _object_pairs(step: Step) -> List[ObjectPair]:
    """Source/target legs for a step.

    Mapping tasks pair each source with the targets reachable from it in the
    mapping graph, so a Router feeding two targets produces two rows - matching
    how the analysis is written by hand.
    """
    task = step.task
    if task is None:
        return []

    if task.task_type == "FILE_LISTENER":
        src = task.source
        if src is None:
            return []
        # A listener has one side - the directory it watches - and no target:
        # it releases the flow rather than writing anything.
        obj = [src.directory] if src.directory else []
        if src.pattern_label:
            obj.append(f"File pattern: {src.pattern_label}")
        notes = [n for n in (task.schedule and f"Polls: {task.schedule}",) if n]
        if src.after_pickup:
            notes.append(f"File after pickup: {src.after_pickup}")
        notes.extend(src.action_properties)
        notes.extend(task.options)
        return [ObjectPair(
            source_connection=src.connection_display,
            source_object="\n".join(obj),
            notes="\n".join(notes),
        )]

    if task.task_type == "MI_TASK":
        src, tgt = task.source, task.target
        if not src and not tgt:
            return []
        # The pickup rules belong with the source they filter; what happens to
        # the file afterwards belongs with the target.
        source_object = []
        if src and src.directory:
            source_object.append(src.directory)
        if src and src.pattern_label:
            source_object.append(f"File pattern: {src.pattern_label}")
        target_object = [tgt.directory] if tgt and tgt.directory else []
        if tgt and tgt.file_exists_action:
            target_object.append(f"If file exists: {tgt.file_exists_action}")

        notes = []
        if src and src.archive_directory:
            notes.append(f"Archive directory: {src.archive_directory}")
        if src and src.after_pickup:
            notes.append(f"Source file after pickup: {src.after_pickup}")
        if src and src.batch_size:
            notes.append(f"Batch size: {src.batch_size}")
        if tgt and tgt.actions:
            notes.append("File operations: " + ", ".join(tgt.actions))
        notes.extend(tgt.action_properties if tgt else [])
        return [ObjectPair(
            source_connection=src.connection_display if src else "",
            source_object="\n".join(source_object),
            target_connection=tgt.connection_display if tgt else "",
            target_object="\n".join(target_object),
            notes="\n".join(notes),
        )]

    mapping = task.mapping
    if mapping is None:
        return []

    # Mapping-wide detail (lookups, router/filter steps) belongs on the step's
    # first row; a source's own filter belongs on that source's row.
    mapping_note = _lookup_filter_note(mapping)
    reach = _reachable_targets(mapping)
    pairs: List[ObjectPair] = []

    for source in mapping.sources:
        source_note = _source_filter_note(source)
        lookup_cell = _join(mapping_note if not pairs else "", source_note)
        targets = reach.get(source.name) or []
        if not targets:
            pairs.append(ObjectPair(
                source_connection=source.connection_display,
                source_object=_object_label(source),
                lookup_filter=lookup_cell,
                notes=_transform_notes(source),
            ))
            continue
        for j, target in enumerate(targets):
            pairs.append(ObjectPair(
                source_connection=source.connection_display if j == 0 else "",
                source_object=_object_label(source) if j == 0 else "",
                lookup_filter=lookup_cell if j == 0 else "",
                target_connection=target.connection_display,
                target_object=_object_label(target),
                notes=_join(_transform_notes(source) if j == 0 else "",
                            _transform_notes(target)),
            ))

    # Targets not fed by any source (rare, but never drop them silently).
    covered = {t.name for ts in reach.values() for t in ts}
    for target in mapping.targets:
        if target.name not in covered:
            pairs.append(ObjectPair(
                target_connection=target.connection_display,
                target_object=_object_label(target),
                notes=_transform_notes(target),
            ))

    # A mapping with neither a source nor a target still has logic worth
    # showing - never return nothing when there is something to say.
    if not pairs and mapping_note:
        pairs.append(ObjectPair(lookup_filter=mapping_note))
    return pairs


def _reachable_targets(mapping: Mapping) -> Dict[str, List[Transformation]]:
    """Targets reachable from each source, following the mapping links."""
    by_name = {t.name: t for t in mapping.transformations}
    adjacency: Dict[str, List[str]] = {}
    for link in mapping.links:
        adjacency.setdefault(link["from"], []).append(link["to"])

    out: Dict[str, List[Transformation]] = {}
    for source in mapping.sources:
        found: List[Transformation] = []
        seen = set()
        stack = list(adjacency.get(source.name, []))
        while stack:
            name = stack.pop(0)
            if name in seen:
                continue
            seen.add(name)
            node = by_name.get(name)
            if node is None:
                continue
            if node.kind == "Target":
                found.append(node)
            stack.extend(adjacency.get(name, []))
        out[source.name] = found
    return out


def _object_label(tx: Transformation) -> str:
    """Object name, or the custom query when the source is a SQL override.

    The schema qualifies the object where the export names one, because two
    schemas holding the same table name is exactly the ambiguity a migration
    cannot afford.
    """
    if tx.custom_query:
        return f"Query: {tx.custom_query}"
    name = tx.object_path or tx.object_name or tx.name
    if tx.db_schema and name:
        name = f"{tx.db_schema}.{name}"
    if tx.dynamic_file_name:
        name = f"{name} (file name built at runtime)"
    return name


def _source_filter_note(source: Transformation) -> str:
    """A source's own read-time filter and ordering."""
    parts = []
    if source.filter_condition:
        parts.append(f"Filter: {source.filter_condition}")
    if source.advanced_filter:
        parts.append(f"Filter: {source.advanced_filter}")
    if source.user_defined_join:
        parts.append(f"User-defined join: {source.user_defined_join}")
    if source.row_limit:
        parts.append(f"Row limit: {source.row_limit}")
    if source.sort_fields:
        parts.append("Sorted by: " + ", ".join(source.sort_fields))
    return "\n".join(parts)


def _lookup_filter_note(mapping: Mapping) -> str:
    """Mapping-wide lookups, filter steps and router conditions.

    Source-attached filters are excluded - they are reported on their own row
    by :func:`_source_filter_note` so each leg reads independently.
    """
    parts: List[str] = []
    for lkp in mapping.lookups:
        detail = [f"Lookup: {lkp.name}"]
        if lkp.connection_display:
            detail.append(f"Connection: {lkp.connection_display}")
        if lkp.object_name:
            detail.append(f"Lookup Object: {lkp.object_name}")
        # A lookup can override its object with SQL of its own, and then the
        # object name alone is misleading about what is actually read.
        if lkp.custom_query:
            detail.append(f"Lookup SQL Override: {lkp.custom_query}")
        if lkp.lookup_conditions:
            detail.append("Condition: " + " AND ".join(str(c) for c in lkp.lookup_conditions))
        if lkp.lookup_return_field:
            detail.append(f"Return: {lkp.lookup_return_field}")
        if lkp.lookup_multiple_match:
            detail.append(f"Multiple Match: {lkp.lookup_multiple_match}")
        if lkp.lookup_unconnected:
            detail.append("Unconnected")
        if lkp.options:
            detail.append("Options: " + ", ".join(lkp.options))
        parts.append("\n".join(detail))

    for tx in mapping.transformations:
        if tx.kind == "Source":
            continue                       # reported on that source's own row
        if tx.filter_condition:
            parts.append(f"Filter ({tx.name}): {tx.filter_condition}")
        if tx.advanced_filter:
            parts.append(f"Filter ({tx.name}): {tx.advanced_filter}")
        for cond in tx.group_expressions:
            parts.append(f"{tx.kind} ({tx.name}): {cond}")
        # Checkboxes ticked on a transformation that is neither an endpoint nor
        # a lookup - a Sorter's "Case Sensitive", say - have nowhere else to be
        # reported: sources and targets carry theirs on their own row, and
        # lookups list theirs above.
        if tx.options and tx.kind != "Lookup":
            parts.append(f"{tx.kind} ({tx.name}) options: " + ", ".join(tx.options))

    # Transformations that shape the data without conditions of their own still
    # belong in the analysis - an Aggregator or Sorter changes the output. Their
    # keys are the whole point, so name them rather than just the step.
    shaping = []
    for tx in mapping.transformations:
        if tx.kind not in ("Aggregator", "Sorter", "Joiner", "Union",
                           "Normalizer", "Rank", "Deduplicate"):
            continue
        label = f"{tx.kind} ({tx.name})"
        if tx.sort_fields:
            label += ": sorted by " + ", ".join(tx.sort_fields)
        if tx.group_by_fields:
            label += ": grouped by " + ", ".join(tx.group_by_fields)
        shaping.append(label)
    if shaping:
        parts.append("Transformations: " + "; ".join(shaping))
    return "\n".join(parts)


def _transform_notes(tx: Transformation) -> str:
    parts = []
    if tx.pre_sql:
        parts.append(f"Pre SQL: {tx.pre_sql}")
    if tx.post_sql:
        parts.append(f"Post SQL: {tx.post_sql}")
    if tx.write_operations:
        parts.append("Operation: " + ", ".join(tx.write_operations))
    if tx.truncate_target:
        parts.append("Truncate target: Yes")
    if tx.update_strategy:
        parts.append(f"Update Strategy: {tx.update_strategy}")
    if tx.update_columns:
        parts.append("Update Columns: " + ", ".join(tx.update_columns))
    if tx.sort_fields:
        parts.append("Sorted by: " + ", ".join(tx.sort_fields))
    if tx.group_by_fields:
        parts.append("Grouped by: " + ", ".join(tx.group_by_fields))
    if tx.file_format:
        parts.append(f"File format: {tx.file_format}")
    # Checkboxes ticked in the designer - only the enabled ones.
    if tx.options:
        parts.append("Options: " + ", ".join(tx.options))
    return "\n".join(parts)


def _step_notes(step: Step) -> str:
    parts = []
    if step.task and step.task.description:
        parts.append(step.task.description.strip())
    if step.task and step.task.parameter_file:
        parts.append(f"Parameter file: {step.task.parameter_file}")
    if step.branch:
        parts.append(f"Path: {step.branch}")
    if step.on_error:
        parts.append(step.on_error)
    ticked = list(step.options) + list(step.task.options if step.task else [])
    if ticked:
        parts.append("Settings: " + ", ".join(dict.fromkeys(ticked)))
    return "\n".join(dict.fromkeys(p for p in parts if p))


def _param_rows(step: Step) -> List[ParamRow]:
    """Step parameters plus the task's in-out parameters."""
    rows = [ParamRow(p.name, p.value, p.path) for p in step.parameters]
    if step.task:
        for p in step.task.in_out_parameters:
            rows.append(ParamRow(
                p.name, p.value,
                f"{step.task_name} -> Inout -> {p.name}",
            ))
    return rows


# ---------------------------------------------------------------- sheet two

def field_level_rows(integration: Integration) -> List[List[str]]:
    """Rows for the 'Field Values' sheet: expressions and parameters.

    Each row names the transformation it belongs to, so an expression, a sort
    key and a target column mapping can be told apart at a glance.
    """
    rows: List[List[str]] = []
    for step in integration.steps:
        # (transformation, field, value, path, note)
        entries: List[Tuple[str, str, str, str, str]] = []

        for p in _param_rows(step):
            entries.append(("", p.name, p.value, p.path, ""))

        mapping = step.task.mapping if step.task and step.task.mapping else None
        if mapping:
            for tx in mapping.transformations:
                for f in tx.expression_fields:
                    note = "Variable field" if f.field_type == "VARIABLE" else tx.kind
                    entries.append((tx.name, f.name, f.expression, "", note))

                # Ordering and grouping are field-level logic too: they decide
                # which rows survive and in what order they land.
                for key in tx.sort_fields:
                    name, _, direction = key.partition(" (")
                    entries.append((tx.name, name.strip(),
                                    direction.rstrip(")") or "Ascending", "",
                                    f"{tx.kind} sort key"))
                for name in tx.group_by_fields:
                    entries.append((tx.name, name, "Group by", "",
                                    f"{tx.kind} group-by field"))

            # Column-level lineage: which field lands in which target column.
            for target in mapping.targets:
                for fm in target.field_mappings:
                    entries.append((
                        target.name,
                        fm.from_field,
                        f"→ {fm.to_field}",
                        "",
                        f"Target column · {target.object_name or target.name}",
                    ))

        if not entries:
            continue

        for i, (transformation, name, value, path, note) in enumerate(entries):
            rows.append([
                step.seq if i == 0 else "",
                step.title if i == 0 else "",
                step.step_type if i == 0 else "",
                step.task_name if i == 0 else "",
                step.mapping_name if i == 0 else "",
                transformation, name, value, path, note,
            ])
    return rows


def connection_detail_rows(integration: Integration) -> List[List[str]]:
    """Rows for the 'Connection Details' sheet.

    One row per source -> target leg, and one per lookup, with every cell
    filled: unlike the Mapping Details sheet, which blanks repeated values so a
    long sheet stays readable, each row here has to stand on its own so the
    sheet can be sorted and filtered by connection.
    """
    schemas = {c.name: c.schema_label for c in integration.connections}
    rows: List[List[str]] = []

    for step in integration.steps:
        task = step.task
        if task is None:
            continue

        if task.task_type == "FILE_LISTENER":
            src = task.source
            rows.append([
                step.seq, step.title, "", "",
                src.connection_display if src else "",
                _listener_endpoint(task),
                "", "",
            ])
            continue

        if task.task_type == "MI_TASK":
            src, tgt = task.source, task.target
            rows.append([
                step.seq, step.title, "", "",
                src.connection_display if src else "",
                _file_endpoint(src),
                tgt.connection_display if tgt else "",
                _file_endpoint(tgt),
            ])
            continue

        mapping = task.mapping
        if mapping is None:
            continue

        reach = _reachable_targets(mapping)
        for source in mapping.sources:
            for target in reach.get(source.name) or [None]:
                rows.append([
                    step.seq, step.title, mapping.name,
                    _schema_label(schemas, source, target),
                    source.connection_display, _object_label(source),
                    target.connection_display if target else "",
                    _object_label(target) if target else "",
                ])

        # Targets nothing feeds, then lookups - each reads through a connection
        # of its own, which a migration has to account for.
        covered = {t.name for ts in reach.values() for t in ts}
        for target in mapping.targets:
            if target.name not in covered:
                rows.append([
                    step.seq, step.title, mapping.name,
                    _schema_label(schemas, None, target),
                    "", "", target.connection_display, _object_label(target),
                ])
        for lookup in mapping.lookups:
            rows.append([
                step.seq, step.title, f"{mapping.name} (Lookup {lookup.name})",
                _schema_label(schemas, lookup, None),
                lookup.connection_display, _object_label(lookup), "", "",
            ])

        # A web-service call reaches outside the mapping through a business
        # service, so it owns a connection no source or target column shows.
        # It sits in the target columns because the mapping sends to it.
        for service in mapping.web_services:
            rows.append([
                step.seq, step.title,
                f"{mapping.name} (Web service {service.name})", "", "", "",
                service.connection_display, service.operation_label,
            ])
    return rows


def _listener_endpoint(task) -> str:
    """The directory a file listener watches, with pattern and polling."""
    src = task.source
    parts = [src.directory] if src and src.directory else []
    if src and src.pattern_label:
        parts.append(f"File pattern: {src.pattern_label}")
    if task.schedule:
        parts.append(f"Polls: {task.schedule}")
    return "\n".join(parts)


def _file_endpoint(side) -> str:
    """A mass-ingestion directory, with the pattern that selects files in it."""
    if side is None:
        return ""
    parts = [side.directory] if side.directory else []
    if getattr(side, "pattern_label", ""):
        parts.append(f"File pattern: {side.pattern_label}")
    return "\n".join(parts)


def _schema_label(schemas: Dict[str, str], source: Optional[Transformation],
                  target: Optional[Transformation]) -> str:
    """The schema this leg works in.

    Usually one schema serves both ends, and that is what an analyst writes
    down. Where the two differ, both are named rather than picking one and
    quietly losing the other.
    """
    names = []
    for tx in (source, target):
        if tx is None:
            continue
        name = tx.db_schema or schemas.get(tx.connection_name, "")
        if name and name not in names:
            names.append(name)
    return " → ".join(names)


def object_field_rows(integration: Integration) -> List[List[str]]:
    """Rows for the 'Source & Target Fields' sheet.

    One row per column of every source, target and lookup object - the same
    grid the IICS designer shows under Source Fields / Target Fields, with the
    incoming field each target column is wired to.
    """
    rows: List[List[str]] = []
    seen_mappings = set()

    for step in integration.steps:
        mapping = step.task.mapping if step.task and step.task.mapping else None
        if not mapping or mapping.name in seen_mappings:
            continue
        seen_mappings.add(mapping.name)

        first_of_mapping = True
        for tx in mapping.transformations:
            if not tx.fields:
                continue
            for i, f in enumerate(tx.fields):
                rows.append([
                    step.seq if first_of_mapping else "",
                    step.title if first_of_mapping else "",
                    mapping.name if first_of_mapping else "",
                    tx.name if i == 0 else "",
                    tx.kind if i == 0 else "",
                    f.name,
                    f.data_type,
                    "" if f.precision is None else str(f.precision),
                    "" if f.scale is None else str(f.scale),
                    f.native_type,
                    "Yes" if f.nullable else "No",
                    "Yes" if f.is_key else "",
                    f.origin,
                    f.mapped_from,
                ])
                first_of_mapping = False
    return rows


def _join(*parts: str) -> str:
    return "\n".join(p for p in parts if p)
