"""Unit tests for deterministic shard configuration and assignment."""
import unittest

from worker_sharding import (
    job_belongs_to_worker_shard,
    load_worker_shard_config,
    stable_shard_for_job,
)


class WorkerShardingTests(unittest.TestCase):
    def test_missing_environment_defaults_to_single_worker(self):
        self.assertEqual(load_worker_shard_config({}), (0, 1))

    def test_three_worker_configurations_are_valid(self):
        configs = [
            {"WORKER_SHARD_ID": "0", "WORKER_SHARD_COUNT": "3"},
            {"WORKER_SHARD_ID": "1", "WORKER_SHARD_COUNT": "3"},
            {"WORKER_SHARD_ID": "2", "WORKER_SHARD_COUNT": "3"},
        ]
        self.assertEqual([load_worker_shard_config(c) for c in configs],
                         [(0, 3), (1, 3), (2, 3)])

    def test_rejects_out_of_range_and_zero_count(self):
        with self.assertRaises(ValueError):
            load_worker_shard_config({"WORKER_SHARD_ID": "3", "WORKER_SHARD_COUNT": "3"})
        with self.assertRaises(ValueError):
            load_worker_shard_config({"WORKER_SHARD_ID": "0", "WORKER_SHARD_COUNT": "0"})

    def test_assignment_is_stable_and_exactly_one_shard_owns_each_job(self):
        jobs = [
            ("BTC", 5, "2026-12-13T12:00Z"),
            ("ETH", 15, "2026-12-13T12:15Z"),
            ("SOL", 5, "2026-12-13T12:05Z"),
            ("XRP", 15, "2026-12-13T12:30Z"),
            ("DOGE", 5, "2026-12-13T12:10Z"),
            ("BNB", 15, "2026-12-13T12:45Z"),
            ("HYPE", 5, "2026-12-13T12:20Z"),
        ]
        for job in jobs:
            assigned = stable_shard_for_job(*job, shard_count=3)
            self.assertEqual(assigned, stable_shard_for_job(*job, shard_count=3))
            owners = [
                shard for shard in range(3)
                if job_belongs_to_worker_shard(
                    *job, shard_id=shard, shard_count=3
                )
            ]
            self.assertEqual(owners, [assigned])

    def test_invalid_assignment_config_is_rejected(self):
        with self.assertRaises(ValueError):
            job_belongs_to_worker_shard("BTC", 5, shard_id=2, shard_count=2)


if __name__ == "__main__":
    unittest.main()
