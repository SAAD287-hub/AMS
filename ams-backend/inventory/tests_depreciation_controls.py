"""Regression tests for audit finding M-6: depreciation controls.

* The manage tier could create, edit and delete rate versions, and each new
  rate recorded its author as the approver. Rates feed every posted figure,
  so they belong to the tier that may post (``post_depreciation``).
* A rate already used by posted entries could still be edited, and deleting
  it raised ``ProtectedError``, which surfaced as a 500.
* After depreciation was posted, an asset's cost and dates stayed editable,
  so the register no longer matched the posted entries.
* Value adjustments were editable and deletable, but their effect on the
  asset (remaining quantity, disposal) only ran on create, so an edit or
  delete left the asset out of step with its adjustments.
"""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    AssetValueAdjustment,
    DepreciationAssetClass,
    DepreciationRateVersion,
    FixedAssetRegisterEntry,
    ItemBatch,
)
from inventory.services.depreciation_service import post_depreciation_run
from inventory.tests_depreciation import DepreciationTestDataMixin

BASE = "/api/inventory/depreciation"


def _perm(codename):
    return Permission.objects.get(content_type__app_label="inventory", codename=codename)


class DepreciationControlTests(DepreciationTestDataMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.asset_class = DepreciationAssetClass.objects.create(
            name="Furniture", code="FURN", category=self.asset_lot_category, created_by=self.user,
        )
        self.rate = DepreciationRateVersion.objects.create(
            asset_class=self.asset_class, rate=Decimal("20.00"), effective_from=date(2024, 7, 1),
            source_reference="Initial rate", created_by=self.user, approved_by=self.user,
        )
        batch = ItemBatch.objects.create(item=self.chair, batch_number="CTRL-LOT-1", created_by=self.user)
        self.asset = FixedAssetRegisterEntry.objects.create(
            item=self.chair, batch=batch, target_type="LOT", asset_class=self.asset_class,
            original_quantity=10, remaining_quantity=10, original_cost=Decimal("100000.00"),
            capitalization_date=date(2024, 7, 1), depreciation_start_date=date(2024, 7, 1), created_by=self.user,
        )
        self.manager = User.objects.create_user(username="dep.manage", password="pw")
        self.manager.user_permissions.add(_perm("view_depreciation"), _perm("manage_depreciation"))
        self.poster = User.objects.create_user(username="dep.full", password="pw")
        self.poster.user_permissions.add(
            _perm("view_depreciation"), _perm("manage_depreciation"), _perm("post_depreciation"),
        )
        self.client = APIClient()

    def _as(self, user):
        self.client.force_authenticate(user)

    def _rate_payload(self, effective_from="2026-07-01"):
        return {
            "asset_class": self.asset_class.id, "rate": "25.00",
            "effective_from": effective_from, "source_reference": "Finance circular",
        }

    # ---- rate versions ---------------------------------------------------------

    def test_manage_tier_cannot_write_rates(self):
        self._as(self.manager)

        created = self.client.post(f"{BASE}/rates/", self._rate_payload(), format="json")
        edited = self.client.patch(f"{BASE}/rates/{self.rate.id}/", {"rate": "99.00"}, format="json")
        deleted = self.client.delete(f"{BASE}/rates/{self.rate.id}/")

        self.assertEqual(created.status_code, 403)
        self.assertEqual(edited.status_code, 403)
        self.assertEqual(deleted.status_code, 403)
        self.rate.refresh_from_db()
        self.assertEqual(self.rate.rate, Decimal("20.00"))

    def test_post_tier_can_still_add_a_rate(self):
        self._as(self.poster)

        resp = self.client.post(f"{BASE}/rates/", self._rate_payload(), format="json")

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(DepreciationRateVersion.objects.get(pk=resp.data["id"]).approved_by, self.poster)

    def test_rate_used_by_posted_entries_cannot_be_changed_or_deleted(self):
        post_depreciation_run(2024, self.user)
        self._as(self.poster)

        edited = self.client.patch(f"{BASE}/rates/{self.rate.id}/", {"rate": "99.00"}, format="json")
        deleted = self.client.delete(f"{BASE}/rates/{self.rate.id}/")

        self.assertEqual(edited.status_code, 400, edited.data)
        self.assertEqual(deleted.status_code, 400, deleted.data)
        self.rate.refresh_from_db()
        self.assertEqual(self.rate.rate, Decimal("20.00"))

    def test_unused_rate_can_still_be_corrected(self):
        self._as(self.poster)

        resp = self.client.patch(f"{BASE}/rates/{self.rate.id}/", {"source_reference": "Fixed typo"}, format="json")

        self.assertEqual(resp.status_code, 200, resp.data)

    # ---- assets ----------------------------------------------------------------

    def test_posted_asset_cost_and_dates_are_locked(self):
        post_depreciation_run(2024, self.user)
        self._as(self.manager)

        resp = self.client.patch(f"{BASE}/assets/{self.asset.id}/", {
            "original_cost": "1.00", "capitalization_date": "2020-01-01",
        }, format="json")

        self.assertEqual(resp.status_code, 400, resp.data)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.original_cost, Decimal("100000.00"))
        self.assertEqual(self.asset.capitalization_date, date(2024, 7, 1))

    def test_posted_asset_notes_stay_editable(self):
        post_depreciation_run(2024, self.user)
        self._as(self.manager)

        resp = self.client.patch(f"{BASE}/assets/{self.asset.id}/", {"notes": "Room 12"}, format="json")

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_unposted_asset_cost_can_still_be_corrected(self):
        self._as(self.manager)

        resp = self.client.patch(f"{BASE}/assets/{self.asset.id}/", {"original_cost": "90000.00"}, format="json")

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_deleting_a_posted_asset_is_a_clean_400(self):
        post_depreciation_run(2024, self.user)
        self._as(self.manager)

        resp = self.client.delete(f"{BASE}/assets/{self.asset.id}/")

        self.assertEqual(resp.status_code, 400, getattr(resp, "data", None))
        self.assertTrue(FixedAssetRegisterEntry.objects.filter(pk=self.asset.pk).exists())

    # ---- adjustments -----------------------------------------------------------

    def _adjustment(self):
        self._as(self.manager)
        resp = self.client.post(f"{BASE}/adjustments/", {
            "asset": self.asset.id, "adjustment_type": "DISPOSAL", "effective_date": "2025-01-15",
            "amount": "-10000.00", "quantity_delta": -1, "reason": "One chair disposed",
        }, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        return resp.data["id"]

    def test_adjustments_are_append_only(self):
        adjustment_id = self._adjustment()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.remaining_quantity, 9)

        edited = self.client.patch(f"{BASE}/adjustments/{adjustment_id}/", {"quantity_delta": -5}, format="json")
        deleted = self.client.delete(f"{BASE}/adjustments/{adjustment_id}/")

        self.assertEqual(edited.status_code, 405)
        self.assertEqual(deleted.status_code, 405)
        self.assertEqual(AssetValueAdjustment.objects.get(pk=adjustment_id).quantity_delta, -1)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.remaining_quantity, 9)
