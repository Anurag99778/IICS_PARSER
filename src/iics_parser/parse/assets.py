"""Parsers for the non-graph assets: connections, mapping tasks, mass ingestion."""

from __future__ import annotations

from typing import Dict, List, Optional

from ..extract.package import Asset
from ..model.ir import (Connection, FileOperation, Task, TaskParameter,
                        WebService)


#: Internal connector names -> the label people use in the analysis documents.
_CONNECTION_TYPE_ALIASES = {
    "csvfile": "Flat File",
    "flatfile": "Flat File",
    "sqlserver": "SQL Server",
    "local": "Local Folder",
}


def connection_type_label(raw: str) -> str:
    """Normalise a connector type to its user-facing name."""
    return _CONNECTION_TYPE_ALIASES.get((raw or "").strip().lower(), raw or "")


def parse_connection(asset: Asset) -> Optional[Connection]:
    """Read ``connection.json`` from an expanded ``cn_*.Connection`` asset."""
    data = asset.load_json("connection.json")
    if data is None:
        return None
    obj = data[0] if isinstance(data, list) and data else data
    if not isinstance(obj, dict):
        return None

    return Connection(
        name=obj.get("name", asset.name),
        # instanceDisplayName is the user-facing type where IICS sets one
        # ("Advanced SFTP V2"); otherwise fall back to the internal type.
        conn_type=connection_type_label(
            obj.get("instanceDisplayName") or obj.get("type", "") or ""
        ),
        guid=obj.get("federatedId", "") or asset.guid,
        host=obj.get("host", "") or "",
        database=obj.get("database", "") or "",
        schema=obj.get("schema", "") or "",
        username=obj.get("username", "") or "",
        runtime_environment=str(obj.get("runtimeEnvironmentId", "") or "").lstrip("@"),
    )


def parse_mapping_task(asset: Asset) -> Optional[Task]:
    """Read ``mtTask.json`` from an expanded ``mct_*.MTT`` asset."""
    data = asset.load_json("mtTask.json")
    if data is None:
        return None
    obj = data[0] if isinstance(data, list) and data else data
    if not isinstance(obj, dict):
        return None

    task = Task(
        name=obj.get("name", asset.name),
        task_type="MCT",
        description=obj.get("description", "") or asset.description,
        guid=obj.get("frsGuid", "") or asset.guid,
        parameter_file=obj.get("parameterFileName", "") or "",
        runtime_environment=str(obj.get("runtimeEnvironmentId", "") or "").lstrip("@"),
    )

    for p in obj.get("inOutParameters") or []:
        task.in_out_parameters.append(
            TaskParameter(
                name=p.get("name", ""),
                value=p.get("currentValue", "") or p.get("initialValue", "") or "",
                source="inout",
            )
        )

    if str(obj.get("enableCrossSchemaPushdown", "")).lower() == "true":
        task.options.append("Cross-schema pushdown enabled")
    if str(obj.get("enableParallelRun", "")).lower() == "true":
        task.options.append("Parallel run enabled")

    # The mapping this task runs, as a GUID reference (@<guid>).
    task._mapping_ref = str(obj.get("mappingId", "") or "").lstrip("@")  # type: ignore[attr-defined]
    return task


def parse_mass_ingestion(asset: Asset) -> Optional[Task]:
    """Read a ``fit_*.MI_TASK.dat`` file (plain JSON despite the extension)."""
    data = asset.load_json(asset.path.name)
    if data is None:
        # MI_TASK assets are files, not directories - load directly.
        try:
            import json
            with asset.path.open(encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except Exception:
            return None
    if not isinstance(data, dict):
        return None

    task = Task(
        name=data.get("name", asset.name),
        task_type="MI_TASK",
        description=(data.get("description") or asset.description or "").strip(),
        guid=data.get("icsGuid", "") or asset.guid,
        runtime_environment=data.get("agentGroup", "") or "",
        schedule=data.get("schedule", "") or "",
    )

    raw_actions = data.get("taskActions") or []
    actions = [a.get("type", "") for a in raw_actions if a.get("type")]
    # Every property a file operation carries, whatever the action type - a
    # rename suffix, a PGP key, a compression format. Reading them generically
    # means an action this parser has never seen still reports its settings
    # instead of appearing as a bare verb.
    detail = [
        f"{action.get('type', 'Action')} · {key}: {value}"
        for action in raw_actions
        for key, value in sorted((action.get("properties") or {}).items())
        if value not in (None, "")
    ]
    src_opts = data.get("sourceOptions") or {}
    tgt_opts = data.get("targetOptions") or {}
    src_conn = data.get("sourceConnection") or {}
    tgt_conn = data.get("targetConnection") or {}

    if str(src_opts.get("filePatternFilter", "")).lower() == "true":
        task.options.append("File pattern filter enabled")
    if str(src_opts.get("fileStability", "")).lower() == "true":
        task.options.append("File stability check enabled")
    if str(data.get("allowConcurrency", "")).lower() == "true":
        task.options.append("Concurrent execution allowed")

    task.source = FileOperation(
        connection_name=src_conn.get("name", "") or "",
        connection_type=_conn_type(src_conn),
        directory=src_opts.get("src.download.path", "") or "",
        file_pattern=src_opts.get("src.file.pattern", "") or "",
        file_pattern_type=_titlecase(src_opts.get("src.file.pattern.type", "")),
        batch_size=str(src_opts.get("batchSize", "") or ""),
        archive_directory=src_opts.get("src.archive.dir", "") or "",
        after_pickup=_titlecase(src_opts.get("src.file.delete", "")),
    )
    task.target = FileOperation(
        connection_name=tgt_conn.get("name", "") or "",
        connection_type=_conn_type(tgt_conn),
        directory=tgt_opts.get("tgt.download.path", "") or "",
        file_exists_action=_titlecase(tgt_opts.get("fileExistsAction", "")),
        actions=actions,
        action_properties=detail,
    )
    return task


#: ``triggerDefinition.frequencyUnit`` as a reader would say it.
_UNIT_LABELS = {"MINUTES": "minutes", "HOURS": "hours", "DAYS": "days",
                "SECONDS": "seconds"}


def _listener_schedule(trigger: dict) -> str:
    """How often a file listener looks, in one sentence.

    The trigger is spread over eight fields and means nothing read one at a
    time. A migration has to reproduce the polling interval and the window it
    runs in, so they are stated together or not at all.
    """
    if not trigger:
        return ""
    parts = [_titlecase(str(trigger.get("type", "") or "").replace("_", " ").lower())]
    freq, unit = trigger.get("frequency"), str(trigger.get("frequencyUnit", "") or "")
    if freq and unit:
        label = _UNIT_LABELS.get(unit.upper(), unit.lower())
        parts.append(f"every {freq} {label}")
    window = [_clock(trigger.get("startsAt")), _clock(trigger.get("endsAt"))]
    if all(window):
        parts.append("between %s and %s" % tuple(window))
    if trigger.get("timezone"):
        parts.append(f"({trigger['timezone']})")
    return " ".join(p for p in parts if p)


def _clock(value) -> str:
    """``"0000"`` -> ``00:00``. Left alone if it is not a 4-digit time."""
    text = str(value or "").strip()
    return f"{text[:2]}:{text[2:]}" if len(text) == 4 and text.isdigit() else text


def parse_file_listener(asset: Asset) -> Optional[Task]:
    """Read a ``fw_*.MI_FILE_LISTENER.dat`` file (plain JSON despite the suffix).

    A file listener is what makes a taskflow start: it watches one directory on
    one connection for files matching a pattern and releases the flow when they
    land. Taskflow steps reference it by name like any other task, so leaving it
    unread both breaks those references and hides the directory, the file
    pattern and the polling interval - the three things a migration must
    reproduce to trigger the rebuilt flow at the right moment.
    """
    data = _load_dat(asset)
    if not isinstance(data, dict):
        return None

    conn = data.get("connection") or {}
    task = Task(
        name=data.get("name", asset.name),
        task_type="FILE_LISTENER",
        description=(data.get("description") or asset.description or "").strip(),
        guid=data.get("icsGuid", "") or asset.guid,
        runtime_environment=data.get("agentGroup", "") or "",
        schedule=_listener_schedule(data.get("triggerDefinition") or {}),
    )

    status = str(data.get("status", "") or "").upper()
    if status and status != "ENABLE":
        # A disabled listener means the flow it fronts does not start at all,
        # which changes what the migration has to switch on.
        task.options.append(f"Listener status: {_titlecase(status)}")
    if _is_true(data.get("stopWhenRulesMet")):
        task.options.append("Stops when rules are met")

    rules = [r for r in (data.get("rules") or []) if isinstance(r, dict)]
    first = rules[0] if rules else {}
    task.source = FileOperation(
        connection_name=conn.get("name", "") or "",
        connection_type=_conn_type(conn),
        directory=first.get("folderPath", "") or "",
        file_pattern=first.get("filePattern", "") or "",
        # IICS writes this one lowercase ("wildcard"), unlike the
        # SCREAMING_CASE it uses elsewhere, so _titlecase leaves it alone.
        file_pattern_type=(first.get("patternType", "") or "").capitalize(),
        after_pickup=_titlecase(first.get("postAction", "") or ""),
    )
    if _is_true(first.get("recursive")):
        task.options.append("Watches sub-folders")
    if _is_true(first.get("mandatory")):
        task.options.append("File is mandatory")
    # A listener may watch several patterns. The first fills the source
    # columns; the rest are listed so none is silently dropped.
    for extra in rules[1:]:
        task.source.action_properties.append(
            "Also watches · %s: %s" % (extra.get("folderPath", "?"),
                                       extra.get("filePattern", "?")))
    return task


def parse_business_service(asset: Asset) -> Optional[WebService]:
    """Read ``businessService.json`` from an expanded ``bs_*.BSERVICE`` asset.

    This is where an outbound REST or SOAP endpoint is actually defined. The
    mapping that calls it only references it by GUID, so without this the
    connection behind every web-service call is missing from the analysis.
    """
    data = asset.load_json("businessService.json")
    if data is None:
        return None
    obj = data[0] if isinstance(data, list) and data else data
    if not isinstance(obj, dict):
        return None

    return WebService(
        name=obj.get("name", asset.name),
        service_type=obj.get("type", "") or "",
        guid=asset.guid,
        # Resolved to a connection name by :mod:`build`, which holds the index.
        conn_name=str(obj.get("connectionId", "") or "").lstrip("@"),
        operations=[
            op.get("name") or op.get("originName") or ""
            for op in (obj.get("businessOperations") or [])
            if op.get("name") or op.get("originName")
        ],
    )


def _load_dat(asset: Asset):
    """Load a ``*.dat`` asset that is really a JSON file, directory or not."""
    data = asset.load_json(asset.path.name)
    if data is not None:
        return data
    try:
        import json
        with asset.path.open(encoding="utf-8-sig") as fh:
            return json.load(fh)
    except Exception:
        return None


def _is_true(value) -> bool:
    return str(value).strip().lower() == "true"


def _conn_type(conn: dict) -> str:
    return connection_type_label(conn.get("type", "") or "")


def _titlecase(value: str) -> str:
    return value.capitalize() if value.isupper() else value


def build_connection_index(connections: List[Connection]) -> Dict[str, Connection]:
    """GUID -> connection, for resolving ``dataAdapter.connectionId``."""
    return {c.guid: c for c in connections if c.guid}
