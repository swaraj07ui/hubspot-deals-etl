"""Seeded Data Tests following TEST-GUIDELINES-V1.md Section 3."""

from datetime import datetime, timezone
from models.models import JobStatus
from tests.conftest import SAMPLE_5_DEALS


def _flatten_sample_deals():
    rows = []
    for item in SAMPLE_5_DEALS:
        props = item["properties"]
        rows.append({
            "id": item["id"],
            "dealname": props["dealname"],
            "amount": float(props["amount"]),
            "dealstage": props["dealstage"],
            "pipeline": props["pipeline"],
            "dealtype": props["dealtype"],
            "closedate": props["closedate"],
            "createdate": props["createdate"],
            "description": props["description"],
            "hs_is_closed": props["hs_is_closed"] == "true",
            "hs_is_closed_won": props["hs_is_closed_won"] == "true",
            "num_associated_contacts": int(props["num_associated_contacts"]),
            "_extracted_at": datetime.now(timezone.utc).isoformat(),
        })
    return rows


class TestSeededDataWorkflow:
    def test_health_and_swagger_docs_endpoints(self, client):
        for endpoint in ("/health", "/api/health", "/api/v1/health"):
            resp = client.get(endpoint)
            assert resp.status_code == 200
            body = resp.get_json()
            assert body["status"] == "healthy"
            assert body["service"] == "hubspot_deals_extraction"
            assert body["pipeline"]["database_health"] is True

        for doc_url in ("/docs", "/docs/"):
            docs_resp = client.get(doc_url)
            assert docs_resp.status_code == 200
        swagger_resp = client.get("/api/swagger.json")
        assert swagger_resp.status_code == 200
        assert "paths" in swagger_resp.get_json()

    def test_verify_seeded_job_statuses_and_sanitized_auth(self, client, seed_job):
        seed_job("seeded-pending", organization_id="org-1", status=JobStatus.PENDING, records_extracted=0)
        seed_job("seeded-completed", organization_id="org-1", status=JobStatus.COMPLETED, records_extracted=5)
        seed_job("seeded-cancelled", organization_id="org-1", status=JobStatus.CANCELLED, records_extracted=2)

        for endpoint in (
            "/api/scan/seeded-pending/status",
            "/api/v1/scan/status/seeded-pending",
        ):
            res = client.get(endpoint)
            assert res.status_code == 200
            data = res.get_json()["data"]
            assert data["status"] == "pending"
            assert data["recordsExtracted"] == 0

        res_completed = client.get("/api/v1/scan/status/seeded-completed")
        assert res_completed.status_code == 200
        comp_data = res_completed.get_json()["data"]
        assert comp_data["status"] == "completed"
        assert comp_data["recordsExtracted"] == 5
        assert comp_data["startTime"] is not None
        assert comp_data["endTime"] is not None
        assert "accessToken" not in str(comp_data)

    def test_fetch_seeded_results_zero_five_and_paginated(self, client, seed_job, seed_deals_table):
        # 1. Zero records completed job
        seed_deals_table("seeded-zero", "org-zero", [])
        seed_job("seeded-zero", organization_id="org-zero", status=JobStatus.COMPLETED, records_extracted=0)
        zero_res = client.get("/api/v1/scan/result/seeded-zero?tableName=deals")
        assert zero_res.status_code == 200
        assert zero_res.get_json()["data"]["records"] == []
        assert zero_res.get_json()["data"]["pagination"]["total"] == 0

        # 2. Five deals completed job
        five_deals = _flatten_sample_deals()
        seed_deals_table("seeded-five", "org-five", five_deals)
        seed_job("seeded-five", organization_id="org-five", status=JobStatus.COMPLETED, records_extracted=5)

        tables_resp = client.get("/api/results/seeded-five/tables")
        assert tables_resp.status_code == 200
        assert tables_resp.get_json()["data"]["tables"][0]["rowCount"] == 5

        five_res = client.get("/api/results/seeded-five/result?tableName=deals&limit=10&offset=0")
        assert five_res.status_code == 200
        payload = five_res.get_json()["data"]
        assert len(payload["records"]) == 5
        assert {r["amount"] for r in payload["records"]} == {5000.0, 25000.0, 50000.0, 75000.0, 100000.0}
        assert all(r["_scan_id"] == "seeded-five" and r["_tenant_id"] == "org-five" for r in payload["records"])

        # 3. Many records with pagination
        many_deals = [
            {
                "id": f"deal-{i:03d}",
                "dealname": f"Paginated Deal {i}",
                "amount": float(1000 * (i + 1)),
                "dealstage": "qualifiedtobuy",
            }
            for i in range(25)
        ]
        seed_deals_table("seeded-many", "org-many", many_deals)
        seed_job("seeded-many", organization_id="org-many", status=JobStatus.COMPLETED, records_extracted=25)

        page1 = client.get("/api/v1/scan/result/seeded-many?tableName=deals&limit=10&offset=0").get_json()["data"]
        page2 = client.get("/api/v1/scan/result/seeded-many?tableName=deals&limit=10&offset=10").get_json()["data"]
        page3 = client.get("/api/v1/scan/result/seeded-many?tableName=deals&limit=10&offset=20").get_json()["data"]

        assert len(page1["records"]) == 10
        assert page1["pagination"]["hasMore"] is True
        assert page1["pagination"]["totalPages"] == 3
        assert len(page2["records"]) == 10
        assert page2["pagination"]["hasMore"] is True
        assert len(page3["records"]) == 5
        assert page3["pagination"]["hasMore"] is False

    def test_list_all_jobs_and_statistics(self, client, seed_job):
        seed_job("job-a1", organization_id="org-alpha", status=JobStatus.COMPLETED, records_extracted=10)
        seed_job("job-a2", organization_id="org-alpha", status=JobStatus.PENDING, records_extracted=0)
        seed_job("job-b1", organization_id="org-beta", status=JobStatus.CANCELLED, records_extracted=3)

        list_resp = client.get("/api/v1/jobs/jobs?limit=2&offset=0")
        assert list_resp.status_code == 200
        list_data = list_resp.get_json()["data"]
        assert len(list_data["scans"]) == 2
        assert list_data["pagination"]["total"] == 3
        assert list_data["pagination"]["hasMore"] is True

        filtered_resp = client.get("/api/scan/list?organizationId=org-alpha")
        assert filtered_resp.status_code == 200
        assert filtered_resp.get_json()["data"]["pagination"]["total"] == 2

        stats_resp = client.get("/api/v1/jobs/statistics")
        assert stats_resp.status_code == 200
        stats = stats_resp.get_json()["data"]
        assert stats["total_jobs"] == 3
        assert stats["completed_jobs"] == 1
        assert stats["total_records_extracted"] == 13
        assert stats["average_extraction_time_seconds"] >= 0.0

    def test_cancel_pending_job_and_remove_job_data(self, client, seed_job, seed_deals_table):
        seed_job("seeded-cancel-target", organization_id="org-1", status=JobStatus.PENDING)
        cancel_resp = client.post("/api/v1/scan/cancel/seeded-cancel-target")
        assert cancel_resp.status_code == 200
        assert cancel_resp.get_json()["status"] == "cancelled"

        status_resp = client.get("/api/v1/scan/status/seeded-cancel-target")
        assert status_resp.status_code == 200
        assert status_resp.get_json()["data"]["status"] == "cancelled"

        # Seed completed job + deal rows and verify DELETE /remove cleans both
        seed_deals_table("seeded-remove-target", "org-del", _flatten_sample_deals())
        seed_job("seeded-remove-target", organization_id="org-del", status=JobStatus.COMPLETED, records_extracted=5)

        remove_resp = client.delete("/api/v1/scan/remove/seeded-remove-target")
        assert remove_resp.status_code == 200
        assert remove_resp.get_json()["data"]["tablesRemoved"] == 5

        assert client.get("/api/v1/scan/status/seeded-remove-target").status_code == 404
        assert client.get("/api/v1/scan/result/seeded-remove-target").status_code == 404

    def test_pipeline_info_and_maintenance_endpoints(self, client, seed_job):
        info_resp = client.get("/api/pipeline/info")
        assert info_resp.status_code == 200
        assert info_resp.get_json()["data"]["source_type"] == "hubspot_deals"

        # Seed old job (30 days ago) and verify cleanup removes it
        seed_job("old-job-1", organization_id="org-maint", status=JobStatus.COMPLETED, hours_ago=24 * 30)
        cleanup_resp = client.post("/api/maintenance/cleanup", json={"daysOld": 7})
        assert cleanup_resp.status_code == 200
        assert cleanup_resp.get_json()["data"]["cleanedCount"] == 1

        # Crash detection
        detect_resp = client.post("/api/maintenance/detect-crashed?timeoutMinutes=10")
        assert detect_resp.status_code == 200
        assert "crashedCount" in detect_resp.get_json()["data"]
