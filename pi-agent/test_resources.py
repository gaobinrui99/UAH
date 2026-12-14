"""A0-11-1. Fixed-clock synthetic resource and contention tests."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

import agent
from test_goals import OfflineTest
from test_storage import GIB, snapshot
from uah import resources, storage


def sample(**changes):
    values = dict(at=100.0, cpu_pct=40.0, available_mib=4096, temperature_c=65.0,
                  power_ok=True, throttled=False, management_ok=True, audit_ok=True,
                  disk=storage.assess(snapshot()), model="primary", state="ready")
    return resources.Sample(**{**values, **changes})


class ResourceTests(OfflineTest):
    def setUp(self):
        super().setUp()
        for path in ("shutil.disk_usage", "registry.refresh", "uah.models.explain"):
            spy = self.enterContext(patch(path, side_effect=AssertionError(path)))
            self.addCleanup(spy.assert_not_called)
        self.now = 100.0
        self.metrics = sample()
        self.guard = resources.Guard("primary", lambda: self.metrics, clock=lambda: self.now)

    def test_healthy_limit_permits_one_request_with_three_threads(self):
        self.metrics = sample(available_mib=2048, temperature_c=79.99)
        result = self.guard.acquire("one", "primary")
        self.assertEqual((result.action, result.threads), ("allow", 3))
        self.assertIsNotNone(result.lease)
        self.assertFalse(result.lease.cancelled.is_set())
        self.assertTrue(self.guard.finish(result.lease))
        self.assertIsNone(self.guard.status().active)

    def test_unsafe_samples_latch_pause_with_distinct_reasons(self):
        for changes, reason in ((dict(available_mib=2047), "内存"),
                                (dict(temperature_c=80), "温度"),
                                (dict(power_ok=False), "供电"), (dict(throttled=True), "降频"),
                                (dict(audit_ok=False), "审计"), (dict(management_ok=False), "管理"),
                                (dict(state="fault"), "故障"), (dict(at=94.9), "采样"),
                                (dict(at=100.1), "采样"), (dict(model="other"), "模型")):
            with self.subTest(changes=changes):
                guard = resources.Guard("primary", lambda: sample(**changes), clock=lambda: 100)
                result = guard.acquire("one", "primary")
                self.assertEqual(result.action, "stop")
                self.assertIn(reason, result.reason)
                self.assertIsNone(result.lease)
                self.assertTrue(guard.status().paused)

    def test_disk_full_at_reserve_unknown_or_wrong_machine_blocks_admission(self):
        for disk in (snapshot(root={"available_bytes": 0}),
                     snapshot(root={"available_bytes": 135 * GIB}),
                     snapshot(recovery_bytes=None), snapshot(disk_ok=False)):
            with self.subTest(disk=disk):
                self.metrics = sample(disk=storage.assess(disk))
                guard = resources.Guard("primary", lambda: self.metrics, clock=lambda: 100)
                result = guard.acquire("one", "primary")
                self.assertEqual(result.action, "stop")
                self.assertIn("磁盘", result.reason)

    def test_bad_data_and_sampler_failure_never_grant_work(self):
        def failed():
            raise OSError("synthetic detail")

        for sampler in (failed, lambda: None, lambda: sample(cpu_pct=float("nan")),
                        lambda: sample(available_mib=True), lambda: sample(cpu_pct=101),
                        lambda: sample().model_copy(update={"temperature_c": float("inf")})):
            with self.subTest(sampler=sampler):
                guard = resources.Guard("primary", sampler, clock=lambda: 100)
                result = guard.acquire("one", "primary")
                self.assertEqual(result.action, "stop")
                self.assertIn("采样", result.reason)
                self.assertNotIn("synthetic detail", result.reason)

    def test_cpu_pressure_defers_background_before_reducing_threads(self):
        for load, action, threads in ((84.9, "allow", 3), (85, "reduce", 3),
                                      (95, "reduce", 2), (100, "reduce", 2)):
            with self.subTest(load=load):
                self.metrics = sample(cpu_pct=load)
                result = self.guard.acquire("work", "primary")
                self.assertEqual((result.action, result.threads), (action, threads))
                self.assertEqual(result.defer_background, load >= 85)
                self.assertTrue(self.guard.finish(result.lease))

    def test_no_reentry_second_model_or_queue_jumping(self):
        first = self.guard.acquire("A", "primary")
        self.assertEqual(self.guard.acquire("A", "primary").action, "stop")
        self.assertEqual(self.guard.acquire("B", "backup").action, "stop")
        self.assertEqual(self.guard.acquire("B", "primary").action, "queue")
        self.assertEqual(self.guard.acquire("B", "primary").action, "stop")
        self.assertEqual(self.guard.acquire("C", "primary").action, "queue")
        full = self.guard.acquire("D", "primary")
        self.assertEqual(full.action, "stop")
        self.assertIn("队列已满", full.reason)
        self.assertFalse(self.guard.status().paused)
        self.assertTrue(self.guard.finish(first.lease))
        self.assertIsNone(self.guard.acquire("D", "primary").lease)
        self.assertEqual(self.guard.take_next().lease.request_id, "B")
        self.assertEqual(self.guard.status().waiting, ("C",))

    def test_loading_and_running_queue_without_starting_another_model(self):
        for state in ("loading", "running"):
            self.metrics = sample(state=state)
            self.assertEqual(self.guard.acquire(state, "primary").action, "queue")
            self.assertIsNone(self.guard.take_next().lease)
        self.metrics = sample()
        self.assertEqual(self.guard.take_next().lease.request_id, "loading")
        self.assertIsNone(self.guard.take_next().lease)

    def test_unloaded_or_releasing_model_does_not_trigger_load(self):
        for state in ("unloaded", "releasing"):
            self.metrics = sample(state=state)
            self.assertEqual(self.guard.acquire(state, "primary").action, "stop")
            self.assertFalse(self.guard.status().waiting)

    def test_cancellation_keeps_exclusivity_until_worker_acknowledges(self):
        a = self.guard.acquire("A", "primary").lease
        self.guard.acquire("B", "primary")
        self.assertTrue(self.guard.cancel("B"))
        self.assertFalse(self.guard.cancel("missing"))
        self.assertTrue(self.guard.cancel("A"))
        self.assertTrue(a.cancelled.is_set())
        self.assertEqual(self.guard.acquire("C", "primary").action, "queue")
        self.assertTrue(self.guard.finish(a))
        c = self.guard.take_next().lease
        self.assertFalse(self.guard.finish(a))
        self.assertEqual(self.guard.status().active, "C")
        self.assertTrue(self.guard.finish(c))

    def test_dispatch_rechecks_waiting_request_and_purges_invalid_queue(self):
        a = self.guard.acquire("A", "primary").lease
        self.guard.acquire("B", "primary")
        self.guard.finish(a)
        self.metrics = sample(available_mib=32)
        self.assertEqual(self.guard.take_next().action, "stop")
        self.assertTrue(self.guard.status().paused)
        self.assertFalse(self.guard.status().waiting)

    def test_eight_simultaneous_requests_have_one_owner_and_two_waiters(self):
        barrier = Barrier(8)

        def submit(i):
            barrier.wait(timeout=5)
            return self.guard.acquire(f"R{i}", "primary")

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(submit, range(8)))
        self.assertCountEqual([d.action for d in results], ["allow"] + ["queue"] * 2 + ["stop"] * 5)
        self.assertEqual(sum(d.lease is not None for d in results), 1)
        status = self.guard.status()
        self.assertEqual(len(set(status.waiting)), 2)
        self.assertNotIn(status.active, status.waiting)

    def test_overheat_signals_worker_and_discards_waiters_before_recovery(self):
        active = self.guard.acquire("A", "primary").lease
        self.guard.acquire("B", "primary")
        self.metrics = sample(state="running", temperature_c=80)
        status = self.guard.poll()
        self.assertTrue(status.paused)
        self.assertTrue(active.cancelled.is_set())
        self.assertEqual((status.active, status.waiting), ("A", ()))
        self.now += 1
        self.metrics = sample(at=self.now)
        self.assertFalse(self.guard.resume(lambda: True))
        self.assertTrue(self.guard.finish(active))
        self.assertEqual(self.guard.acquire("C", "primary").action, "stop")
        self.assertTrue(self.guard.resume(lambda: True))
        self.assertIsNone(self.guard.take_next().lease)
        self.assertEqual(self.guard.acquire("C", "primary").action, "allow")

    def test_recovery_requires_core_first_then_fresh_healthy_ready_model(self):
        events = []

        def read():
            events.append("sample")
            return self.metrics

        def core():
            events.append("core")
            return True

        guard = resources.Guard("primary", read, clock=lambda: self.now)
        self.metrics = sample(available_mib=100)
        self.assertTrue(guard.poll().paused)
        self.now += 1
        self.metrics = sample(at=self.now)
        events.clear()
        self.assertFalse(guard.resume(lambda: False))
        self.assertFalse(guard.resume(lambda: 1))
        self.assertEqual(events, [])
        for changes in (dict(at=99), dict(at=101, temperature_c=82),
                        dict(at=101, state="running"), dict(at=101, state="loading")):
            self.metrics = sample(**changes)
            self.assertFalse(guard.resume(core))
            self.assertTrue(guard.status().paused)
        events.clear()
        self.now += 1
        self.metrics = sample(at=self.now)
        self.assertTrue(guard.resume(core))
        self.assertEqual(events, ["core", "sample"])
        self.assertFalse(guard.status().paused)

    def test_failed_sampler_and_failed_core_probe_keep_inference_stopped(self):
        def broken():
            raise OSError("probe failed")

        guard = resources.Guard("primary", broken, clock=lambda: self.now)
        self.assertTrue(guard.poll().paused)
        self.assertFalse(guard.resume(broken))
        self.assertFalse(guard.resume(lambda: True))
        self.assertEqual(guard.acquire("A", "primary").action, "stop")

    def test_losing_the_loaded_model_blocks_stale_queued_work(self):
        for state in ("unloaded", "releasing", "loading"):
            with self.subTest(state=state):
                self.metrics = sample()
                guard = resources.Guard("primary", lambda: self.metrics, clock=lambda: 100)
                active = guard.acquire("A", "primary").lease
                guard.acquire("B", "primary")
                self.metrics = sample(state=state)
                self.assertTrue(guard.poll().paused)
                self.assertTrue(active.cancelled.is_set())
                self.assertFalse(guard.status().waiting)

    def test_core_query_and_cancel_work_even_while_sampling_is_blocked(self):
        entered, release = Event(), Event()

        def read():
            if self.now > 100:
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError
            return self.metrics

        guard = resources.Guard("primary", read, clock=lambda: self.now)
        lease = guard.acquire("A", "primary").lease
        guard.acquire("B", "primary")
        self.now += 1
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(agent, "status", guard.display):
            job = pool.submit(guard.poll)
            try:
                self.assertTrue(entered.wait(timeout=2))
                text = pool.submit(agent.answer, "状态").result(timeout=2)
                for term in ("模拟", "运行中", "等待 1"):
                    self.assertIn(term, text)
                self.assertTrue(pool.submit(guard.cancel, "A").result(timeout=2))
                self.assertTrue(lease.cancelled.is_set())
            finally:
                release.set()
            job.result(timeout=2)

    def test_expired_cached_sample_stops_work_without_a_new_read(self):
        active = self.guard.acquire("A", "primary").lease
        self.now += 5
        self.assertFalse(self.guard.status().paused)
        self.now += 0.01
        self.assertIn("采样", self.guard.display())
        self.assertTrue(self.guard.status().paused)
        self.assertTrue(active.cancelled.is_set())

    def test_cached_status_does_not_wake_sampler_or_claim_live_device_data(self):
        seen = []

        def read():
            seen.append(1)
            return self.metrics

        guard = resources.Guard("primary", read, clock=lambda: self.now)
        self.assertIn("未采样", guard.display())
        self.assertFalse(guard.poll().paused)
        with patch.object(agent, "status", guard.display):
            for _ in range(10):
                text = agent.answer("状态")
                self.assertIn("模拟", text)
                self.assertNotIn("[实时]", text)
        self.assertEqual(len(seen), 1)

    def test_an_overdue_poll_cannot_silently_continue_an_active_worker(self):
        lease = self.guard.acquire("A", "primary").lease
        self.now += 6
        self.metrics = sample(at=self.now, state="running")
        self.assertTrue(self.guard.poll().paused)
        self.assertTrue(lease.cancelled.is_set())
        self.assertIn("采样", self.guard.display())

    def test_out_of_order_readings_cannot_replace_the_latest_measurement(self):
        self.guard.poll()
        self.metrics = sample(at=99.75)
        self.assertEqual(self.guard.acquire("late", "primary").action, "stop")
        self.assertIn("采样", self.guard.status().reason)

    def test_cancellation_is_visible_until_release_and_old_lease_cannot_free_new_work(self):
        first = self.guard.acquire("A", "primary").lease
        self.guard.cancel("A")
        self.assertIn("取消中", self.guard.display())
        self.guard.finish(first)
        next_lease = self.guard.acquire("A", "primary").lease
        self.assertFalse(self.guard.finish(first))
        self.assertIsNotNone(next_lease)
        self.assertTrue(self.guard.finish(next_lease))

    def test_a_faulty_clock_cannot_crash_status_or_allow_work(self):
        def failed():
            raise OSError("unavailable clock")

        guard = resources.Guard("primary", lambda: sample(), clock=failed)
        self.assertEqual(guard.acquire("A", "primary").action, "stop")
        self.assertIn("采样", guard.display())

    def test_active_worker_gets_updated_limits_when_cpu_rises_then_recovers(self):
        lease = self.guard.acquire("A", "primary").lease
        for cpu, defer, limit in ((85, True, 3), (96, True, 2), (40, False, 3)):
            self.metrics = sample(state="running", cpu_pct=cpu)
            status = self.guard.poll()
            self.assertEqual((status.defer_background, status.thread_limit), (defer, limit))
            self.assertFalse(lease.cancelled.is_set())
        self.metrics = sample(state="running", available_mib=2047)
        status = self.guard.poll()
        self.assertTrue(status.defer_background)
        self.assertEqual(status.thread_limit, 0)
        self.assertTrue(lease.cancelled.is_set())

    def test_unverified_disk_reserve_cannot_start_an_inference(self):
        incomplete = storage.Budget(status="ready", reason="synthetic", budget_bytes=100)
        self.metrics = sample(disk=incomplete)
        self.assertEqual(self.guard.acquire("A", "primary").action, "stop")
        self.assertTrue(self.guard.status().paused)
