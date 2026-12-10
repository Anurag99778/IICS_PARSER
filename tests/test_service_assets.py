"""Business services and file listeners have to be read, not skipped.

A Data Integration export carries three things the mapping graph alone cannot
explain, and all three were being dropped:

* A ``bs_*.BSERVICE`` holds the outbound REST/SOAP endpoint. A mapping that
  posts to one shows the call as an ordinary Hierarchy transformation with no
  connection on it, so the connection reached no sheet. In one real package 14
  of 29 connections were reported "exported but unused" for exactly this
  reason - every outbound endpoint the integration had.
* A ``fw_*.MI_FILE_LISTENER.dat`` is what starts the flow. Taskflow steps
  reference it by name like any other task, so leaving it unread broke those
  references and hid the watched directory, the file pattern and the polling
  interval.
* A ``<service>`` the link graph never reaches was dropped outright rather
  than listed at the end, taking its mapping and that mapping's
  transformations with it.
"""

from __future__ import annotations

import pytest

from iics_parser.coverage import audit
from iics_parser.extract.package import ExportPackage
from iics_parser.parse.build import build_integration
from iics_parser.render import rows

from .synthetic import write_service_package


@pytest.fixture(scope="module")
def integration(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("svc")
    pkg = write_service_package(tmp / "svc.zip")
    return build_integration(ExportPackage.open(pkg, tmp / "work"),
                             image_dir=tmp / "img")


@pytest.fixture(scope="module")
def connection_blob(integration):
    return "\n".join("\t".join(r) for r in rows.connection_detail_rows(integration))


# ----------------------------------------------------------- file listeners

def test_listener_step_resolves_to_its_asset(integration):
    """A step naming a listener must point at the listener, not at nothing."""
    step = next(s for s in integration.steps if s.task_name == "fw_DROPBOX")
    assert step.task is not None
    assert step.task.task_type == "FILE_LISTENER"


def test_listener_reports_directory_pattern_and_polling(connection_blob):
    """The three things a migration has to reproduce to trigger the flow."""
    assert "/edi/inbound" in connection_blob
    assert "Wildcard: ORDERS_*.csv" in connection_blob
    assert "every 5 minutes" in connection_blob
    assert "between 06:00 and 22:00" in connection_blob
    assert "America/Chicago" in connection_blob


def test_listener_connection_reaches_the_sheet(connection_blob):
    assert "cn_SFTP_EDI (Advanced SFTP V2)" in connection_blob


# --------------------------------------------------------- business services

def test_mapping_claims_the_business_service_it_references(integration):
    mapping = next(m for m in integration.mappings if m.name == "m_ORDER_POST")
    assert [s.name for s in mapping.web_services] == ["bs_ORDER_POST"]


def test_business_service_resolves_its_connection(integration):
    service = next(m for m in integration.mappings
                   if m.name == "m_ORDER_POST").web_services[0]
    assert service.conn_name == "cn_REST_ORDERS"
    assert service.conn_type == "REST V2"
    assert service.operations == ["p_OrderPostOperation"]


def test_a_mapping_that_calls_nothing_claims_no_service(integration):
    """The reference list is read, not guessed from the package contents."""
    mapping = next(m for m in integration.mappings if m.name == "m_ORDER_AUDIT")
    assert mapping.web_services == []


def test_outbound_endpoint_reaches_the_connection_sheet(connection_blob):
    """The gap this closes: the REST connection appearing on no row at all."""
    assert "cn_REST_ORDERS (REST V2)" in connection_blob
    assert "Web service bs_ORDER_POST" in connection_blob
    assert "p_OrderPostOperation" in connection_blob


# --------------------------------------------------- unreachable bare service

def test_unreachable_service_is_still_a_step(integration):
    """A step wired to nothing is listed, not silently dropped."""
    step = next((s for s in integration.steps
                 if s.task_name == "mct_ORDER_AUDIT"), None)
    assert step is not None
    assert "not reachable" in step.branch


def test_unreachable_service_is_reported_for_review(integration):
    assert any("mct_ORDER_AUDIT" in w and "not reachable" in w
               for w in integration.warnings)


def test_unreachable_service_is_not_duplicated(integration):
    titles = [s.task_name for s in integration.steps]
    assert titles.count("mct_ORDER_AUDIT") == 1


def test_its_mapping_is_not_lost_with_it(integration):
    """The mapping behind an unreached step still has to be documented."""
    reached = {s.task.mapping.name for s in integration.steps
               if s.task and s.task.mapping}
    assert "m_ORDER_AUDIT" in reached


# --------------------------------------------------------------- end to end

def test_package_audits_fully_covered(integration):
    """No category may report a gap: each of these fixes closed one."""
    lines = audit(integration,
                  rows.mapping_detail_rows(integration),
                  rows.field_level_rows(integration),
                  rows.object_field_rows(integration),
                  rows.connection_detail_rows(integration))
    short = [f"{line.category} {line.covered}/{line.present}"
             for line in lines if line.present and line.covered < line.present]
    assert short == []
