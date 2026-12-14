"""Unit tests for HubSpot Deals DLT data source transformations, pagination, and checkpoints."""

from unittest.mock import MagicMock
import pytest

from services.data_source import create_data_source, transform_deal_record
from tests.conftest import SAMPLE_5_DEALS, SAMPLE_DEAL_PROPERTIES


class TestDataSourceTransformations:
    def test_transform_deal_record_types_and_metadata(self):
        raw = {
            "id": "999",
            "createdAt": "2026-01-10T09:00:00.000Z",
            "updatedAt": "2026-01-12T10:00:00.000Z",
            "archived": False,
            "properties": {
                "dealname": "Enterprise Transformation",
                "amount": "75000.50",
                "hs_forecast_amount": "",
                "num_associated_contacts": "6",
                "hs_is_closed": "true",
                "hs_is_closed_won": "false",
                "createdate": "1704877200000",  # epoch ms
                "closedate": "2026-06-30T17:00:00Z",
            },
        }

        transformed = transform_deal_record(raw, scan_id="scan-1", tenant_id="tenant-A", page_number=1)

        assert transformed["id"] == "999"
        assert transformed["amount"] == 75000.50
        assert transformed["hs_forecast_amount"] is None
        assert transformed["num_associated_contacts"] == 6
        assert transformed["hs_is_closed"] is True
        assert transformed["hs_is_closed_won"] is False
        assert transformed["createdate"].startswith("2024-01-10T")
        assert transformed["closedate"].startswith("2026-06-30T17:00:00")
        assert transformed["_scan_id"] == "scan-1"
        assert transformed["_tenant_id"] == "tenant-A"
        assert transformed["_page_number"] == 1
        assert transformed["_source_service"] == "hubspot_deals"
        assert transformed["_extracted_at"] is not None


class TestDataSourcePaginationAndCheckpoints:
    def test_pagination_checkpoints_and_completion(self):
        mock_api = MagicMock()
        mock_api.get_deal_properties.return_value = {"results": SAMPLE_DEAL_PROPERTIES}
        mock_api.get_deals.side_effect = [
            {"results": SAMPLE_5_DEALS[:2], "paging": {"next": {"after": "cursor-p2"}}},
            {"results": SAMPLE_5_DEALS[2:4], "paging": {"next": {"after": "cursor-p3"}}},
            {"results": SAMPLE_5_DEALS[4:], "paging": {}},
        ]

        checkpoints = []
        resources = create_data_source(
            job_config={"scanId": "scan-cp-1", "organizationId": "org-1"},
            auth_config={"accessToken": "pat-na1-valid-token-123"},
            filters={"scan_id": "scan-cp-1", "checkpoint_interval": 2, "batchSize": 2},
            checkpoint_callback=lambda jid, payload: checkpoints.append((jid, payload)),
            api_service=mock_api,
        )

        props_resource, deals_resource = resources
        props = list(props_resource())
        deals = list(deals_resource())

        assert len(props) == 3
        assert len(deals) == 5
        assert [d["amount"] for d in deals] == [5000.0, 25000.0, 50000.0, 75000.0, 100000.0]

        # Page 2 saves periodic checkpoint ('deals'), page 3 saves final ('deals_completed')
        phases = [cp[1]["phase"] for cp in checkpoints]
        assert phases == ["deals", "deals_completed"]
        assert checkpoints[0][1]["cursor"] == "cursor-p3"
        assert checkpoints[0][1]["records_processed"] == 4
        assert checkpoints[1][1]["cursor"] is None
        assert checkpoints[1][1]["records_processed"] == 5

    def test_resume_from_checkpoint_continues_from_saved_cursor(self):
        mock_api = MagicMock()
        mock_api.get_deals.return_value = {"results": SAMPLE_5_DEALS[4:], "paging": {}}

        checkpoints = []
        resources = create_data_source(
            job_config={"scanId": "scan-resume-1", "organizationId": "org-1"},
            auth_config={"accessToken": "pat-na1-valid-token-123"},
            filters={"scan_id": "scan-resume-1", "includeProperties": False},
            checkpoint_callback=lambda jid, payload: checkpoints.append(payload),
            resume_from={"cursor": "cursor-p3", "page_number": 2, "records_processed": 4},
            api_service=mock_api,
        )

        assert len(resources) == 1
        resumed_deals = list(resources[0]())
        assert len(resumed_deals) == 1
        assert resumed_deals[0]["id"] == "100005"
        assert mock_api.get_deals.call_args.kwargs["after"] == "cursor-p3"
        assert checkpoints[-1]["records_processed"] == 5

    def test_pause_and_cancel_callbacks_interrupt_cleanly(self):
        mock_api = MagicMock()
        mock_api.get_deals.return_value = {
            "results": SAMPLE_5_DEALS[:2],
            "paging": {"next": {"after": "cursor-p2"}},
        }
        checkpoints = []
        paused = {"flag": False}

        def check_pause(_job_id):
            return paused["flag"]

        resources = create_data_source(
            job_config={"scanId": "scan-pause-1", "organizationId": "org-1"},
            auth_config={"accessToken": "pat-na1-valid-token-123"},
            filters={"scan_id": "scan-pause-1", "includeProperties": False},
            checkpoint_callback=lambda _jid, cp: checkpoints.append(cp),
            check_pause_callback=check_pause,
            api_service=mock_api,
        )

        gen = iter(resources[0]())
        first = next(gen)
        assert first["id"] == "100001"
        paused["flag"] = True
        remaining = list(gen)
        assert remaining == []
        assert checkpoints[-1]["phase"] == "deals_paused_mid_page"
        assert checkpoints[-1]["records_processed"] == 1
