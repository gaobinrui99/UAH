"""A0-04-1. Synthetic snapshots only, with byte-exact expectations."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest.mock import patch

from pydantic import ValidationError

from test_goals import OfflineTest
from uah import storage


MIB = 1_048_576
GIB = 1_073_741_824
AT = datetime(2026, 12, 13, 14, tzinfo=timezone.utc)


def snapshot(*, root=None, boot=None, **changes):
    system = dict(at=AT, mount="/", source="nvme0n1p2", filesystem="ext4",
                  partition_bytes=920 * GIB, total_bytes=900 * GIB,
                  used_bytes=120 * GIB, available_bytes=750 * GIB)
    firmware = dict(at=AT, mount="/boot/firmware", source="nvme0n1p1", filesystem="vfat",
                    partition_bytes=GIB, total_bytes=1000 * MIB,
                    used_bytes=120 * MIB, available_bytes=880 * MIB)
    fields = dict(root={**system, **(root or {})}, boot={**firmware, **(boot or {})},
                  host_ok=True, disk_ok=True, management_ok=True, recovery_bytes=60 * GIB)
    return storage.Snapshot(**{**fields, **changes})


class StorageTests(OfflineTest):
    def setUp(self):
        super().setUp()
        for target in ("shutil.disk_usage", "os.walk", "registry.refresh"):
            spy = self.enterContext(patch(target, side_effect=AssertionError(target)))
            self.addCleanup(spy.assert_not_called)

    def test_explicit_decimal_and_binary_units_stay_distinct(self):
        for value, unit, expected in (
            (1, "B", 1), (1, "KiB", 1024), (1, "MB", 1_000_000), (1, "MiB", MIB),
            ("1.5", "GB", 1_500_000_000), ("1.5", "GiB", 1_610_612_736),
            (1, "TB", 1_000_000_000_000), (1, "TiB", 1_099_511_627_776),
        ):
            with self.subTest(value=value, unit=unit):
                self.assertEqual(storage.to_bytes(value, unit), expected)

    def test_old_partition_and_available_readings_are_different_measures(self):
        self.assertEqual(storage.to_bytes("930.5", "GiB"), 930 * GIB + GIB // 2)
        self.assertEqual(storage.to_bytes(911597, "MiB"), 890 * GIB + 237 * MIB)
        self.assertEqual(storage.to_bytes(932, "MiB"), 932 * MIB)

    def test_ambiguous_units_floats_and_fractional_bytes_are_rejected(self):
        for unit in ("", "G", "M", "gb", "Gi", "GiB ", "Mb", "bytes"):
            with self.subTest(unit=unit), self.assertRaises(ValueError):
                storage.to_bytes(1, unit)
        for value in (True, -1, 0.5, "", "911,597", "nan", "1e3", "1.5 GiB", "0.1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                storage.to_bytes(value, "B")

    def test_budget_uses_user_available_and_filesystem_size_only(self):
        result = storage.assess(snapshot())
        self.assertEqual(result.status, "ready")
        self.assertEqual(result.reserve_bytes, 135 * GIB)
        self.assertEqual(result.budget_bytes, 615 * GIB)
        self.assertEqual(dict(result.allocations), {
            "models": 123 * GIB, "documents": 184 * GIB + 512 * MIB,
            "index": 61 * GIB + 512 * MIB, "memory": 61 * GIB + 512 * MIB,
            "testing": 61 * GIB + 512 * MIB, "backups": 123 * GIB,
        })
        self.assertEqual(storage.assess(snapshot(boot={"available_bytes": 0})).budget_bytes,
                         615 * GIB)

    def test_floor_and_recovery_can_each_dominate(self):
        small = snapshot(root=dict(total_bytes=200 * GIB, used_bytes=40 * GIB,
                                   available_bytes=140 * GIB), recovery_bytes=10 * GIB)
        self.assertEqual(storage.assess(small).reserve_bytes, 50 * GIB)
        large = storage.assess(snapshot(recovery_bytes=250 * GIB))
        self.assertEqual((large.reserve_bytes, large.budget_bytes), (250 * GIB, 500 * GIB))

    def test_below_or_at_reserve_pauses_and_never_allocates(self):
        for free in (0, 135 * GIB - 1, 135 * GIB):
            with self.subTest(free=free):
                result = storage.assess(snapshot(root=dict(available_bytes=free)))
                self.assertEqual((result.status, result.budget_bytes), ("pause", 0))
                self.assertEqual(sum(dict(result.allocations).values()), 0)

    def test_round_reserve_up_and_category_limits_down_to_whole_bytes(self):
        for extra in range(1, 32):
            free = 135 * GIB + 1 + extra
            result = storage.assess(snapshot(root=dict(total_bytes=900 * GIB + 1,
                                                       available_bytes=free)))
            self.assertEqual((result.reserve_bytes, result.budget_bytes), (135 * GIB + 1, extra))
            self.assertEqual(tuple(dict(result.allocations).values()),
                             (extra // 5, 3 * extra // 10, extra // 10,
                              extra // 10, extra // 10, extra // 5))
            self.assertLessEqual(sum(dict(result.allocations).values()), extra)

    def test_missing_measurements_never_become_zero_cost_or_free_space(self):
        for changes in (dict(recovery_bytes=None), dict(root={"total_bytes": None}),
                        dict(root={"available_bytes": None}), dict(boot={"used_bytes": None})):
            with self.subTest(changes=changes):
                result = storage.assess(snapshot(**changes))
                self.assertEqual(result.status, "unknown")
                self.assertIsNone(result.budget_bytes)
                self.assertFalse(result.allocations)

    def test_wrong_disk_mount_or_management_path_stops_the_assessment(self):
        for changes in (
            dict(host_ok=False), dict(disk_ok=False), dict(management_ok=False),
            dict(root={"source": "other"}), dict(boot={"source": "nvme0n1p2"}),
            dict(boot={"mount": "/"}), dict(root={"filesystem": "vfat"}),
            dict(boot={"filesystem": "other"}),
        ):
            with self.subTest(changes=changes):
                result = storage.assess(snapshot(**changes))
                self.assertEqual(result.status, "mismatch")
                self.assertIsNone(result.budget_bytes)
                self.assertFalse(result.allocations)

    def test_inconsistent_totals_units_and_timestamps_are_rejected(self):
        for changes in (
            dict(root={"total_bytes": 921 * GIB}), dict(boot={"used_bytes": 121 * MIB}),
            dict(root={"available_bytes": -1}), dict(root={"used_bytes": True}),
            dict(root={"unit": "MB"}), dict(recovery_bytes=1.5),
            dict(root={"at": AT.replace(tzinfo=None)}),
            dict(boot={"at": AT + timedelta(seconds=1)}),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                snapshot(**changes)

    def test_shared_usage_is_billed_once_and_never_subtracted_from_free_again(self):
        model = dict(category="models", group="weights", size_bytes=8 * GIB)
        shared = dict(category="models", group="sample", size_bytes=2 * GIB)
        snap = snapshot(usage=(model, model, shared, {**shared, "category": "testing"}))
        result = storage.assess(snap)
        existing = dict(result.existing)
        self.assertEqual((existing["models"], existing["testing"]), (8 * GIB, 0))
        self.assertIsNone(existing["backups"])
        self.assertEqual((result.shared_bytes, result.other_used_bytes), (2 * GIB, 110 * GIB))
        self.assertEqual(result.budget_bytes, 615 * GIB)

    def test_unknown_directory_is_distinct_from_measured_zero(self):
        snap = snapshot(usage=(dict(category="memory", group="tasks", size_bytes=0),))
        existing = dict(storage.assess(snap).existing)
        self.assertEqual(existing["memory"], 0)
        self.assertIsNone(existing["index"])
        self.assertIn("未知", storage.render(snap))

    def test_conflicting_groups_and_overcounted_directory_totals_are_rejected(self):
        group = dict(category="models", group="A", size_bytes=100 * GIB)
        for update in (dict(size_bytes=5), dict(group="B"), dict(category="boot"),
                       dict(group="C:/private"), dict(size_bytes=-1)):
            with self.subTest(update=update), self.assertRaises(ValueError):
                storage.assess(snapshot(usage=(group, {**group, **update})))

    def test_copied_snapshot_cannot_sneak_past_capacity_checks(self):
        sample = snapshot()
        for value in (-1, 0.1, True, 901 * GIB):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                root = sample.root.model_copy(update={"available_bytes": value})
                storage.assess(sample.model_copy(update={"root": root}))

    def test_report_marks_simulation_and_hides_values_if_identity_mismatches(self):
        text = storage.render(snapshot())
        for field in ("模拟", "2026-12-13T14:00:00+00:00", "920 GiB", "900 GiB",
                      "120 GiB", "750 GiB", "30 GiB", "135 GiB", "615 GiB", "880 MiB"):
            self.assertIn(field, text)
        other = storage.render(snapshot(disk_ok=False))
        self.assertIn("停止", other)
        self.assertNotIn("GiB", other)
        self.assertIn("暂停扩容", storage.render(snapshot(root=dict(available_bytes=GIB))))
        self.assertIn("未知", storage.render(snapshot(recovery_bytes=None)))

    def test_instant_can_be_reported_in_different_zones_without_mixing_samples(self):
        local = AT.astimezone(timezone(timedelta(hours=-5)))
        snap = snapshot(boot={"at": local})
        self.assertEqual(storage.assess(snap).budget_bytes, 615 * GIB)
        raw = snap.model_copy(update={"root": snap.root.model_dump()})
        self.assertEqual(storage.render(raw), storage.render(snap))

    def test_report_preserves_the_last_bytes_and_an_unmeasured_ledger(self):
        snap = snapshot(root={"available_bytes": 135 * GIB + 19})
        result = storage.assess(snap)
        self.assertIsNone(result.shared_bytes)
        self.assertEqual(result.other_used_bytes, 120 * GIB)
        self.assertIn("取整余量 5 B", storage.render(snap))
        self.assertIn("共享 未知", storage.render(snap))

    def test_recovery_quarter_gib_is_displayed_without_rounding(self):
        snap = snapshot(recovery_bytes=150 * GIB + 256 * MIB)
        self.assertIn("保留 150.25 GiB", storage.render(snap))
        self.assertIn("新增预算 599.75 GiB", storage.render(snap))

    def test_cli_uses_synthetic_examples_with_independent_outcomes(self):
        output = StringIO()
        with redirect_stdout(output):
            storage.demo()
        for term in ("模拟", "615 GiB", "184.5 GiB", "暂停扩容", "未知", "停止"):
            self.assertIn(term, output.getvalue())
