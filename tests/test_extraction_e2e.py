"""End-to-end extraction workflow tests (simulated and optional live HubSpot API) per TEST-GUIDELINES-V1.md."""

import os
import time
from unittest.mock import MagicMock
import pytest
import requests

from tests.conftest import SAMPLE_5_DEALS, SAMPLE_DEAL_PROPERTIES


def _poll_until_terminal(client, scan_id: str, timeout_seconds: float = 10.0):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/scan/status/{scan_id}")
        assert resp.status_code == 200
        data = resp.get_json()["data"]
        if data["status"] in ("completed", "failed", "cancelled", "paused"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Scan {scan_id} did not reach terminal state within {timeout_seconds}s")


class TestExtractionEndToEnd:
    def test_full_e2e_extraction_five_deals_and_cleanup(self, client, extraction_service):
        mock_api = extraction_service.api_service
        mock_api.check_token_status = MagicMock(return_value=(True, 200, None))
        mock_api.get_deal_properties = MagicMock(return_value={"results": SAMPLE_DEAL_PROPERTIES})
        mock_api.get_deals = MagicMock(
            side_effect=[
                {"results": SAMPLE_5_DEALS[:3], "paging": {"next": {"after": "cursor-page-2"}}},
                {"results": SAMPLE_5_DEALS[3:], "paging": {}},
            ]
        )

        # 1. Start extraction
        start_resp = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "e2e-five-deals-001",
                    "organizationId": "portal-test-001",
                    "type": ["deal"],
                    "auth": {"accessToken": "pat-na1-mock-valid-token-123"},
                    "filters": {
                        "properties": ["dealname", "amount", "dealstage", "pipeline", "dealtype", "closedate", "createdate", "description"],
                        "archived": False,
                        "batchSize": 3,
                        "checkpointInterval": 1,
                    },
                }
            },
        )
        assert start_resp.status_code == 202
        assert start_resp.get_json()["scanId"] == "e2e-five-deals-001"

        # 2. Poll until completed
        final_status = _poll_until_terminal(client, "e2e-five-deals-001")
        assert final_status["status"] == "completed"
        assert final_status["recordsExtracted"] == 5

        # 3. Verify tables & results
        tables_resp = client.get("/api/results/e2e-five-deals-001/tables")
        assert tables_resp.status_code == 200
        table_names = {t["name"] for t in tables_resp.get_json()["data"]["tables"]}
        assert {"deals", "deal_properties"}.issubset(table_names)

        results_resp = client.get("/api/v1/scan/result/e2e-five-deals-001?tableName=deals&limit=10&offset=0")
        assert results_resp.status_code == 200
        records = results_resp.get_json()["data"]["records"]
        assert len(records) == 5
        assert {r["amount"] for r in records} == {5000.0, 25000.0, 50000.0, 75000.0, 100000.0}
        assert {r["dealstage"] for r in records} == {
            "qualifiedtobuy",
            "presentationscheduled",
            "closedwon",
            "closedlost",
        }
        for rec in records:
            assert rec["_scan_id"] == "e2e-five-deals-001"
            assert rec["_tenant_id"] == "portal-test-001"
            assert rec["_extracted_at"] is not None

        # 4. Cleanup & verify 404
        remove_resp = client.delete("/api/v1/scan/remove/e2e-five-deals-001")
        assert remove_resp.status_code == 200
        assert client.get("/api/v1/scan/status/e2e-five-deals-001").status_code == 404
        assert client.get("/api/v1/scan/result/e2e-five-deals-001").status_code == 404

    def test_checkpoint_pause_and_resume_recovery_e2e(self, client, extraction_service):
        mock_api = extraction_service.api_service
        mock_api.check_token_status = MagicMock(return_value=(True, 200, None))
        mock_api.get_deal_properties = MagicMock(return_value={"results": SAMPLE_DEAL_PROPERTIES})

        call_state = {"count": 0}

        def fake_get_deals(**kwargs):
            call_state["count"] += 1
            if call_state["count"] == 1:
                return {"results": SAMPLE_5_DEALS[:2], "paging": {"next": {"after": "resume-cur-2"}}}
            if call_state["count"] == 2:
                # Pause job mid-run after page 1 checkpoint is saved
                extraction_service.pause_scan("e2e-checkpoint-resume")
                return {"results": SAMPLE_5_DEALS[2:4], "paging": {"next": {"after": "resume-cur-3"}}}
            return {"results": SAMPLE_5_DEALS[2:], "paging": {}}

        mock_api.get_deals = MagicMock(side_effect=fake_get_deals)

        start_resp = client.post(
            "/api/scan/start",
            json={
                "config": {
                    "scanId": "e2e-checkpoint-resume",
                    "organizationId": "portal-resume",
                    "type": ["deal"],
                    "auth": {"accessToken": "pat-na1-mock-valid-token-123"},
                    "filters": {"batchSize": 2, "checkpointInterval": 1},
                }
            },
        )
        assert start_resp.status_code == 202

        paused_status = _poll_until_terminal(client, "e2e-checkpoint-resume")
        assert paused_status["status"] == "paused"
        assert paused_status["checkpointInfo"]["latestCheckpoint"]["cursor"] == "resume-cur-2"

        # Resume scan and ensure all 5 deals finish loading
        resume_resp = client.post("/api/scan/e2e-checkpoint-resume/resume")
        assert resume_resp.status_code == 202

        completed_status = _poll_until_terminal(client, "e2e-checkpoint-resume")
        assert completed_status["status"] == "completed"
        assert completed_status["recordsExtracted"] == 5

        results_resp = client.get("/api/results/e2e-checkpoint-resume/result?tableName=deals")
        assert results_resp.status_code == 200
        assert len(results_resp.get_json()["data"]["records"]) == 5


@pytest.mark.live
def test_live_hubspot_deals_extraction(client):
    """Live integration check against HubSpot API when HUBSPOT_ACCESS_TOKEN is configured."""
    token = os.environ.get("HUBSPOT_ACCESS_TOKEN", "").strip()
    if not token or token == "pat-na1-your-hubspot-token-here":
        pytest.skip("HUBSPOT_ACCESS_TOKEN not set for live extraction test")

    scan_id = f"live-hubspot-deals-{int(time.time())}"
    start_resp = client.post(
        "/api/v1/scan/start",
        json={
            "config": {
                "scanId": scan_id,
                "organizationId": os.environ.get("HUBSPOT_PORTAL_ID", "live-portal"),
                "type": ["deal"],
                "auth": {"accessToken": token},
                "filters": {"archived": False, "batchSize": 100},
            }
        },
    )
    assert start_resp.status_code == 202
    final_status = _poll_until_terminal(client, scan_id, timeout_seconds=30.0)
    assert final_status["status"] == "completed"
    assert final_status["recordsExtracted"] >= 5

    res = client.get(f"/api/v1/scan/result/{scan_id}?tableName=deals&limit=20&offset=0")
    assert res.status_code == 200
    assert len(res.get_json()["data"]["records"]) >= 5
