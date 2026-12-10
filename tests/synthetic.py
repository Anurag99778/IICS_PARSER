"""Build IICS export packages in memory, for tests that need no real export.

The reference Concur package is not in the repository, so the tests that need a
package build one. These are real packages in shape - the same nesting, the
same file names, the same ``$$classInfo`` type table the parser resolves
transformation kinds through - just small enough to read in one screen.
"""

from __future__ import annotations

import base64
import json
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

#: Class numbers are arbitrary in a real export; the parser reads them out of
#: each mapping's own type table, so any consistent numbering works here.
_CLASS_INFO = {
    "7": "com.informatica.metadata.common.template.tx.tmplsource.TmplSource",
    "8": "com.informatica.metadata.common.template.tx.tmpltarget.TmplTarget",
    "9": "com.informatica.metadata.common.template.tx.tmplexpression.TmplExpression",
}
_CLASS_INFO["11"] = "com.informatica.metadata.common.template.tx.tmplsorter.TmplSorter"
_SOURCE, _TARGET, _EXPRESSION, _SORTER = 7, 8, 9, 11

#: A real .DTEMPLATE carries the designer's preview of the mapping, which the
#: Word document embeds. A 1x1 JPEG stands in for it - small, but a genuine
#: image, so the extract-and-embed path is exercised rather than skipped.
PREVIEW_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAAB"
    "AAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)


def connection(name: str = "cn_WAREHOUSE", conn_type: str = "Oracle",
               guid: str = "CONN0001") -> Dict:
    return {
        "name": name, "type": conn_type, "instanceDisplayName": conn_type,
        "federatedId": guid, "host": "db.example.internal",
        "database": "WAREHOUSE", "username": "APP_OWNER",
    }


def mapping_graph(source_object: str = "STG_EMPLOYEES",
                  target_object: str = "DW_EMPLOYEES",
                  connection_guid: str = "CONN0001",
                  with_sorter: bool = False) -> Dict:
    """A source -> expression -> target mapping, with a column mapping.

    ``with_sorter`` adds a Sorter carrying ticked advanced options - a
    transformation that is neither an endpoint nor a lookup, and so has no row
    of its own for its settings to be reported on.
    """
    adapter = lambda obj: {                                  # noqa: E731
        "connectionId": f"@{connection_guid}",
        "typeSystem": "Oracle",
        "object": {
            "name": obj, "objectName": obj, "path": obj, "customQuery": "",
            "fields": [
                {"name": "EMPLOYEE_ID", "nativeType": "number",
                 "precision": 10, "scale": 0, "nullable": "false", "key": "true"},
                {"name": "FULL_NAME", "nativeType": "varchar2",
                 "precision": 100, "scale": 0, "nullable": "true"},
            ],
        },
    }
    string_type = {"##SID": "smd:typesystem/string"}

    graph = {
        "metadata": {"$$classInfo": dict(_CLASS_INFO)},
        "content": {
            "transformations": [
                {"$$ID": 1, "$$class": _SOURCE, "name": "src_employees",
                 "dataAdapter": adapter(source_object),
                 "fields": [{"name": "EMPLOYEE_ID", "platformType": string_type},
                            {"name": "FULL_NAME", "platformType": string_type}]},
                {"$$ID": 2, "$$class": _EXPRESSION, "name": "exp_clean",
                 "fields": [{"name": "o_full_name", "expFieldType": "OUTPUT",
                             "expression": "UPPER(FULL_NAME)",
                             "platformType": string_type}]},
                {"$$ID": 3, "$$class": _TARGET, "name": "tgt_employees",
                 "dataAdapter": adapter(target_object),
                 "manualMappings": {"mappingList": [
                     {"fromFieldName": "o_full_name", "toField": {"##ID": 31}}]},
                 "fields": [{"name": "EMPLOYEE_ID", "$$ID": 30,
                             "platformType": string_type},
                            {"name": "FULL_NAME", "$$ID": 31,
                             "platformType": string_type}]},
            ],
            "links": [
                {"fromTransformation": {"##ID": 1}, "toTransformation": {"##ID": 2}},
                {"fromTransformation": {"##ID": 2}, "toTransformation": {"##ID": 3}},
            ],
        },
    }
    if with_sorter:
        graph["content"]["transformations"].append({
            "$$ID": 9, "$$class": _SORTER, "name": "srt_file_output",
            "sortEntries": [{"fieldName": "EMPLOYEE_ID", "ascending": "true"}],
            "advancedProperties": [
                {"name": "Case Sensitive", "value": "true"},
                {"name": "Null Treated Low", "value": "true"},
            ],
        })
    return graph


def write_package(path: Path, *, project: str = "Payroll",
                  mapping_name: str = "m_LOAD_EMPLOYEES",
                  task_name: Optional[str] = None,
                  export_name: Optional[str] = None,
                  description: str = "Load employees into the warehouse.",
                  mapping_guid: str = "MAP00001",
                  connection_name: str = "cn_WAREHOUSE",
                  with_sorter: bool = False) -> Path:
    """Write an export package containing one mapping, and optionally its task.

    With ``task_name`` omitted the package is a bare mapping - the case where
    someone exported a single asset out of the IICS UI.
    """
    path = Path(path)
    conn = connection(name=connection_name)
    objects: List[Dict] = [
        _exported(conn["name"], "Connection", "CONN0001", "/SYS"),
        _exported(mapping_name, "DTEMPLATE", mapping_guid,
                  f"/Explore/{project}", description),
    ]
    if task_name:
        objects.append(_exported(task_name, "MTT", "TASK0001",
                                 f"/Explore/{project}", description))

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as pkg:
        pkg.writestr("exportMetadata.v2.json", json.dumps({
            "name": f"{export_name or task_name or mapping_name}-1787142080634",
            "sourceOrgId": "ORG1", "sourceOrgName": "ACME_DEV",
            "exportedObjects": objects,
        }))
        pkg.writestr("SYS/cn_WAREHOUSE.Connection.zip",
                     _asset_zip({"connection.json": json.dumps([conn])}))
        pkg.writestr(f"Explore/{project}/{mapping_name}.DTEMPLATE.zip",
                     _asset_zip({
                         "fileRecord.json": json.dumps([
                             {"id": "@3", "type": "IMFOBJECT"},
                             {"id": "@2", "type": "IMAGE"},
                         ]),
                         "bin/@3.bin": json.dumps(
                             mapping_graph(with_sorter=with_sorter)),
                         "bin/@2.bin": PREVIEW_JPEG,
                     }))
        if task_name:
            pkg.writestr(f"Explore/{project}/{task_name}.MTT.zip",
                         _asset_zip({"mtTask.json": json.dumps([{
                             "name": task_name, "frsGuid": "TASK0001",
                             "description": description,
                             "mappingId": f"@{mapping_guid}",
                             "parameterFileName": "employees.param",
                             "inOutParameters": [
                                 {"name": "p_run_date", "currentValue": "SYSDATE"}],
                         }])}))
    return path


def _exported(name: str, obj_type: str, guid: str, folder: str,
              description: str = "") -> Dict:
    return {
        "objectGuid": guid, "objectName": name, "objectType": obj_type,
        "path": folder,
        "metadata": {"additionalInfo": {"description": description or None}},
    }


def _asset_zip(files: Dict[str, str]) -> bytes:
    """An asset's own zip - the packaging IICS uses inside an export."""
    from io import BytesIO
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as inner:
        for name, body in files.items():
            inner.writestr(name, body)
    return buffer.getvalue()


# ------------------------------------------- Application Integration packages

#: The repository envelope every Application Integration asset is wrapped in.
_AI_ENVELOPE = """<?xml version="1.0" encoding="UTF-8"?>
<aetgt:getResponse xmlns:aetgt="http://schemas.active-endpoints.com/appmodules/repository/2010/10/avrepository.xsd"
                   xmlns:types1="http://schemas.active-endpoints.com/appmodules/repository/2010/10/avrepository.xsd">
   <types1:Item>
      <types1:Name>{name}</types1:Name>
      <types1:Description>{description}</types1:Description>
      <types1:VersionLabel>1.0</types1:VersionLabel>
      <types1:CreatedBy>designer@example.com</types1:CreatedBy>
      <types1:CreationDate>2024-01-26T19:23:04Z</types1:CreationDate>
      <types1:ModifiedBy>designer@example.com</types1:ModifiedBy>
      <types1:ModificationDate>2025-02-20T15:41:45Z</types1:ModificationDate>
      <types1:PublicationStatus>published</types1:PublicationStatus>
      <types1:Entry>{body}</types1:Entry>
      <types1:GUID>{guid}</types1:GUID>
   </types1:Item>
</aetgt:getResponse>
"""


def process_xml(name: str = "p_ORDER_OUT",
                subflow: str = "prcs_log",
                service_connection: str = "app-ORACLE-Create-PO",
                service_object: str = "ORACLE_Create_PO",
                target_connection: str = "app-JDBC-STAGING",
                target_object: str = "STG_RESPONSE") -> str:
    """A process in the shape Process Designer exports.

    Covers what the parser has to get right: elements ordered by their link
    chain rather than document order, a service call nested inside the
    eventContainer that handles its faults, a decision with a conditional and
    a default branch, an assignment, and a create carrying column mappings.
    """
    body = f"""<process xmlns="http://schemas.active-endpoints.com/appmodules/screenflow/2010/10/avosScreenflow.xsd"
            GUID="PROC0001" displayName="{name}" name="{name}">
   <input><parameter description="" name="XML_Input" type="xml"/></input>
   <tempFields>
      <field description="" name="tmp_payload" type="string"/>
      <field description="" name="tmp_status" type="string"/>
   </tempFields>
   <flow id="flow-main">
      <start id="n-start"><link id="l0" targetId="n-assign"/></start>
      <create id="n-create">
         <title>crt_{target_object}</title>
         <entityName>{target_connection}:{target_object}</entityName>
         <createInput>
            <parameter name="ID" source="field" updatable="true">temp.tmp_payload</parameter>
            <parameter name="STATUS" source="field" updatable="true">temp.tmp_status</parameter>
         </createInput>
      </create>
      <assignment id="n-assign">
         <title>asgn_payload</title>
         <operation source="formula" to="temp.tmp_payload">
            <expression language="XQuery">util:toXML($input.XML_Input)</expression>
         </operation>
         <operation source="field" to="temp.tmp_status">output.status</operation>
         <link id="l1" targetId="n-event"/>
      </assignment>
      <eventContainer id="n-event">
         <service id="n-service">
            <title>srv_call_oracle</title>
            <serviceName>{service_connection}:{service_object}</serviceName>
            <serviceInput>
               <parameter name="PAYLOAD" source="field">temp.tmp_payload</parameter>
            </serviceInput>
         </service>
         <flow id="flow-fault">
            <subflow id="n-sub">
               <title>{subflow}</title>
               <subflowGUID>SUB00001</subflowGUID>
               <subflowPath>{subflow}</subflowPath>
               <runForEach>false</runForEach>
               <input>
                  <parameter name="in_detail" source="constant" updatable="true">Oracle call failed</parameter>
               </input>
               <outputDef/>
            </subflow>
         </flow>
         <link id="l2" targetId="n-decide"/>
      </eventContainer>
      <container id="n-decide" type="exclusive">
         <title>dec_status</title>
         <flow id="flow-ok">
            <throw id="n-throw">
               <title>Throw 1</title>
               <throwInput>
                  <parameter name="code" source="field" updatable="true">temp.tmp_status</parameter>
               </throwInput>
            </throw>
         </flow>
         <flow id="flow-else"/>
         <link id="l3" targetId="flow-ok" type="containerLink">
            <condition source="formula">
               <function name="set"><arg name="field">{{$temp.tmp_status}}</arg></function>
            </condition>
         </link>
         <link id="l4" targetId="n-create" type="containerLink"/>
      </container>
      <end id="n-end"/>
   </flow>
</process>"""
    return _AI_ENVELOPE.format(name=name, description="Outbound order process.",
                               body=body, guid="PROC0001")


def ai_connection_xml(name: str = "app-JDBC-STAGING",
                      url: str = "jdbc:oracle:thin:@//db.example.internal:1521/STG",
                      username: str = "STAGING1") -> str:
    body = f"""<connection xmlns="http://schemas.informatica.com/socrates/data-services/2014/04/avosConnections.xsd"
            displayName="{name}" label="{name}" name="{name}">
   <description>Staging database</description>
   <agent>AGENT01</agent>
   <attributes>
      <attribute encrypted="false" name="JDBC Connection URL" value="{url}"/>
      <attribute encrypted="false" name="Username" value="{username}"/>
      <attribute encrypted="false" name="Schema" value=""/>
      <attribute encrypted="true" name="Password" value=""/>
   </attributes>
</connection>"""
    return _AI_ENVELOPE.format(name=name, description="Staging database",
                               body=body, guid="CONNAI01")


def write_process_package(path: Path, *, project: str = "Orders",
                          process_name: str = "p_ORDER_OUT",
                          subflow: str = "prcs_log",
                          with_connection: bool = True) -> Path:
    """Write an Application Integration export: a process, its subprocess and
    optionally the connection definition one of them uses."""
    path = Path(path)
    folder = f"/Explore/{project}"
    objects: List[Dict] = [
        _exported(process_name, "PROCESS", "PROC0001", folder,
                  "Outbound order process."),
        _exported(subflow, "PROCESS", "SUB00001", folder, "Shared logger."),
    ]
    if with_connection:
        objects.append(_exported("app-JDBC-STAGING", "AI_CONNECTION",
                                 "CONNAI01", folder))

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as pkg:
        pkg.writestr("exportMetadata.v2.json", json.dumps({
            "name": f"{process_name}-1791572657646",
            "sourceOrgId": "ORG1", "sourceOrgName": "ACME_DEV",
            "exportedObjects": objects,
        }))
        pkg.writestr(f"Explore/{project}/{process_name}.PROCESS.xml",
                     process_xml(name=process_name, subflow=subflow))
        # The subprocess calls nothing, so it is unambiguously not the root.
        pkg.writestr(f"Explore/{project}/{subflow}.PROCESS.xml",
                     process_xml(name=subflow, subflow="",
                                 target_object="STG_LOG"))
        if with_connection:
            pkg.writestr(f"Explore/{project}/app-JDBC-STAGING.AI_CONNECTION.xml",
                         ai_connection_xml())
    return path


# ----------------------------------------------------- multi-taskflow packages

_TASKFLOW_XML = """<?xml version="1.0" encoding="UTF-8"?>
<aetgt:getResponse xmlns:aetgt="http://schemas.active-endpoints.com/appmodules/repository/2010/10/avrepository.xsd"
                   xmlns:types1="http://schemas.active-endpoints.com/appmodules/repository/2010/10/avrepository.xsd">
  <types1:Item>
    <types1:Name>{name}</types1:Name>
    <types1:VersionLabel>1.0</types1:VersionLabel>
    <types1:ModifiedBy>designer@example.com</types1:ModifiedBy>
    <types1:ModificationDate>2025-02-20T15:41:45Z</types1:ModificationDate>
    <types1:Entry>
      <taskflow xmlns="http://schemas.active-endpoints.com/appmodules/screenflow/2010/10/avosScreenflow.xsd"
                name="{name}" displayName="{name}">
        <flow id="f-{name}">
          <start id="n0-{name}"><link id="l0-{name}" targetId="n1-{name}"/></start>
          <service id="n1-{name}">
            <title>run_{task}</title>
            <serviceName>ICSExecuteDataTask</serviceName>
            <serviceInput>
              <parameter name="Task Name">{task}</parameter>
            </serviceInput>
            <link id="l1-{name}" targetId="n2-{name}"/>
          </service>
          <end id="n2-{name}"/>
        </flow>
      </taskflow>
    </types1:Entry>
  </types1:Item>
</aetgt:getResponse>
"""


def taskflow_xml(name: str, task: str) -> str:
    """A taskflow whose single step runs ``task``."""
    return _TASKFLOW_XML.format(name=name, task=task)


def write_multi_taskflow_package(path: Path, *, project: str = "Finance",
                                 flows: Optional[List[str]] = None,
                                 exported: Optional[str] = None) -> Path:
    """An export holding several taskflows, each running its own mapping.

    This is what IICS produces when a folder is exported rather than a single
    asset, and it is the shape that used to lose everything but the first
    taskflow - along with every mapping the others called.
    """
    flows = flows or ["tf_ALPHA", "tf_BETA", "tf_GAMMA"]
    path = Path(path)
    objects: List[Dict] = [_exported("cn_WAREHOUSE", "Connection", "CONN0001", "/SYS")]

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as pkg:
        pkg.writestr("SYS/cn_WAREHOUSE.Connection.zip",
                     _asset_zip({"connection.json": json.dumps([connection()])}))

        for index, flow in enumerate(flows, start=1):
            mapping_name = f"m_{flow[3:]}"
            task_name = f"mct_{flow[3:]}"
            guid = f"MAP{index:05d}"

            objects += [
                _exported(flow, "TASKFLOW", f"TF{index:05d}", f"/Explore/{project}"),
                _exported(mapping_name, "DTEMPLATE", guid, f"/Explore/{project}"),
                _exported(task_name, "MTT", f"TASK{index:04d}", f"/Explore/{project}"),
            ]
            pkg.writestr(f"Explore/{project}/{flow}.TASKFLOW.xml",
                         taskflow_xml(flow, task_name))
            pkg.writestr(f"Explore/{project}/{mapping_name}.DTEMPLATE.zip",
                         _asset_zip({
                             "fileRecord.json": json.dumps([
                                 {"id": "@3", "type": "IMFOBJECT"},
                                 {"id": "@2", "type": "IMAGE"},
                             ]),
                             "bin/@3.bin": json.dumps(mapping_graph(
                                 source_object=f"STG_{flow[3:]}",
                                 target_object=f"DW_{flow[3:]}",
                                 with_sorter=True)),
                             "bin/@2.bin": PREVIEW_JPEG,
                         }))
            pkg.writestr(f"Explore/{project}/{task_name}.MTT.zip",
                         _asset_zip({"mtTask.json": json.dumps([{
                             "name": task_name, "frsGuid": f"TASK{index:04d}",
                             "mappingId": f"@{guid}",
                         }])}))

        pkg.writestr("exportMetadata.v2.json", json.dumps({
            "name": f"{exported or flows[0]}-1787142080634",
            "sourceOrgId": "ORG1", "sourceOrgName": "ACME_DEV",
            "exportedObjects": objects,
        }))
    return path


# ------------------------------------ business services and file listeners

#: A taskflow with three steps, two of them the shapes that used to be lost:
#: a file-listener reference, and a bare ``<service>`` the link graph never
#: reaches (the step is wired to nothing, which a real export does carry after
#: an edit). ``n3`` has no inbound link on purpose.
_SERVICE_TASKFLOW = """<?xml version="1.0" encoding="UTF-8"?>
<aetgt:getResponse xmlns:aetgt="http://schemas.active-endpoints.com/appmodules/repository/2010/10/avrepository.xsd"
                   xmlns:types1="http://schemas.active-endpoints.com/appmodules/repository/2010/10/avrepository.xsd">
  <types1:Item>
    <types1:Name>{flow}</types1:Name>
    <types1:VersionLabel>1.0</types1:VersionLabel>
    <types1:ModifiedBy>designer@example.com</types1:ModifiedBy>
    <types1:ModificationDate>2025-03-02T09:10:11Z</types1:ModificationDate>
    <types1:Entry>
      <taskflow xmlns="http://schemas.active-endpoints.com/appmodules/screenflow/2010/10/avosScreenflow.xsd"
                name="{flow}" displayName="{flow}">
        <flow id="f1">
          <start id="n0"><link id="l0" targetId="n1"/></start>
          <service id="n1">
            <title>{listener}</title>
            <serviceName>ICSExecuteDataTask</serviceName>
            <serviceInput>
              <parameter name="Task Name">{listener}</parameter>
            </serviceInput>
            <link id="l1" targetId="n2"/>
          </service>
          <service id="n2">
            <title>{task}</title>
            <serviceName>ICSExecuteDataTask</serviceName>
            <serviceInput>
              <parameter name="Task Name">{task}</parameter>
            </serviceInput>
            <link id="l2" targetId="n4"/>
          </service>
          <service id="n3">
            <title>{orphan}</title>
            <serviceName>ICSExecuteDataTask</serviceName>
            <serviceInput>
              <parameter name="Task Name">{orphan}</parameter>
            </serviceInput>
          </service>
          <end id="n4"/>
        </flow>
      </taskflow>
    </types1:Entry>
  </types1:Item>
</aetgt:getResponse>
"""


def file_listener_dat(name: str = "fw_DROPBOX",
                      conn_name: str = "cn_SFTP_EDI",
                      conn_type: str = "Advanced SFTP V2") -> str:
    """A ``*.MI_FILE_LISTENER.dat`` payload - plain JSON despite the suffix."""
    return json.dumps({
        "name": name, "icsGuid": "LSNR0001", "type": "FILE",
        "status": "ENABLE", "agentGroup": "AG-EDI",
        "connection": {"type": conn_type, "name": conn_name,
                       "connId": "010OB80B00000000001O"},
        "rules": [{"folderPath": "/edi/inbound",
                   "filePattern": "ORDERS_*.csv",
                   "patternType": "wildcard",
                   "postAction": "ARCHIVE",
                   "recursive": False, "mandatory": True}],
        "triggerDefinition": {"type": "DAILY_WITH_INTERVAL",
                              "timezone": "America/Chicago",
                              "frequency": 5, "frequencyUnit": "MINUTES",
                              "startsAt": "0600", "endsAt": "2200"},
        "stopWhenRulesMet": False,
    })


def business_service_json(name: str = "bs_ORDER_POST",
                          conn_guid: str = "CONN_REST",
                          operation: str = "p_OrderPostOperation") -> str:
    """A ``businessService.json`` - where an outbound REST endpoint is defined."""
    return json.dumps([{
        "@type": "businessService", "id": "@1", "name": name,
        "type": "WebService", "connectionId": f"@{conn_guid}",
        "businessOperations": [{
            "@type": "businessOperation",
            "id": f"@BSVC0001@{operation}",
            "originName": operation, "name": operation,
        }],
    }])


def write_service_package(path: Path, *, project: str = "Orders") -> Path:
    """An export whose integration leaves through a business service.

    Holds the three things a Data Integration export can carry that the
    mapping graph alone never explains: a file listener that starts the flow, a
    business service that owns the outbound REST connection, and a step the
    link graph cannot reach.
    """
    path = Path(path)
    flow, task, orphan = "tf_ORDERS", "mct_ORDER_POST", "mct_ORDER_AUDIT"
    listener = "fw_DROPBOX"

    objects: List[Dict] = [
        _exported("cn_SFTP_EDI", "Connection", "CONN_SFTP", "/SYS"),
        _exported("cn_REST_ORDERS", "Connection", "CONN_REST", "/SYS"),
        _exported(flow, "TASKFLOW", "TF00001", f"/Explore/{project}"),
        _exported(listener, "MI_FILE_LISTENER", "LSNR0001", f"/Explore/{project}"),
        _exported("bs_ORDER_POST", "BSERVICE", "BSVC0001", f"/Explore/{project}"),
    ]

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as pkg:
        pkg.writestr("SYS/cn_SFTP_EDI.Connection.zip", _asset_zip({
            "connection.json": json.dumps([connection(
                "cn_SFTP_EDI", "Advanced SFTP V2", "CONN_SFTP")])}))
        pkg.writestr("SYS/cn_REST_ORDERS.Connection.zip", _asset_zip({
            "connection.json": json.dumps([connection(
                "cn_REST_ORDERS", "REST V2", "CONN_REST")])}))

        pkg.writestr(f"Explore/{project}/{flow}.TASKFLOW.xml",
                     _SERVICE_TASKFLOW.format(flow=flow, task=task,
                                              orphan=orphan, listener=listener))
        pkg.writestr(f"Explore/{project}/{listener}.MI_FILE_LISTENER.dat",
                     file_listener_dat(listener))
        pkg.writestr(f"Explore/{project}/bs_ORDER_POST.BSERVICE.zip", _asset_zip({
            "businessService.json": business_service_json()}))

        # Two mappings: the one the reachable step runs calls the business
        # service; the one the orphan step runs does not.
        for index, (mapping_name, task_name, refs) in enumerate((
            ("m_ORDER_POST", task, [{"@type": "reference",
                                     "refObjectId": "@BSVC0001",
                                     "refType": "businessService"}]),
            ("m_ORDER_AUDIT", orphan, []),
        ), start=1):
            guid = f"MAP{index:05d}"
            objects += [
                _exported(mapping_name, "DTEMPLATE", guid, f"/Explore/{project}"),
                _exported(task_name, "MTT", f"TASK{index:04d}", f"/Explore/{project}"),
            ]
            pkg.writestr(f"Explore/{project}/{mapping_name}.DTEMPLATE.zip",
                         _asset_zip({
                             "mappingTemplate.json": json.dumps([{
                                 "@type": "mappingTemplate", "id": "@1",
                                 "name": mapping_name, "assetFrsGuid": guid,
                                 "references": refs,
                             }]),
                             "fileRecord.json": json.dumps([
                                 {"id": "@3", "type": "IMFOBJECT"},
                                 {"id": "@2", "type": "IMAGE"},
                             ]),
                             "bin/@3.bin": json.dumps(mapping_graph(
                                 source_object=f"STG_{mapping_name[2:]}",
                                 target_object=f"DW_{mapping_name[2:]}")),
                             "bin/@2.bin": PREVIEW_JPEG,
                         }))
            pkg.writestr(f"Explore/{project}/{task_name}.MTT.zip",
                         _asset_zip({"mtTask.json": json.dumps([{
                             "name": task_name, "frsGuid": f"TASK{index:04d}",
                             "mappingId": f"@{guid}",
                         }])}))

        pkg.writestr("exportMetadata.v2.json", json.dumps({
            "name": f"{flow}-1787142080634",
            "sourceOrgId": "ORG1", "sourceOrgName": "ACME_DEV",
            "exportedObjects": objects,
        }))
    return path
